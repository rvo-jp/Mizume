use std::collections::{BTreeMap, BTreeSet, VecDeque};

use crate::providers::{Count, Legacy, Published, Representation, Shape};

pub struct Adapter {
    name: &'static str,
    input: Shape,
    output: Shape,
    apply: Box<dyn Fn(Count) -> Option<Count>>,
}

impl Adapter {
    /// Registers a deterministic, side-effect-free conversion.
    ///
    /// Planning evaluates it for each reachable input. Execution evaluates it again.
    pub fn register<Input: Representation, Output: Representation>(
        name: &'static str,
        convert: fn(Input) -> Option<Output>,
    ) -> Self {
        Self {
            name,
            input: Input::SHAPE,
            output: Output::SHAPE,
            apply: Box::new(move |input| {
                convert(Input::from_count(input)?).map(Representation::into_count)
            }),
        }
    }

    fn convert(&self, input: Count) -> Result<Count, RejectedValue> {
        let output = (self.apply)(input);
        output
            .filter(|output| output.meaning() == input.meaning())
            .ok_or(RejectedValue { input, output })
    }
}

struct RejectedValue {
    input: Count,
    output: Option<Count>,
}

impl RejectedValue {
    fn report(self, adapter: &'static str) -> InvalidChain {
        match self.output {
            Some(output) => InvalidChain::ChangedCount {
                adapter,
                input: self.input,
                output,
            },
            None => InvalidChain::RejectedInput {
                adapter,
                input: self.input,
            },
        }
    }
}

#[derive(Clone, Eq, Ord, PartialEq, PartialOrd)]
struct Reachable {
    shape: Shape,
    values: BTreeSet<Count>,
}

impl Reachable {
    fn input(max: u8) -> Self {
        Self {
            shape: Shape::Legacy,
            values: (0..=max).map(|n| Count::Legacy(Legacy(n))).collect(),
        }
    }

    fn through(&self, adapter: &Adapter) -> Result<Self, RejectedValue> {
        debug_assert_eq!(self.shape, adapter.input);
        let values = self
            .values
            .iter()
            .map(|&input| adapter.convert(input))
            .collect::<Result<_, _>>()?;
        Ok(Self {
            shape: adapter.output,
            values,
        })
    }
}

#[derive(Debug, Eq, PartialEq)]
pub enum InvalidChain {
    UnavailableAdapter(String),
    WrongInputShape {
        adapter: &'static str,
        expected: Shape,
        actual: Shape,
    },
    RejectedInput {
        adapter: &'static str,
        input: Count,
    },
    ChangedCount {
        adapter: &'static str,
        input: Count,
        output: Count,
    },
    Unpublished(Shape),
}

type Blocked = BTreeMap<&'static str, Count>;

/// Evidence that no single chain can publish the product's whole input range.
pub struct NoChain {
    max: u8,
    region: BTreeMap<Reachable, Blocked>,
}

pub enum Plan<'a> {
    Available(Chain<'a>),
    Unavailable(NoChain),
}

pub struct Catalog(BTreeMap<&'static str, Adapter>);

impl Catalog {
    pub fn new(adapters: impl IntoIterator<Item = Adapter>) -> Result<Self, &'static str> {
        let mut catalog = BTreeMap::new();
        for adapter in adapters {
            let name = adapter.name;
            if catalog.insert(name, adapter).is_some() {
                return Err(name);
            }
        }
        Ok(Self(catalog))
    }

    /// Reuses an accepted prior chain or finds a shortest chain for all counts up to `max`.
    pub fn choose(&self, max: u8, previous: Option<&[&str]>) -> Option<Chain<'_>> {
        if let Some(chain) = previous.and_then(|names| self.validate(max, names).ok()) {
            return Some(chain);
        }

        match self.search(max) {
            Plan::Available(chain) => Some(chain),
            Plan::Unavailable(_) => None,
        }
    }

    /// Rechecks a previous unavailable result against the current catalog.
    ///
    /// A failed recheck or a changed input range triggers a new search.
    pub fn plan(&self, max: u8, previous: Option<&NoChain>) -> Plan<'_> {
        if let Some(previous) = previous.filter(|proof| proof.max == max)
            && let Some(proof) = self.recheck(previous)
        {
            return Plan::Unavailable(proof);
        }
        self.search(max)
    }

    fn adapters_from(&self, shape: Shape) -> impl Iterator<Item = &Adapter> {
        self.0
            .values()
            .filter(move |adapter| adapter.input == shape)
    }

    fn search(&self, max: u8) -> Plan<'_> {
        let first = Reachable::input(max);
        let mut region = BTreeMap::from([(first.clone(), Blocked::new())]);
        let mut queue = VecDeque::from([(first, Vec::new())]);

        while let Some((state, path)) = queue.pop_front() {
            if state.shape == Shape::Published {
                return Plan::Available(Chain { max, path });
            }
            let mut blocked = Blocked::new();
            for adapter in self.adapters_from(state.shape) {
                match state.through(adapter) {
                    Ok(next) => {
                        if let std::collections::btree_map::Entry::Vacant(entry) =
                            region.entry(next.clone())
                        {
                            entry.insert(Blocked::new());
                            let mut path = path.clone();
                            path.push(adapter);
                            queue.push_back((next, path));
                        }
                    }
                    Err(error) => {
                        blocked.insert(adapter.name, error.input);
                    }
                }
            }
            region.insert(state, blocked);
        }
        Plan::Unavailable(NoChain { max, region })
    }

    fn recheck(&self, previous: &NoChain) -> Option<NoChain> {
        let mut region = BTreeMap::new();
        for (state, old_blocked) in &previous.region {
            let mut blocked = Blocked::new();
            for adapter in self.adapters_from(state.shape) {
                if let Some(&input) = old_blocked.get(adapter.name)
                    && adapter.convert(input).is_err()
                {
                    blocked.insert(adapter.name, input);
                    continue;
                }

                match state.through(adapter) {
                    Ok(next) if previous.region.contains_key(&next) => {}
                    // The old region may include states that the current catalog cannot reach.
                    Ok(_) => return None,
                    Err(error) => {
                        blocked.insert(adapter.name, error.input);
                    }
                }
            }
            region.insert(state.clone(), blocked);
        }
        Some(NoChain {
            max: previous.max,
            region,
        })
    }

    pub fn validate(&self, max: u8, names: &[&str]) -> Result<Chain<'_>, InvalidChain> {
        let mut state = Reachable::input(max);
        let mut path = Vec::new();
        for &name in names {
            let adapter = self
                .0
                .get(name)
                .ok_or_else(|| InvalidChain::UnavailableAdapter(name.to_owned()))?;
            if state.shape != adapter.input {
                return Err(InvalidChain::WrongInputShape {
                    adapter: adapter.name,
                    expected: adapter.input,
                    actual: state.shape,
                });
            }
            state = state
                .through(adapter)
                .map_err(|error| error.report(adapter.name))?;
            path.push(adapter);
        }
        if state.shape == Shape::Published {
            Ok(Chain { max, path })
        } else {
            Err(InvalidChain::Unpublished(state.shape))
        }
    }
}

pub struct Chain<'a> {
    max: u8,
    path: Vec<&'a Adapter>,
}

impl Chain<'_> {
    pub fn names(&self) -> Vec<&'static str> {
        self.path.iter().map(|adapter| adapter.name).collect()
    }

    pub fn run(&self, input: Legacy) -> Option<Published> {
        if input.0 > self.max {
            return None;
        }
        let result = self
            .path
            .iter()
            .try_fold(Count::Legacy(input), |prior, adapter| {
                (adapter.apply)(prior)
            })?;
        Published::from_count(result)
    }
}
