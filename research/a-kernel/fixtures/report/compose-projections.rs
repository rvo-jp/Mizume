use std::collections::BTreeMap;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Unit {
    Gram,
    Kilogram,
}

impl Unit {
    fn number(self, kilograms: u8) -> u32 {
        let kilograms = u32::from(kilograms);
        match self {
            Self::Gram => kilograms * 1000,
            Self::Kilogram => kilograms,
        }
    }

    fn grams(self, number: u32) -> u32 {
        match self {
            Self::Gram => number,
            Self::Kilogram => number * 1000,
        }
    }
}

struct Row {
    key: u8,
    name: &'static str,
    kilograms: u8,
}

const SNAPSHOT: &[Row] = &[
    Row {
        key: 10,
        name: "flour",
        kilograms: 2,
    },
    Row {
        key: 20,
        name: "salt",
        kilograms: 5,
    },
    Row {
        key: 30,
        name: "oats",
        kilograms: 3,
    },
];

#[derive(Debug)]
struct Amount {
    key: u8,
    number: u32,
    unit: Unit,
}

fn amounts(rows: &[Row], unit: Unit) -> Vec<Amount> {
    rows.iter()
        .map(|row| Amount {
            key: row.key,
            number: unit.number(row.kilograms),
            unit,
        })
        .collect()
}

#[derive(Debug)]
struct Heading {
    key: u8,
    name: &'static str,
    unit: Unit,
}

fn headings(rows: &[Row], unit: Unit) -> Vec<Heading> {
    rows.iter()
        .map(|row| Heading {
            key: row.key,
            name: row.name,
            unit,
        })
        .collect()
}

fn check_amounts(amounts: &[Amount]) {
    assert_eq!(amounts.len(), 2);
    assert!(amounts.windows(2).all(|pair| pair[0].key < pair[1].key));
    for amount in amounts {
        let row = SNAPSHOT.iter().find(|row| row.key == amount.key).unwrap();
        assert_eq!(
            amount.unit.grams(amount.number),
            u32::from(row.kilograms) * 1000
        );
    }
}

fn check_headings(headings: &[Heading], declared_unit: Unit) {
    assert_eq!(headings.len(), 2);
    assert!(headings.windows(2).all(|pair| pair[0].key < pair[1].key));
    for heading in headings {
        let row = SNAPSHOT.iter().find(|row| row.key == heading.key).unwrap();
        assert_eq!(heading.name, row.name);
        assert_eq!(heading.unit, declared_unit);
    }
}

fn join_by_key<'a>(
    left: &'a [Amount],
    right: &'a [Heading],
) -> Option<Vec<(&'a Amount, &'a Heading)>> {
    let amounts: BTreeMap<_, _> = left.iter().map(|amount| (amount.key, amount)).collect();
    let headings: BTreeMap<_, _> = right.iter().map(|heading| (heading.key, heading)).collect();
    if amounts.len() != left.len()
        || headings.len() != right.len()
        || !amounts.keys().eq(headings.keys())
    {
        return None;
    }
    Some(
        amounts
            .into_iter()
            .zip(headings)
            .map(|((_, amount), (_, heading))| (amount, heading))
            .collect(),
    )
}

fn join_with_unit_check<'a>(
    amounts: &'a [Amount],
    headings: &'a [Heading],
) -> Option<Vec<(&'a Amount, &'a Heading)>> {
    join_by_key(amounts, headings).filter(|rows| {
        rows.iter()
            .all(|(amount, heading)| amount.unit == heading.unit)
    })
}

#[test]
fn one_snapshot_sorted_keys_and_count_do_not_bind_row_identity() {
    let quantity = amounts(&SNAPSHOT[..2], Unit::Gram);
    let text = headings(&SNAPSHOT[1..], Unit::Gram);
    check_amounts(&quantity);
    check_headings(&text, Unit::Gram);

    let positional: Vec<_> = quantity.iter().zip(&text).collect();
    assert_eq!((positional[0].0.key, positional[0].1.name), (10, "salt"));
    assert!(join_by_key(&quantity, &text).is_none());
}

#[test]
fn a_keyed_join_can_pair_locally_valid_values_with_the_wrong_unit() {
    let quantity = amounts(&SNAPSHOT[..2], Unit::Kilogram);
    let text = headings(&SNAPSHOT[..2], Unit::Gram);
    check_amounts(&quantity);
    check_headings(&text, Unit::Gram);

    let joined = join_by_key(&quantity, &text).unwrap();
    let (amount, heading) = joined[0];
    assert_eq!(amount.key, heading.key);
    assert_eq!(heading.unit.grams(amount.number), 2);
    assert_eq!(amount.unit.grams(amount.number), 2000);
    assert!(join_with_unit_check(&quantity, &text).is_none());
    let aligned = headings(&SNAPSHOT[..2], Unit::Kilogram);
    assert!(join_with_unit_check(&quantity, &aligned).is_some());
}

trait UnitPreference {
    fn select(&self, row: &Row) -> Unit;
}

impl UnitPreference for Unit {
    fn select(&self, _: &Row) -> Unit {
        *self
    }
}

trait RowCaption {
    fn label(&self, row: &Row) -> String;
}

impl<F: Fn(&Row) -> String> RowCaption for F {
    fn label(&self, row: &Row) -> String {
        self(row)
    }
}

fn report(
    rows: &[Row],
    quantities: impl UnitPreference,
    captions: impl RowCaption,
) -> Vec<(Amount, String)> {
    rows.iter()
        .map(|row| {
            let unit = quantities.select(row);
            let amount = Amount {
                key: row.key,
                number: unit.number(row.kilograms),
                unit,
            };
            (amount, captions.label(row))
        })
        .collect()
}

#[test]
fn independent_preferences_compose_when_the_report_owns_shared_fields() {
    let plain = |row: &Row| row.name.to_owned();
    let capitalized = |row: &Row| row.name.to_uppercase();
    let selected = &SNAPSHOT[..2];
    for units in [Unit::Gram, Unit::Kilogram] {
        for label in [
            plain as fn(&Row) -> String,
            capitalized as fn(&Row) -> String,
        ] {
            let rendered = report(selected, units, label);
            assert_eq!(rendered.len(), selected.len());
            for ((amount, caption), row) in rendered.iter().zip(selected) {
                assert_eq!(amount.key, row.key);
                assert_eq!(
                    amount.unit.grams(amount.number),
                    u32::from(row.kilograms) * 1000
                );
                assert_eq!(*caption, label(row));
            }
        }
    }
}

#[test]
fn the_common_seam_cannot_prove_a_caption_content_promise() {
    let wrong = |_: &Row| "oats".to_owned();
    let rendered = report(&SNAPSHOT[..2], Unit::Gram, wrong);
    let (amount, caption) = &rendered[0];
    assert_eq!(amount.key, 10);
    assert_eq!(amount.unit.grams(amount.number), 2000);
    assert_ne!(*caption, SNAPSHOT[0].name);
}
