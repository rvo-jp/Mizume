use std::{
    borrow::Borrow,
    cmp::Ordering,
    collections::{BTreeMap, HashMap},
    hash::{Hash, Hasher},
    ops::Bound::{Included, Unbounded},
};

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
struct Key(String);

impl Key {
    fn new(raw: &str) -> Self {
        Self(raw.to_ascii_lowercase())
    }
}

impl Borrow<str> for Key {
    fn borrow(&self) -> &str {
        self.0.as_str()
    }
}

struct DisplayKey {
    identity: Key,
    display: &'static str,
}

impl DisplayKey {
    fn new(display: &'static str) -> Self {
        Self {
            identity: Key::new(display),
            display,
        }
    }
}

impl PartialEq for DisplayKey {
    fn eq(&self, other: &Self) -> bool {
        self.identity == other.identity
    }
}

impl Eq for DisplayKey {}

impl PartialOrd for DisplayKey {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for DisplayKey {
    fn cmp(&self, other: &Self) -> Ordering {
        self.identity.cmp(&other.identity)
    }
}

impl Hash for DisplayKey {
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.identity.hash(state);
    }
}

impl Borrow<str> for DisplayKey {
    fn borrow(&self) -> &str {
        self.display
    }
}

#[test]
fn borrowed_display_breaks_lookups_while_one_canonical_key_works() {
    let lower = DisplayKey::new("zulu");
    let point = "zulu";
    let range = (Included(point), Included(point));
    let mut bad_hash = HashMap::from([(DisplayKey::new("Zulu"), 1)]);
    let mut bad_tree = BTreeMap::from([(DisplayKey::new("Zulu"), 1)]);

    assert_eq!(bad_hash.get(&lower), Some(&1));
    assert_eq!(bad_tree.get(&lower), Some(&1));
    assert_eq!(bad_hash.get(point), None);
    assert_eq!(bad_tree.get(point), None);
    assert_eq!(bad_tree.range::<str, _>(range).count(), 0);
    assert_eq!(bad_hash.remove(point), None);
    assert_eq!(bad_tree.remove(point), None);

    let mut hash = HashMap::from([(Key::new("Zulu"), 1)]);
    let mut tree = BTreeMap::from([(Key::new("Zulu"), 1)]);

    assert_eq!(hash.get(point), Some(&1));
    assert_eq!(tree.get(point), Some(&1));
    assert_eq!(tree.range::<str, _>(range).count(), 1);
    assert_eq!(hash.remove(point), Some(1));
    assert_eq!(tree.remove(point), Some(1));
}

fn first_order_change(mut inputs: Vec<&str>) -> Option<(&str, &str)> {
    inputs.sort_unstable();
    inputs.dedup();
    let projected: Vec<_> = inputs.iter().map(|raw| Key::new(raw)).collect();
    inputs
        .windows(2)
        .zip(projected.windows(2))
        .find(|(_, pair)| pair[0] >= pair[1])
        .map(|(original, _)| (original[0], original[1]))
}

#[test]
fn stored_keys_can_keep_order_while_a_query_cut_moves() {
    let old = BTreeMap::from([("G", 1), ("M", 2)]);
    let new: BTreeMap<_, _> = old
        .iter()
        .map(|(&raw, &value)| (Key::new(raw), value))
        .collect();
    let endpoint = "a";

    assert_eq!(first_order_change(old.keys().copied().collect()), None);
    for (&raw, value) in &old {
        let query = Key::new(raw);
        assert_eq!(new.get::<str>(query.borrow()), Some(value));
    }
    let query = Key::new(endpoint);
    assert_eq!(old.get(endpoint), new.get::<str>(query.borrow()));

    assert_eq!(
        old.range::<str, _>((Included(endpoint), Unbounded)).count(),
        0
    );
    let selected: Vec<_> = new
        .range::<str, _>((Included(query.borrow()), Unbounded))
        .map(|(_, &value)| value)
        .collect();
    assert_eq!(selected, [1, 2]);

    assert_eq!(
        first_order_change(old.keys().copied().chain([endpoint]).collect()),
        Some(("M", "a")),
    );
}

#[test]
fn collapsing_two_keys_cannot_preserve_independent_removals() {
    let mut old = BTreeMap::from([("SKU", 1), ("sku", 2)]);
    assert_eq!(
        first_order_change(old.keys().copied().collect()),
        Some(("SKU", "sku"))
    );

    let mut new = BTreeMap::new();
    assert_eq!(new.insert(Key::new("SKU"), 1), None);
    assert_eq!(new.insert(Key::new("sku"), 2), Some(1));

    assert_eq!(old.remove("SKU"), Some(1));
    assert_eq!(old.get("sku"), Some(&2));
    assert_eq!(new.remove("sku"), Some(2));
    assert_eq!(new.get("sku"), None);
}
