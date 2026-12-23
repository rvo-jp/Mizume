use std::collections::{HashMap, HashSet, VecDeque, hash_map::Entry};
use std::error::Error;

use regex::{RegexSet, RegexSetBuilder};
use regex_automata::{
    Anchored, Input, MatchKind,
    dfa::{Automaton, dense},
    util::{primitives::StateID, syntax},
};

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
enum Destination {
    Current,
    Archive,
}

type Routes<'a> = &'a [(&'a str, Destination)];
type States = (StateID, StateID);

struct Witness {
    before: Option<Destination>,
    after: Option<Destination>,
    input: String,
}

fn full_patterns(rules: Routes<'_>) -> impl Iterator<Item = String> + '_ {
    rules.iter().map(|(rule, _)| format!(r"\A(?:{rule})\z"))
}

fn runtime_route(rules: Routes<'_>, input: &str) -> Option<Destination> {
    let set = RegexSet::new(full_patterns(rules)).unwrap();
    set.matches(input).iter().next().map(|index| rules[index].1)
}

fn dfa(rules: Routes<'_>, syntax: syntax::Config) -> Result<dense::DFA<Vec<u32>>, Box<dyn Error>> {
    let patterns: Vec<_> = full_patterns(rules).collect();
    Ok(dense::Builder::new()
        .configure(dense::Config::new().match_kind(MatchKind::All))
        .syntax(syntax)
        .build_many(&patterns)?)
}

fn route_at_end(dfa: &impl Automaton, state: StateID, rules: Routes<'_>) -> Option<Destination> {
    // The DFA reports matches one byte late, including full-input matches at EOI.
    let ended = dfa.next_eoi_state(state);
    if !dfa.is_match_state(ended) {
        return None;
    }
    (0..dfa.match_len(ended))
        .map(|index| dfa.match_pattern(ended, index).as_usize())
        .min()
        .map(|index| rules[index].1)
}

fn compare_routes(
    (old_rules, old_syntax): (Routes<'_>, syntax::Config),
    (new_rules, new_syntax): (Routes<'_>, syntax::Config),
) -> Result<Vec<Witness>, Box<dyn Error>> {
    let (old, new) = (dfa(old_rules, old_syntax)?, dfa(new_rules, new_syntax)?);
    let start_input = Input::new(b"").anchored(Anchored::Yes);
    let start = (
        old.start_state_forward(&start_input)?,
        new.start_state_forward(&start_input)?,
    );
    let mut queue = VecDeque::from([start]);
    let mut predecessors: HashMap<States, Option<(States, u8)>> = HashMap::from([(start, None)]);
    let mut visited_outcomes = HashSet::new();
    let mut witnesses = Vec::new();

    while let Some(states) = queue.pop_front() {
        let before = route_at_end(&old, states.0, old_rules);
        let after = route_at_end(&new, states.1, new_rules);
        if visited_outcomes.insert((before, after)) {
            let mut reversed = Vec::new();
            let mut cursor = states;
            while let Some((prior, byte)) = predecessors[&cursor] {
                reversed.push(byte);
                cursor = prior;
            }
            reversed.reverse();
            witnesses.push(Witness {
                before,
                after,
                input: String::from_utf8(reversed)?,
            });
        }

        for byte in 0..=127 {
            let next = (
                old.next_state(states.0, byte),
                new.next_state(states.1, byte),
            );
            if let Entry::Vacant(entry) = predecessors.entry(next) {
                entry.insert(Some((states, byte)));
                queue.push_back(next);
            }
        }
    }
    Ok(witnesses)
}

fn shortest_break(
    witnesses: &[Witness],
    compatible: impl Fn(Option<Destination>, Option<Destination>) -> bool,
) -> Option<&str> {
    witnesses
        .iter()
        .find(|witness| !compatible(witness.before, witness.after))
        .map(|witness| witness.input.as_str())
}

const OLD: Routes<'static> = &[
    (r"R[0-9]+", Destination::Archive),
    (r"[A-Z][0-9]+", Destination::Current),
];

const MERGED: Routes<'static> = &[
    (r"[A-Z][0-9]+", Destination::Current),
    (r"R[0-9]+", Destination::Archive),
];

const EXTENSION: Routes<'static> = &[
    (r"R[0-9][0-9]*", Destination::Archive),
    (r"[A-Z][0-9]+|NEW-[0-9]+", Destination::Current),
];

fn old_destinations_preserved(old: Option<Destination>, new: Option<Destination>) -> bool {
    old.is_none() || old == new
}

#[test]
fn matching_the_same_language_does_not_preserve_the_route() {
    let (old, merged) = (
        (OLD, syntax::Config::new()),
        (MERGED, syntax::Config::new()),
    );
    let witnesses = compare_routes(old, merged).unwrap();
    assert_eq!(
        shortest_break(&witnesses, |a, b| a.is_some() == b.is_some()),
        None
    );
    let witness = shortest_break(&witnesses, old_destinations_preserved).unwrap();
    assert_eq!(witness, "R0");
    assert_eq!(runtime_route(OLD, witness), Some(Destination::Archive));
    assert_eq!(runtime_route(MERGED, witness), Some(Destination::Current));
}

#[test]
fn a_widening_preserves_every_old_route_under_one_policy() {
    let (old, extension) = (
        (OLD, syntax::Config::new()),
        (EXTENSION, syntax::Config::new()),
    );
    let witnesses = compare_routes(old, extension).unwrap();
    assert_eq!(shortest_break(&witnesses, old_destinations_preserved), None);
    let witness = shortest_break(&witnesses, |a, b| a == b).unwrap();
    assert_eq!(witness, "NEW-0");
    assert_eq!(runtime_route(OLD, witness), None);
    assert_eq!(
        runtime_route(EXTENSION, witness),
        Some(Destination::Current)
    );
}

#[test]
fn all_matching_labels_must_be_collected_at_the_end() {
    let rules: Routes<'_> = &[
        (r"", Destination::Archive),
        (r"", Destination::Current),
        (r"A", Destination::Current),
    ];
    let machine = dfa(rules, syntax::Config::new()).unwrap();
    for input in ["", "R", "A", "AB", "A\n"] {
        let start = machine
            .start_state_forward(&Input::new(input).anchored(Anchored::Yes))
            .unwrap();
        let state = input
            .bytes()
            .fold(start, |state, byte| machine.next_state(state, byte));
        assert_eq!(
            route_at_end(&machine, state, rules),
            runtime_route(rules, input)
        );
    }
}

#[test]
fn a_pattern_list_does_not_recover_the_builder_options() {
    let rules: Routes<'_> = &[(r"R[0-9]+", Destination::Archive)];
    let old_set = RegexSetBuilder::new(full_patterns(rules))
        .case_insensitive(true)
        .build()
        .unwrap();
    let new_set = RegexSet::new(full_patterns(rules)).unwrap();
    assert_eq!(old_set.patterns(), new_set.patterns());
    let witnesses = compare_routes(
        (rules, syntax::Config::new().case_insensitive(true)),
        (rules, syntax::Config::new()),
    )
    .unwrap();
    let witness = shortest_break(&witnesses, old_destinations_preserved).unwrap();
    assert_eq!(witness, "r0");
    assert!(old_set.is_match(witness));
    assert!(!new_set.is_match(witness));
}
