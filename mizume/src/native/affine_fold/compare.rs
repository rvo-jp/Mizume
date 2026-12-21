//! Decide equality of two machines by propagating modular spans of reachable states.
use super::{Machine, byte_classes};
use crate::{
    model::{Id, Literal, ReturnValue},
    native::invert_odd_u32,
};
use std::collections::{BTreeMap, VecDeque};

const GENERATOR_LIMIT: usize = 4096;
const EDGE_LIMIT: usize = 250_000;

pub(in crate::native) struct Witness {
    pub(in crate::native) bytes: Vec<u8>,
    pub(in crate::native) before: ReturnValue,
    pub(in crate::native) after: ReturnValue,
}

/// Incremental span over wrapping 32-bit words. A pivot of 2^k can only
/// eliminate its multiples. Its annihilator can itself add a tail basis row.
struct Basis(Vec<Option<Vec<u32>>>);

impl Basis {
    fn insert(&mut self, row: Vec<u32>) -> bool {
        let mut additions = false;
        let mut waiting = vec![row];
        while let Some(mut row) = waiting.pop() {
            for index in 0..row.len() {
                let value = row[index];
                if value == 0 {
                    continue;
                }
                let shift = value.trailing_zeros();
                if let Some(old) = &self.0[index] {
                    let prior = old[index].trailing_zeros();
                    if shift >= prior {
                        let factor = value >> prior;
                        for (left, &right) in row[index..].iter_mut().zip(&old[index..]) {
                            *left = left.wrapping_sub(right.wrapping_mul(factor));
                        }
                        continue;
                    }
                }
                let inverse = invert_odd_u32(value >> shift);
                for word in &mut row[index..] {
                    *word = word.wrapping_mul(inverse);
                }
                if shift != 0 {
                    let annihilator = 1u32 << (u32::BITS - shift);
                    waiting.push(
                        row.iter()
                            .map(|word| word.wrapping_mul(annihilator))
                            .collect(),
                    );
                }
                if let Some(old) = self.0[index].replace(row) {
                    waiting.push(old);
                }
                additions = true;
                break;
            }
        }
        additions
    }
}

type Pair = (usize, usize);
type Path = Vec<u8>;

struct Candidate {
    pair: Pair,
    left: Vec<u32>,
    right: Vec<u32>,
    path: Path,
}

impl Candidate {
    fn values(&self) -> Vec<u32> {
        self.left
            .iter()
            .chain(&self.right)
            .copied()
            .chain([1])
            .collect()
    }
}

#[derive(Clone, Copy)]
pub(in crate::native) enum Relation {
    Equal,
    Extend(Id),
    Restrict(Id),
}

impl Relation {
    fn holds(self, before: &ReturnValue, after: &ReturnValue) -> Option<bool> {
        let (accept, protected, other) = match self {
            Self::Equal => return Some(before == after),
            Self::Extend(accept) => (accept, before, after),
            Self::Restrict(accept) => (accept, after, before),
        };
        let (ReturnValue::Record { fields: old, .. }, ReturnValue::Record { fields: new, .. }) =
            (protected, other)
        else {
            return None;
        };
        let (Literal::Boolean(kept), Literal::Boolean(revised)) =
            (old.get(&accept)?.scalar()?, new.get(&accept)?.scalar()?)
        else {
            return None;
        };
        Some(!kept || (revised && old == new))
    }
}

pub(in crate::native) fn compare(left: Machine, right: Machine) -> Option<Option<Witness>> {
    compare_with(left, right, Relation::Equal)
}

pub(in crate::native) fn compare_with(
    left: Machine,
    right: Machine,
    relation: Relation,
) -> Option<Option<Witness>> {
    let (_, alphabet) = byte_classes(left.modes.iter().chain(&right.modes), 256)?;
    let width = left.initial.len() + right.initial.len() + 1;
    let mut reached = BTreeMap::new();
    let initial = Candidate {
        pair: (left.start, right.start),
        left: left.initial.clone(),
        right: right.initial.clone(),
        path: vec![],
    };
    let mut add = |state: &Candidate| {
        reached
            .entry(state.pair)
            .or_insert_with(|| Basis(vec![None; width]))
            .insert(state.values())
    };
    add(&initial);
    let mut waiting = VecDeque::from([initial]);
    // Preserve the full small scalar-proof domain even if every byte is a
    // distinct update. Wider report proofs have a tighter expansion limit.
    let small = left.modes.len().max(right.modes.len()) <= 8 && width <= 3;
    let generator_limit = if small { 8192 } else { GENERATOR_LIMIT };
    let edge_limit = if small {
        generator_limit * 256
    } else {
        EDGE_LIMIT
    };
    let mut generators = 1;
    let mut edges = 0;
    while let Some(state) = waiting.pop_front() {
        let a = &left.modes[state.pair.0];
        let b = &right.modes[state.pair.1];
        let before = a.finish.evaluate(&state.left);
        let after = b.finish.evaluate(&state.right);
        // Acceptance flags are fixed in each finite mode. The remaining
        // equalities, when required for this mode pair, are affine in its span.
        if !relation.holds(&before, &after)? {
            return Some(Some(Witness {
                bytes: state.path,
                before,
                after,
            }));
        }
        edges += alphabet.len();
        if edges > edge_limit {
            return None;
        }
        for &byte in &alphabet {
            let (a, b) = (
                &a.transitions[usize::from(byte)],
                &b.transitions[usize::from(byte)],
            );
            let mut next = Candidate {
                pair: (a.mode, b.mode),
                left: a.update.iter().map(|row| row.value(&state.left)).collect(),
                right: b.update.iter().map(|row| row.value(&state.right)).collect(),
                path: vec![],
            };
            if add(&next) {
                generators += 1;
                if generators > generator_limit {
                    return None;
                }
                next.path.extend_from_slice(&state.path);
                next.path.push(byte);
                waiting.push_back(next);
            }
        }
    }

    Some(None)
}

#[cfg(test)]
mod tests {
    use super::Basis;

    #[test]
    fn modular_span_keeps_the_tail_of_an_even_pivot() {
        let mut span = Basis(vec![None; 2]);
        assert!(span.insert(vec![2, 1]));
        assert!(!span.insert(vec![0, 1 << 31]));
        assert!(span.insert(vec![1, 0]));
        assert!(!span.insert(vec![0, 1]));
        assert!(!span.insert(vec![u32::MAX, u32::MAX]));
    }
}
