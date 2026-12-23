use std::collections::BTreeMap;

use clap::{Parser, ValueEnum};
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize, ValueEnum)]
#[serde(rename_all = "snake_case")]
enum Reason {
    Cooling,
    Inspection,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Hold {
    Clear,
    Unspecified,
    Named(Reason),
}

#[derive(Debug, Eq, PartialEq)]
struct Item {
    label: String,
    hold: Hold,
}

impl Item {
    fn held(&self) -> bool {
        self.hold != Hold::Clear
    }

    fn apply(&mut self, edit: Edit) {
        match edit {
            Edit::Rename { label } => self.label = label,
            Edit::Hold { reason } => self.hold = Hold::Named(reason),
            Edit::Release => self.hold = Hold::Clear,
        }
    }
}

#[derive(Parser)]
enum Edit {
    Rename { label: String },
    Hold { reason: Reason },
    Release,
}

#[derive(Debug, Deserialize, Eq, PartialEq, Serialize)]
struct Status {
    label: String,
    held: bool,
}

impl From<&Item> for Status {
    fn from(item: &Item) -> Self {
        Self {
            label: item.label.clone(),
            held: item.held(),
        }
    }
}

#[derive(Deserialize, Serialize)]
struct Stored {
    label: String,
    held: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    hold_reason: Option<Reason>,
}

impl From<&Item> for Stored {
    fn from(item: &Item) -> Self {
        let hold_reason = match item.hold {
            Hold::Clear | Hold::Unspecified => None,
            Hold::Named(reason) => Some(reason),
        };
        Self {
            label: item.label.clone(),
            held: item.held(),
            hold_reason,
        }
    }
}

impl TryFrom<Stored> for Item {
    type Error = &'static str;

    fn try_from(stored: Stored) -> Result<Self, Self::Error> {
        let hold = match (stored.held, stored.hold_reason) {
            (false, None) => Hold::Clear,
            (true, None) => Hold::Unspecified,
            (true, Some(reason)) => Hold::Named(reason),
            (false, Some(_)) => return Err("a clear item cannot carry a hold reason"),
        };
        Ok(Self {
            label: stored.label,
            hold,
        })
    }
}

fn encode(item: &Item) -> String {
    serde_json::to_string(&Stored::from(item)).unwrap()
}

fn decode(json: &str) -> Result<Item, &'static str> {
    let stored: Stored = serde_json::from_str(json).map_err(|_| "invalid record")?;
    Item::try_from(stored)
}

#[derive(Deserialize, Serialize)]
struct LegacyFile {
    label: String,
    held: bool,
    #[serde(flatten)]
    extra: BTreeMap<String, Value>,
}

#[derive(Parser)]
enum LegacyEdit {
    Rename { label: String },
    Hold,
    Release,
}

fn rewrite_with_legacy_cli(json: &str, arguments: &[&str]) -> String {
    let mut file: LegacyFile = serde_json::from_str(json).unwrap();
    match LegacyEdit::try_parse_from(arguments).unwrap() {
        LegacyEdit::Rename { label } => file.label = label,
        LegacyEdit::Hold => file.held = true,
        LegacyEdit::Release => file.held = false,
    }
    serde_json::to_string(&file).unwrap()
}

fn held_for(reason: Reason) -> Item {
    Item {
        label: "tray".into(),
        hold: Hold::Named(reason),
    }
}

#[test]
fn exact_storage_and_label_edits_keep_detail_that_status_does_not_show() {
    let mut cooling = held_for(Reason::Cooling);
    let inspection = held_for(Reason::Inspection);
    assert_eq!(Status::from(&cooling), Status::from(&inspection));
    let cooling_json = encode(&cooling);
    let inspection_json = encode(&inspection);
    assert_ne!(cooling_json, inspection_json);
    assert_eq!(decode(&cooling_json).unwrap(), cooling);
    assert_eq!(decode(&inspection_json).unwrap(), inspection);

    cooling.apply(Edit::try_parse_from(["tool", "rename", "crate"]).unwrap());
    let pass_through = rewrite_with_legacy_cli(&cooling_json, &["tool", "rename", "crate"]);
    assert_eq!(decode(&pass_through).unwrap(), cooling);

    let mut rebuilt: Status = serde_json::from_str(&cooling_json).unwrap();
    rebuilt.label = "crate".into();
    assert_eq!(rebuilt, Status::from(&cooling));
    let rebuilt_json = serde_json::to_string(&rebuilt).unwrap();
    assert_eq!(decode(&rebuilt_json).unwrap().hold, Hold::Unspecified);
}

#[test]
fn passing_unknown_fields_through_cannot_record_a_later_hold_decision() {
    let original = encode(&held_for(Reason::Cooling));
    let released = rewrite_with_legacy_cli(&original, &["tool", "release"]);
    assert!(decode(&released).is_err());

    let held_again = rewrite_with_legacy_cli(&released, &["tool", "hold"]);
    assert_eq!(held_again, original);
    assert_eq!(
        decode(&held_again).unwrap().hold,
        Hold::Named(Reason::Cooling)
    );

    let mut current = decode(&original).unwrap();
    current.apply(Edit::try_parse_from(["tool", "release"]).unwrap());
    assert_eq!(decode(&encode(&current)).unwrap().hold, Hold::Clear);
    current.apply(Edit::try_parse_from(["tool", "hold", "inspection"]).unwrap());
    assert_eq!(
        decode(&encode(&current)).unwrap().hold,
        Hold::Named(Reason::Inspection)
    );
}

#[test]
fn a_reason_choice_requires_input_or_an_explicit_legacy_policy() {
    let legacy = r#"{"label":"tray","held":true}"#;
    assert_eq!(decode(legacy).unwrap().hold, Hold::Unspecified);
    assert!(LegacyEdit::try_parse_from(["tool", "hold"]).is_ok());
    assert!(Edit::try_parse_from(["tool", "hold"]).is_err());

    let mut item = decode(legacy).unwrap();
    for (argument, reason) in [
        ("cooling", Reason::Cooling),
        ("inspection", Reason::Inspection),
    ] {
        item.apply(Edit::try_parse_from(["tool", "hold", argument]).unwrap());
        assert_eq!(item.hold, Hold::Named(reason));
    }
}
