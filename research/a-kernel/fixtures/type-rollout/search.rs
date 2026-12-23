use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::error::Error;

pub type ProbeError = Box<dyn Error>;
pub type State = Vec<usize>;
pub type Schedule = Vec<State>;

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct Subject<'a> {
    pub context: &'a str,
    pub sender: &'a str,
    pub reader: &'a str,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Observation {
    FullRange,
    FirstMismatch { input: u8, output: Option<u8> },
}

impl Observation {
    /// The probe ran from zero in order and stopped only at a mismatch.
    fn covers(self, maximum: u8) -> bool {
        match self {
            Self::FullRange => true,
            Self::FirstMismatch { input, .. } => maximum < input,
        }
    }
}

pub struct Observations<'a, F> {
    probe: F,
    results: BTreeMap<Subject<'a>, Observation>,
}

impl<'a, F> Observations<'a, F>
where
    F: FnMut(Subject<'a>) -> Result<Observation, ProbeError>,
{
    pub fn new(probe: F) -> Self {
        Self {
            probe,
            results: BTreeMap::new(),
        }
    }

    pub fn observe(&mut self, subject: Subject<'a>) -> Result<Observation, ProbeError> {
        use std::collections::btree_map::Entry;
        match self.results.entry(subject) {
            Entry::Occupied(entry) => Ok(*entry.get()),
            Entry::Vacant(entry) => Ok(*entry.insert((self.probe)(subject)?)),
        }
    }

    pub fn probe_count(&self) -> usize {
        self.results.len()
    }
}

#[derive(Clone, Copy)]
pub struct Channel {
    pub sender: usize,
    pub reader: usize,
    pub maximum: u8,
}

/// All role lists start with the live revision and end with the desired revision.
/// The release policy authorizes moving one role to any later listed revision.
/// The channel contract is independent of roles outside the observed pair in
/// this build context.
pub struct Rollout<'a> {
    pub revisions: &'a [&'a [&'a str]],
    pub channels: &'a [Channel],
    pub context: &'a str,
}

impl<'a> Rollout<'a> {
    fn subject(&self, state: &[usize], sender: usize, reader: usize) -> Subject<'a> {
        Subject {
            context: self.context,
            sender: self.revisions[sender][state[sender]],
            reader: self.revisions[reader][state[reader]],
        }
    }

    pub fn search(
        &self,
        mut observe: impl FnMut(Subject<'a>) -> Result<Observation, ProbeError>,
    ) -> Result<Option<Schedule>, ProbeError> {
        let goal: State = self
            .revisions
            .iter()
            .map(|revisions| revisions.len().checked_sub(1).ok_or("empty revision list"))
            .collect::<Result<_, _>>()?;
        if self
            .channels
            .iter()
            .any(|channel| channel.sender >= goal.len() || channel.reader >= goal.len())
        {
            return Err("channel role index is out of range".into());
        }

        let first = vec![0; goal.len()];
        for &Channel {
            sender,
            reader,
            maximum,
        } in self.channels
        {
            if !observe(self.subject(&first, sender, reader))?.covers(maximum) {
                return Ok(None);
            }
        }

        let mut seen = BTreeSet::from([first.clone()]);
        let mut queue = VecDeque::from([vec![first]]);
        while let Some(path) = queue.pop_front() {
            let current = path.last().expect("a schedule contains its start");
            if *current == goal {
                return Ok(Some(path));
            }
            for (role, &revision) in current.iter().enumerate() {
                for next in revision + 1..=goal[role] {
                    let mut candidate = current.clone();
                    candidate[role] = next;
                    if !seen.insert(candidate.clone()) {
                        continue;
                    }
                    let mut compatible = true;
                    for &Channel {
                        sender,
                        reader,
                        maximum,
                    } in self.channels
                    {
                        if role != sender && role != reader {
                            continue;
                        }
                        if !observe(self.subject(&candidate, sender, reader))?.covers(maximum) {
                            compatible = false;
                            break;
                        }
                    }
                    if compatible {
                        let mut extended = path.clone();
                        extended.push(candidate);
                        queue.push_back(extended);
                    }
                }
            }
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_probe_error_leaves_no_compatibility_observation() {
        let subject = Subject {
            context: "default",
            sender: "legacy",
            reader: "bridge",
        };
        let mut first = true;
        let mut observations = Observations::new(|_| {
            if std::mem::take(&mut first) {
                Err("probe process could not run".into())
            } else {
                Ok(Observation::FullRange)
            }
        });
        assert!(observations.observe(subject).is_err());
        assert_eq!(observations.probe_count(), 0);
        assert_eq!(
            observations.observe(subject).unwrap(),
            Observation::FullRange
        );
        assert_eq!(observations.probe_count(), 1);
    }
}
