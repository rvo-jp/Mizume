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

    fn through(&self, adapter: &Adapter) -> Result<Self, InvalidChain> {
        if self.shape != adapter.input {
            return Err(InvalidChain::WrongInputShape {
                adapter: adapter.name,
                expected: adapter.input,
                actual: self.shape,
            });
        }
        let values = self
            .values
            .iter()
            .map(|&input| {
                let output = (adapter.apply)(input).ok_or(InvalidChain::RejectedInput {
                    adapter: adapter.name,
                    input,
                })?;
                if output.meaning() != input.meaning() {
                    return Err(InvalidChain::ChangedCount {
                        adapter: adapter.name,
                        input,
                        output,
                    });
                }
                Ok(output)
            })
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

        let first = Reachable::input(max);
        let mut visited = BTreeSet::from([first.clone()]);
        let mut queue = VecDeque::from([(first, Vec::new())]);

        while let Some((state, path)) = queue.pop_front() {
            if state.shape == Shape::Published {
                return Some(Chain { max, path });
            }
            for adapter in self
                .0
                .values()
                .filter(|adapter| adapter.input == state.shape)
            {
                let Ok(next) = state.through(adapter) else {
                    continue;
                };
                if visited.insert(next.clone()) {
                    let mut path = path.clone();
                    path.push(adapter);
                    queue.push_back((next, path));
                }
            }
        }
        None
    }

    pub fn validate(&self, max: u8, names: &[&str]) -> Result<Chain<'_>, InvalidChain> {
        let mut state = Reachable::input(max);
        let mut path = Vec::new();
        for &name in names {
            let adapter = self
                .0
                .get(name)
                .ok_or_else(|| InvalidChain::UnavailableAdapter(name.to_owned()))?;
            state = state.through(adapter)?;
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
