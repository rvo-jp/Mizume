//! Derive a bounded byte history from unambiguous multibyte starts.
use super::CopySchedule;
use std::collections::{BTreeMap, VecDeque};

const HISTORY: usize = 3;
const MAX_PATTERNS: usize = 128;
const MAX_HISTORY_STATES: usize = 4096;

#[derive(Clone, Copy, Default, Eq, Ord, PartialEq, PartialOrd)]
pub(crate) struct Mask([u64; 4]);

impl Mask {
    fn singleton(byte: u8) -> Self {
        let mut set = Self::default();
        set.0[usize::from(byte / 64)] = 1 << (byte % 64);
        set
    }

    pub(crate) fn contains(self, byte: u8) -> bool {
        self.0[usize::from(byte / 64)] & (1 << (byte % 64)) != 0
    }

    pub(crate) fn ranges(self) -> Vec<(u8, u8)> {
        let mut ranges: Vec<(u8, u8)> = Vec::new();
        for byte in (0..=u8::MAX).filter(|&byte| self.contains(byte)) {
            if let Some((_, end)) = ranges.last_mut()
                && end.checked_add(1) == Some(byte)
            {
                *end = byte;
            } else {
                ranges.push((byte, byte));
            }
        }
        ranges
    }

    fn include(&mut self, other: Self) {
        for (part, included) in self.0.iter_mut().zip(other.0) {
            *part |= included;
        }
    }

    fn intersects(self, other: Self) -> bool {
        self.0.iter().zip(other.0).any(|(&a, b)| a & b != 0)
    }
}

struct Pattern {
    bytes: Vec<Mask>,
    weights: Vec<u8>,
}

pub(crate) struct Weight {
    pub(crate) distance: usize,
    pub(crate) value: u8,
    pub(crate) starts: Mask,
}

pub(crate) struct Counter {
    pub(crate) word: usize,
    pub(crate) weights: Vec<Weight>,
}

pub(crate) struct Restriction {
    pub(crate) distance: usize,
    pub(crate) starts: Mask,
    pub(crate) allowed: Mask,
}

pub(crate) struct LocalScan {
    pub(crate) dead: usize,
    pub(crate) offset: usize,
    pub(crate) captures: Vec<usize>,
    pub(crate) starts: Mask,
    pub(crate) continuations: Mask,
    pub(crate) overlapping_octets: bool,
    pub(crate) needs: [Mask; HISTORY],
    pub(crate) restrictions: Vec<Restriction>,
    pub(crate) counters: Vec<Counter>,
    pub(crate) histories: Vec<i16>,
}

fn transition(layout: &CopySchedule, state: usize, class: usize) -> &super::CopyAction {
    &layout.transitions[state * layout.class_count + class]
}

fn patterns(
    layout: &CopySchedule,
    alphabet: &[Mask],
    counters: &[usize],
    dead: usize,
    state: usize,
    prefix: &mut Vec<Mask>,
    results: &mut Vec<Pattern>,
) -> Option<()> {
    if prefix.len() > HISTORY {
        return None;
    }
    let mut by_target = BTreeMap::<_, Mask>::new();
    for (class, &bytes) in alphabet.iter().enumerate() {
        let action = transition(layout, state, class);
        if action.mode != dead {
            let weights: Vec<_> = counters
                .iter()
                .map(|&word| action.words[word].1 as u8)
                .collect();
            by_target
                .entry((action.mode, weights))
                .or_default()
                .include(bytes);
        }
    }
    for ((target, weights), bytes) in by_target {
        prefix.push(bytes);
        if target == 0 {
            if results.len() >= MAX_PATTERNS {
                return None;
            }
            results.push(Pattern {
                bytes: prefix.clone(),
                weights,
            });
        } else {
            patterns(layout, alphabet, counters, dead, target, prefix, results)?;
        }
        prefix.pop();
    }
    Some(())
}

impl LocalScan {
    pub(super) fn derive(layout: &CopySchedule) -> Option<Self> {
        if layout.class_count.pow(HISTORY as u32) > MAX_HISTORY_STATES {
            return None;
        }
        let offset = (0..layout.words.len()).find(|&word| {
            layout
                .transitions
                .iter()
                .all(|action| action.words[word] == (word, 1))
        })?;
        let dead =
            (1..layout.modes).find(|&mode| {
                (0..layout.class_count).all(|class| {
                    let action = transition(layout, mode, class);
                    action.mode == mode
                        && action.words.iter().enumerate().all(|(word, &assignment)| {
                            assignment == (word, u32::from(word == offset))
                        })
                })
            })?;

        let live_edges = layout
            .transitions
            .iter()
            .enumerate()
            .filter(|(_, action)| action.mode != dead)
            .map(|(index, action)| (index / layout.class_count, action));
        let mut captures = Vec::new();
        let mut counters = Vec::new();
        for word in (0..layout.words.len()).filter(|&word| word != offset) {
            if live_edges.clone().all(|(origin, edge)| {
                let source = if origin == 0 { offset } else { word };
                edge.words[word] == (source, 0)
            }) {
                captures.push(word);
            } else if !live_edges.clone().all(|(_, edge)| {
                let (source, increment) = edge.words[word];
                source == word && increment <= 15 && (increment == 0 || edge.mode == 0)
            }) {
                return None;
            } else if live_edges.clone().any(|(_, edge)| edge.words[word].1 != 0) {
                counters.push(word);
            }
        }

        let mut alphabet = vec![Mask::default(); layout.class_count];
        let mut representatives = vec![0; layout.class_count];
        for (byte, &class) in (0..=u8::MAX).zip(&layout.classes) {
            alphabet[usize::from(class)].include(Mask::singleton(byte));
            representatives[usize::from(class)] = byte;
        }
        let mut units = Vec::new();
        patterns(
            layout,
            &alphabet,
            &counters,
            dead,
            0,
            &mut Vec::new(),
            &mut units,
        )?;
        let single = units.iter().find(|unit| unit.bytes.len() == 1)?.bytes[0];
        let neutral = representatives
            .iter()
            .position(|&byte| single.contains(byte))?;
        let mut starts = Mask::default();
        let mut multibyte_starts = Mask::default();
        let mut continuations = Mask::default();
        for unit in &units {
            let (first, tail) = unit.bytes.split_first()?;
            if starts.intersects(*first) {
                return None;
            }
            starts.include(*first);
            if !tail.is_empty() {
                multibyte_starts.include(*first);
            }
            for byte in tail {
                continuations.include(*byte);
            }
        }
        if multibyte_starts.intersects(continuations) {
            return None;
        }

        let mut needs = [Mask::default(); HISTORY];
        let mut limits = BTreeMap::<_, Mask>::new();
        let mut weights = vec![BTreeMap::<_, Mask>::new(); counters.len()];
        for unit in &units {
            let (&first, tail) = unit.bytes.split_first()?;
            for (prior, &allowed) in tail.iter().enumerate() {
                needs[prior].include(first);
                if allowed != continuations {
                    limits
                        .entry((prior + 1, allowed))
                        .or_default()
                        .include(first);
                }
            }
            for (&value, cases) in unit.weights.iter().zip(&mut weights) {
                if value != 0 {
                    cases.entry((tail.len(), value)).or_default().include(first);
                }
            }
        }
        let restrictions = limits
            .into_iter()
            .map(|((distance, allowed), starts)| Restriction {
                distance,
                starts,
                allowed,
            })
            .collect();
        let counters = counters
            .into_iter()
            .zip(weights)
            .map(|(word, cases)| Counter {
                word,
                weights: cases
                    .into_iter()
                    .map(|((distance, value), starts)| Weight {
                        distance,
                        value,
                        starts,
                    })
                    .collect(),
            })
            .collect();
        let mut scan = Self {
            dead,
            offset,
            captures,
            starts,
            continuations,
            overlapping_octets: starts.intersects(continuations),
            needs,
            restrictions,
            counters,
            histories: vec![-1; layout.class_count.pow(HISTORY as u32)],
        };
        scan.confirm(layout, &representatives, neutral)?;
        Some(scan)
    }

    /// A valid prefix (including the last three actual octets) is sufficient
    /// to reproduce both the continuation mode and all deltas the vector scan
    /// can accumulate before its first mismatching group.
    fn confirm(&mut self, layout: &CopySchedule, alphabet: &[u8], neutral: usize) -> Option<()> {
        let classes = alphabet.len();
        let history_index = |prev: [usize; HISTORY]| {
            prev.into_iter()
                .fold(0, |value, byte| value * classes + byte)
        };
        let mut pending = VecDeque::from([(0, [neutral; HISTORY])]);
        while let Some((mode, previous)) = pending.pop_front() {
            let index = history_index(previous);
            let found = &mut self.histories[index];
            if *found != -1 {
                if *found != mode as i16 {
                    return None;
                }
                continue;
            }
            *found = mode as i16;
            let before = previous.map(|class| alphabet[class]);
            let needs_continuation = before
                .into_iter()
                .zip(self.needs)
                .any(|(byte, allowed)| allowed.contains(byte));
            for (class, &byte) in alphabet.iter().enumerate() {
                let action = transition(layout, mode, class);
                let in_range = if needs_continuation {
                    self.continuations.contains(byte)
                } else {
                    self.starts.contains(byte)
                };
                let valid = in_range
                    && self.restrictions.iter().all(|rule| {
                        !rule.starts.contains(before[rule.distance - 1])
                            || rule.allowed.contains(byte)
                    });
                if valid != (action.mode != self.dead) {
                    return None;
                }
                if valid {
                    for counter in &self.counters {
                        let increment: u32 = counter
                            .weights
                            .iter()
                            .filter(|rule| {
                                if rule.distance == 0 {
                                    !needs_continuation && rule.starts.contains(byte)
                                } else {
                                    rule.starts.contains(before[rule.distance - 1])
                                }
                            })
                            .map(|rule| u32::from(rule.value))
                            .sum();
                        if increment != action.words[counter.word].1 {
                            return None;
                        }
                    }
                    pending.push_back((action.mode, [class, previous[0], previous[1]]));
                }
            }
        }
        Some(())
    }
}
