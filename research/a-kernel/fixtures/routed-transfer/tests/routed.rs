use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, MutexGuard, TryLockError};

const SOURCE: usize = 0;
const FORMER: usize = 1;
const CURRENT: usize = 2;
const SOURCE_ALIAS: usize = 3;

#[derive(Clone, Debug, PartialEq, Eq)]
struct Node {
    target: usize,
    units: u32,
}

fn initial_nodes() -> [Node; 3] {
    [
        Node {
            target: FORMER,
            units: 10,
        },
        Node {
            target: SOURCE,
            units: 0,
        },
        Node {
            target: SOURCE,
            units: 0,
        },
    ]
}

type SharedNode = Arc<Mutex<Node>>;

fn locations() -> [SharedNode; 4] {
    let [source, former, current] = initial_nodes().map(|node| Arc::new(Mutex::new(node)));
    [Arc::clone(&source), former, current, source]
}

#[derive(Debug, PartialEq, Eq)]
enum Outcome {
    Moved(usize),
    SameResource,
}

#[derive(Debug, PartialEq, Eq)]
enum Failed {
    Poison,
    NotEnough,
    Overflow,
    InvalidTotal,
}

fn transfer_units(source: &mut Node, target: &mut Node, units: u32) -> Result<(), Failed> {
    let remaining = source.units.checked_sub(units).ok_or(Failed::NotEnough)?;
    let resulting = target.units.checked_add(units).ok_or(Failed::Overflow)?;
    source.units = remaining;
    target.units = resulting;
    Ok(())
}

fn identity(node: &SharedNode) -> usize {
    Arc::as_ptr(node).addr()
}

type LockedNodes<'a> = BTreeMap<usize, MutexGuard<'a, Node>>;

fn lock_nodes<'a>(nodes: &[&'a SharedNode]) -> Result<LockedNodes<'a>, Failed> {
    let mut nodes = nodes.to_vec();
    nodes.sort_unstable_by_key(|node| identity(node));
    nodes.dedup_by_key(|node| identity(node));
    nodes
        .into_iter()
        .map(|node| {
            let guard = node.lock().map_err(|_| Failed::Poison)?;
            Ok((identity(node), guard))
        })
        .collect()
}

#[derive(Default)]
struct Observations<'a> {
    reads: BTreeMap<usize, (&'a SharedNode, Node)>,
}

impl<'a> Observations<'a> {
    fn read(&mut self, node: &'a SharedNode) -> Result<Node, Failed> {
        use std::collections::btree_map::Entry;

        Ok(match self.reads.entry(identity(node)) {
            Entry::Occupied(entry) => entry.get().1.clone(),
            Entry::Vacant(entry) => {
                let observed = node.lock().map_err(|_| Failed::Poison)?.clone();
                entry.insert((node, observed)).1.clone()
            }
        })
    }

    fn validate<T>(
        self,
        writes: &[&'a SharedNode],
        decision: impl FnOnce(&mut LockedNodes<'a>) -> Result<T, Failed>,
    ) -> Result<Option<T>, Failed> {
        let mut required = writes.to_vec();
        required.extend(self.reads.values().map(|(node, _)| *node));
        let mut locked = lock_nodes(&required)?;
        if self
            .reads
            .iter()
            .any(|(id, (_, expected))| *locked[id] != *expected)
        {
            return Ok(None);
        }
        decision(&mut locked).map(Some)
    }
}

struct ProposedTransfer<'a> {
    observations: Observations<'a>,
    source: &'a SharedNode,
    recipient: &'a SharedNode,
    route: usize,
}

impl<'a> ProposedTransfer<'a> {
    fn new(locations: &'a [SharedNode; 4], source: usize) -> Result<Self, Failed> {
        let source = &locations[source];
        let mut observations = Observations::default();
        let route = observations.read(source)?.target;
        Ok(Self {
            observations,
            source,
            recipient: &locations[route],
            route,
        })
    }

    fn apply(self, units: u32) -> Result<Option<Outcome>, Failed> {
        let source_id = identity(self.source);
        let recipient_id = identity(self.recipient);

        self.observations.validate(&[self.recipient], |locked| {
            if source_id == recipient_id {
                return Ok(Outcome::SameResource);
            }

            let mut recipient = locked
                .remove(&recipient_id)
                .expect("recipient in acquired set");
            let source = locked.get_mut(&source_id).expect("source in acquired set");
            transfer_units(source, &mut recipient, units)?;
            Ok(Outcome::Moved(self.route))
        })
    }
}

fn transfer(locations: &[SharedNode; 4], source: usize, units: u32) -> Result<Outcome, Failed> {
    loop {
        if let Some(outcome) = ProposedTransfer::new(locations, source)?.apply(units)? {
            return Ok(outcome);
        }
    }
}

#[test]
fn route_change_requires_replanning_before_any_mutation() {
    let locations = locations();
    let proposed = ProposedTransfer::new(&locations, SOURCE).unwrap();
    assert_eq!(proposed.route, FORMER);

    // Force the interval between planning the operation and acquiring its working set.
    locations[SOURCE].lock().unwrap().target = CURRENT;
    assert_eq!(proposed.apply(3), Ok(None));
    assert_eq!(locations[SOURCE].lock().unwrap().units, 10);
    assert_eq!(locations[FORMER].lock().unwrap().units, 0);
    assert_eq!(transfer(&locations, SOURCE, 3), Ok(Outcome::Moved(CURRENT)));
    assert_eq!(locations[SOURCE].lock().unwrap().units, 7);
    assert_eq!(locations[CURRENT].lock().unwrap().units, 3);
}

#[test]
fn distinct_logical_names_can_require_the_same_guard() {
    let locations = locations();
    locations[SOURCE].lock().unwrap().target = SOURCE_ALIAS;
    let guard = locations[SOURCE].lock().unwrap();
    assert!(matches!(
        locations[SOURCE_ALIAS].try_lock(),
        Err(TryLockError::WouldBlock)
    ));
    drop(guard);

    assert_eq!(transfer(&locations, SOURCE, 3), Ok(Outcome::SameResource));
    assert_eq!(locations[SOURCE].lock().unwrap().units, 10);
}

#[test]
fn balanced_transfer_is_atomic_under_parallel_calls_and_errors() {
    let locations = locations();
    locations[FORMER].lock().unwrap().units = 10;
    std::thread::scope(|s| {
        let a = s.spawn(|| transfer(&locations, SOURCE, 3));
        let b = s.spawn(|| transfer(&locations, FORMER, 4));
        assert_eq!(a.join().unwrap(), Ok(Outcome::Moved(FORMER)));
        assert_eq!(b.join().unwrap(), Ok(Outcome::Moved(SOURCE)));
    });
    assert_eq!(locations[SOURCE].lock().unwrap().units, 11);
    assert_eq!(locations[FORMER].lock().unwrap().units, 9);

    assert_eq!(transfer(&locations, SOURCE, 12), Err(Failed::NotEnough));
    assert_eq!(locations[SOURCE].lock().unwrap().units, 11);
    assert_eq!(locations[FORMER].lock().unwrap().units, 9);
}

#[test]
fn ordinary_stm_retries_the_route_read_and_stages_writes() {
    use std::sync::{
        Barrier,
        atomic::{AtomicUsize, Ordering::Relaxed},
    };
    use stm::{TVar, atomically};

    let [source, former, current] = initial_nodes().map(TVar::new);
    let locations = [source.clone(), former, current, source];
    let route_read = Barrier::new(2);
    let route_changed = Barrier::new(2);
    let attempts = AtomicUsize::new(0);

    std::thread::scope(|scope| {
        let worker = scope.spawn(|| {
            atomically(|transaction| {
                let mut origin = locations[SOURCE].read(transaction)?;
                let route = origin.target;

                // Observe the first attempt and force the same interleaving as the Mutex fixture.
                if attempts.fetch_add(1, Relaxed) == 0 {
                    route_read.wait();
                    route_changed.wait();
                }

                let destination = &locations[route];
                if TVar::ref_eq(&locations[SOURCE], destination) {
                    return Ok(Ok(Outcome::SameResource));
                }

                let mut recipient = destination.read(transaction)?;
                if let Err(error) = transfer_units(&mut origin, &mut recipient, 3) {
                    return Ok(Err(error));
                }
                locations[SOURCE].write(transaction, origin)?;
                destination.write(transaction, recipient)?;

                Ok(Ok(Outcome::Moved(route)))
            })
        });
        route_read.wait();
        atomically(|transaction| {
            locations[SOURCE].modify(transaction, |mut node| {
                node.target = CURRENT;
                node
            })
        });
        route_changed.wait();
        assert_eq!(worker.join().unwrap(), Ok(Outcome::Moved(CURRENT)));
    });

    assert!(attempts.load(Relaxed) >= 2);
    assert_eq!(locations[SOURCE].read_atomic().units, 7);
    assert_eq!(locations[FORMER].read_atomic().units, 0);
    assert_eq!(locations[CURRENT].read_atomic().units, 3);
}

fn check_total(total: u32) -> Result<(), Failed> {
    if total == 10 {
        Ok(())
    } else {
        Err(Failed::InvalidTotal)
    }
}

#[test]
fn a_rejection_also_requires_a_validated_snapshot() {
    let locations = locations();
    let mut candidate = Observations::default();
    let source = candidate.read(&locations[SOURCE]).unwrap().units;
    assert_eq!(transfer(&locations, SOURCE, 10), Ok(Outcome::Moved(FORMER)));
    let recipient = candidate.read(&locations[FORMER]).unwrap().units;

    // The two reads total 20 even though the transfer conserves the actual total of 10.
    let decision = check_total(source + recipient);
    assert_eq!(decision, Err(Failed::InvalidTotal));
    assert_eq!(candidate.validate(&[], |_| decision), Ok(None));

    let mut fresh = Observations::default();
    let source = fresh.read(&locations[SOURCE]).unwrap().units;
    let recipient = fresh.read(&locations[FORMER]).unwrap().units;
    assert_eq!(
        fresh.validate(&[], |_| check_total(source + recipient)),
        Ok(Some(()))
    );
}

#[test]
fn ordinary_stm_validates_reads_enrolled_in_the_transaction() {
    use std::sync::{
        Barrier,
        atomic::{AtomicUsize, Ordering::Relaxed},
    };
    use stm::{TVar, atomically};

    for track_reads in [true, false] {
        let [source, recipient, _] = initial_nodes().map(TVar::new);
        let first_read = Barrier::new(2);
        let changed = Barrier::new(2);
        let attempts = AtomicUsize::new(0);

        let result = std::thread::scope(|scope| {
            let worker = scope.spawn(|| {
                atomically(|transaction| {
                    let mut read = |node: &TVar<Node>| {
                        if track_reads {
                            node.read(transaction)
                        } else {
                            Ok(node.read_atomic())
                        }
                    };
                    let prior = read(&source)?.units;
                    if attempts.fetch_add(1, Relaxed) == 0 {
                        first_read.wait();
                        changed.wait();
                    }
                    let later = read(&recipient)?.units;
                    Ok(check_total(prior + later))
                })
            });
            first_read.wait();
            atomically(|transaction| {
                let mut from = source.read(transaction)?;
                let mut to = recipient.read(transaction)?;
                transfer_units(&mut from, &mut to, 10).unwrap();
                source.write(transaction, from)?;
                recipient.write(transaction, to)
            });
            changed.wait();
            worker.join().unwrap()
        });

        if track_reads {
            assert_eq!(result, Ok(()));
            assert!(attempts.load(Relaxed) >= 2);
        } else {
            assert_eq!(result, Err(Failed::InvalidTotal));
            assert_eq!(attempts.load(Relaxed), 1);
        }
    }
}
