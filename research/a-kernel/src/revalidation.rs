//! Rechecks a staged derivation against current observations.
//!
//! A recipe's result must be determined by its declared inputs and recipe revision.
//! Check results can be observations for later recipes. Missing inputs never
//! inherit values from a previous run.

use std::collections::BTreeMap;

struct Checked<K, V> {
    recipe_revision: u32,
    inputs: BTreeMap<K, V>,
    result: V,
}

pub struct Record<K, V>(BTreeMap<K, Checked<K, V>>);

#[derive(Debug, Eq, PartialEq)]
pub enum Action<K> {
    Reused,
    Rechecked,
    Missing(Vec<K>),
}

pub struct Run<'a, K, V> {
    previous: Option<&'a Record<K, V>>,
    current: BTreeMap<K, V>,
    recorded: BTreeMap<K, Checked<K, V>>,
}

impl<'a, K: Copy + Ord, V: Clone + Eq> Run<'a, K, V> {
    pub fn new(previous: Option<&'a Record<K, V>>) -> Self {
        Self {
            previous,
            current: BTreeMap::new(),
            recorded: BTreeMap::new(),
        }
    }

    pub fn observe(&mut self, key: K, value: V) {
        assert!(
            !self.current.contains_key(&key),
            "observation already supplied"
        );
        self.current.insert(key, value);
    }

    pub fn get(&self, key: K) -> Option<&V> {
        self.current.get(&key)
    }

    /// Requests a recipe after its prerequisites have been observed or requested.
    /// Evaluation failures propagate without recording a result.
    pub fn check<E>(
        &mut self,
        key: K,
        recipe_revision: u32,
        prerequisites: &[K],
        evaluate: impl FnOnce(&BTreeMap<K, V>) -> Result<V, E>,
    ) -> Result<Action<K>, E> {
        assert!(!self.current.contains_key(&key), "recipe already resolved");
        let missing: Vec<_> = prerequisites
            .iter()
            .copied()
            .filter(|input| !self.current.contains_key(input))
            .collect();
        if !missing.is_empty() {
            return Ok(Action::Missing(missing));
        }

        let inputs: BTreeMap<_, _> = prerequisites
            .iter()
            .map(|&input| (input, self.current[&input].clone()))
            .collect();
        let previous = self.previous.and_then(|record| record.0.get(&key));
        let (result, action) = match previous {
            Some(checked)
                if checked.recipe_revision == recipe_revision && checked.inputs == inputs =>
            {
                (checked.result.clone(), Action::Reused)
            }
            _ => (evaluate(&inputs)?, Action::Rechecked),
        };
        self.current.insert(key, result.clone());
        self.recorded.insert(
            key,
            Checked {
                recipe_revision,
                inputs,
                result,
            },
        );
        Ok(action)
    }

    pub fn finish(self) -> Record<K, V> {
        Record(self.recorded)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::convert::Infallible;

    #[test]
    fn a_changed_recipe_rechecks_even_with_the_same_empty_observation() {
        let mut before = Run::new(None);
        before.observe("input", "");
        before
            .check("result", 1, &["input"], |_| Ok::<_, Infallible>("old"))
            .unwrap();
        let before = before.finish();

        let mut after = Run::new(Some(&before));
        assert_eq!(
            after.check("result", 2, &["input"], |_| Ok::<_, Infallible>("new")),
            Ok(Action::Missing(vec!["input"]))
        );
        after.observe("input", "");
        assert_eq!(
            after.check("result", 2, &["input"], |_| Ok::<_, Infallible>("new")),
            Ok(Action::Rechecked)
        );
        assert_eq!(after.get("result"), Some(&"new"));
    }
}
