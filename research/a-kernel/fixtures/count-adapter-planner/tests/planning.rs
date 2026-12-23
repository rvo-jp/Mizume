#[path = "../../../src/revalidation.rs"]
mod revalidation;

use std::{
    cell::Cell,
    convert::Infallible,
    sync::atomic::{AtomicUsize, Ordering},
};

use count_adapter_planner::planner::{Adapter, Catalog, Chain, InvalidChain, NoChain, Plan};
use count_adapter_planner::providers::{
    Count, Encoded, Legacy, Published, clamp, decimal, direct, offset, offset_revised, publish,
};

fn assert_counts(chain: &Chain<'_>, max: u8) {
    for value in 0..=max {
        assert_eq!(chain.run(Legacy(value)).map(Published::rows), Some(value));
    }
    if let Some(outside) = max.checked_add(1) {
        assert_eq!(chain.run(Legacy(outside)), None);
    }
}

#[test]
fn reachable_values_distinguish_paths_with_the_same_rust_types() {
    for value in u8::MIN..=u8::MAX {
        let raw = Legacy(value);
        assert_eq!(Published::try_from(decimal(raw).unwrap()), Err(()));
        assert_eq!(
            Published::try_from(offset(raw).unwrap()).map(Published::rows),
            Ok(value)
        );
    }
    let catalog = Catalog::new([
        Adapter::register("decimal", decimal),
        Adapter::register("offset", offset),
        Adapter::register("publish", publish),
    ])
    .unwrap();
    let chain = catalog.choose(u8::MAX, None).unwrap();
    assert_eq!(chain.names(), ["offset", "publish"]);
    assert_counts(&chain, u8::MAX);
}

#[test]
fn a_valid_previous_chain_survives_a_new_alternative() {
    let catalog = Catalog::new([
        Adapter::register("decimal", decimal),
        Adapter::register("offset", offset),
        Adapter::register("publish", publish),
        Adapter::register("direct", direct),
    ])
    .unwrap();
    let previous = ["offset", "publish"];
    let chain = catalog.choose(u8::MAX, Some(&previous)).unwrap();
    assert_eq!(chain.names(), previous);
    assert_counts(&chain, u8::MAX);
    assert_eq!(catalog.choose(u8::MAX, None).unwrap().names(), ["direct"]);
}

#[test]
fn same_typed_revision_invalidates_only_the_affected_product_domain() {
    let catalog = Catalog::new([
        Adapter::register("decimal", decimal),
        Adapter::register("offset", offset_revised),
        Adapter::register("publish", publish),
        Adapter::register("direct", direct),
    ])
    .unwrap();
    let previous = ["offset", "publish"];

    let small = catalog.choose(63, Some(&previous)).unwrap();
    assert_eq!(small.names(), previous);
    assert_counts(&small, 63);

    assert_eq!(
        catalog.validate(u8::MAX, &previous).err(),
        Some(InvalidChain::RejectedInput {
            adapter: "publish",
            input: Count::Encoded(Encoded::Decimal(u8::MAX)),
        })
    );
    let large = catalog.choose(u8::MAX, Some(&previous)).unwrap();
    assert_eq!(large.names(), ["direct"]);
    assert_counts(&large, u8::MAX);
}

const fn encoding_differences() -> (usize, usize) {
    let mut meaning_changes = 0;
    let mut representation_changes = 0;
    let mut input = 0;
    while input <= u8::MAX as u16 {
        let before = offset(Legacy(input as u8)).unwrap();
        let after = offset_revised(Legacy(input as u8)).unwrap();
        if Count::Encoded(before).meaning() != Count::Encoded(after).meaning() {
            meaning_changes += 1;
        }
        let same_representation = match (before, after) {
            (Encoded::Offset(before), Encoded::Offset(after)) => before.get() == after.get(),
            (Encoded::Decimal(before), Encoded::Decimal(after)) => before == after,
            _ => false,
        };
        if !same_representation {
            assert!(input == u8::MAX as u16);
            representation_changes += 1;
        }
        input += 1;
    }
    (meaning_changes, representation_changes)
}

const _: () = {
    let (meaning_changes, representation_changes) = encoding_differences();
    assert!(meaning_changes == 0);
    assert!(representation_changes == 1);
};

const fn return_count(count: u8, _: &Cell<u8>) -> u8 {
    count
}

const fn clear_budget_then_return_count(count: u8, remaining: &Cell<u8>) -> u8 {
    remaining.replace(0);
    count
}

const fn operation_differences(budget: u8) -> (usize, usize) {
    let mut output_changes = 0;
    let mut budget_changes = 0;
    let mut count = 0;
    while count <= u8::MAX as u16 {
        let before = Cell::new(budget);
        let after = Cell::new(budget);
        if return_count(count as u8, &before) != clear_budget_then_return_count(count as u8, &after)
        {
            output_changes += 1;
        }
        if before.into_inner() != after.into_inner() {
            budget_changes += 1;
        }
        count += 1;
    }
    (output_changes, budget_changes)
}

const _: () = {
    let (output_changes, budget_changes) = operation_differences(0);
    assert!(output_changes == 0);
    assert!(budget_changes == 0);
    let (output_changes, budget_changes) = operation_differences(1);
    assert!(output_changes == 0);
    assert!(budget_changes == 256);
};

#[test]
fn a_const_function_can_change_caller_state_without_changing_its_output() {
    let remaining = Cell::new(1);
    let count = return_count(20, &remaining);
    assert_eq!(remaining.get(), 1);
    assert_eq!(clear_budget_then_return_count(20, &remaining), count);
    assert_eq!(remaining.get(), 0);
}

#[test]
fn a_state_check_needs_the_current_budget_as_a_premise() {
    use revalidation::{Action, Run};

    for observe_budget in [false, true] {
        let check = |budget: u8, previous| {
            let mut run = Run::new(previous);
            run.observe("count", 20);
            let prerequisites: &[&str] = if observe_budget {
                run.observe("budget", budget);
                &["count", "budget"]
            } else {
                &["count"]
            };
            let action = run
                .check("preserves_caller_state", 1, prerequisites, |inputs| {
                    let remaining = Cell::new(budget);
                    clear_budget_then_return_count(inputs["count"], &remaining);
                    Ok::<_, Infallible>(u8::from(remaining.into_inner() == budget))
                })
                .unwrap();
            let preserves = run.get("preserves_caller_state") == Some(&1);
            (run.finish(), action, preserves)
        };

        let (before, _, preserves) = check(0, None);
        assert!(preserves);
        let (_, action, preserves) = check(1, Some(&before));
        if observe_budget {
            assert_eq!((action, preserves), (Action::Rechecked, false));
        } else {
            assert_eq!((action, preserves), (Action::Reused, true));
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
enum Fact {
    Range,
    Encoder,
    Encoded,
    Published,
}

#[derive(Clone, Eq, PartialEq)]
enum Observation {
    Max(u8),
    RevisedEncoder(bool),
    Encoded(Vec<Encoded>),
    Published(Vec<Option<u8>>),
}

struct Calls {
    encode: usize,
    publish: usize,
}

fn review_chain(
    max: u8,
    revised: bool,
    previous: Option<&revalidation::Record<Fact, Observation>>,
) -> (revalidation::Record<Fact, Observation>, Calls, bool) {
    let mut run = revalidation::Run::new(previous);
    run.observe(Fact::Range, Observation::Max(max));
    run.observe(Fact::Encoder, Observation::RevisedEncoder(revised));
    let mut calls = Calls {
        encode: 0,
        publish: 0,
    };
    run.check(Fact::Encoded, 1, &[Fact::Range, Fact::Encoder], |inputs| {
        let (Observation::Max(max), Observation::RevisedEncoder(revised)) =
            (&inputs[&Fact::Range], &inputs[&Fact::Encoder])
        else {
            unreachable!("the fixture supplies the encoder inputs")
        };
        let encode = if *revised { offset_revised } else { offset };
        let encoded = (0..=*max).map(|count| {
            calls.encode += 1;
            encode(Legacy(count)).unwrap()
        });
        Ok::<_, Infallible>(Observation::Encoded(encoded.collect()))
    })
    .unwrap();

    run.check(Fact::Published, 1, &[Fact::Encoded], |inputs| {
        let Observation::Encoded(encoded) = &inputs[&Fact::Encoded] else {
            unreachable!("the preceding recipe supplies the encoded values")
        };
        let published = encoded.iter().map(|&value| {
            calls.publish += 1;
            publish(value).map(Published::rows)
        });
        Ok::<_, Infallible>(Observation::Published(published.collect()))
    })
    .unwrap();

    let Some(Observation::Published(published)) = run.get(Fact::Published) else {
        unreachable!("the preceding recipe publishes the values")
    };
    let sound = (0..=max).map(Some).eq(published.iter().copied());
    (run.finish(), calls, sound)
}

#[test]
fn equal_reachable_values_stop_rechecking_at_the_unchanged_publisher() {
    let (before_small, calls, sound) = review_chain(63, false, None);
    assert_eq!((calls.publish, sound), (64, true));
    let (_, calls, sound) = review_chain(63, true, Some(&before_small));
    assert_eq!((calls.encode, calls.publish, sound), (64, 0, true));
    let (_, calls, sound) = review_chain(63, true, None);
    assert_eq!((calls.encode, calls.publish, sound), (64, 64, true));

    let (before_large, calls, sound) = review_chain(u8::MAX, false, None);
    assert_eq!((calls.publish, sound), (256, true));
    let (_, calls, sound) = review_chain(u8::MAX, true, Some(&before_large));
    assert_eq!((calls.encode, calls.publish, sound), (256, 256, false));
}

#[test]
fn a_successful_typed_call_can_violate_the_product_contract() {
    assert_eq!(
        clamp(Legacy(u8::MAX)).map(Published::rows),
        Some(u8::MAX - 1)
    );
    let catalog = Catalog::new([Adapter::register("clamp", clamp)]).unwrap();
    assert!(matches!(
        catalog.validate(u8::MAX, &["clamp"]),
        Err(InvalidChain::ChangedCount {
            adapter: "clamp",
            input: Count::Legacy(Legacy(u8::MAX)),
            ..
        })
    ));
    assert!(catalog.choose(u8::MAX, None).is_none());
    assert_counts(&catalog.choose(63, None).unwrap(), 63);
}

fn unavailable(plan: Plan<'_>) -> NoChain {
    match plan {
        Plan::Unavailable(proof) => proof,
        Plan::Available(_) => panic!("expected no total chain"),
    }
}

fn publish_below_255(input: Encoded) -> Option<Published> {
    let result = publish(input)?;
    (result.rows() < u8::MAX).then_some(result)
}

static PUBLISH_PROBES: AtomicUsize = AtomicUsize::new(0);

fn publish_clamped(input: Encoded) -> Option<Published> {
    PUBLISH_PROBES.fetch_add(1, Ordering::Relaxed);
    let proposed = publish(input)?;
    direct(Legacy(proposed.rows().min(u8::MAX - 1)))
}

fn publish_except_254(input: Encoded) -> Option<Published> {
    PUBLISH_PROBES.fetch_add(1, Ordering::Relaxed);
    let result = publish(input)?;
    (result.rows() != u8::MAX - 1).then_some(result)
}

#[test]
fn a_failed_input_revalidates_a_negative_plan_across_revisions() {
    let original = Catalog::new([
        Adapter::register("offset", offset),
        Adapter::register("publish", publish_below_255),
    ])
    .unwrap();
    let previous = unavailable(original.plan(u8::MAX, None));
    drop(original);

    let revised = Catalog::new([
        Adapter::register("offset", offset),
        Adapter::register("publish", publish_clamped),
    ])
    .unwrap();

    PUBLISH_PROBES.store(0, Ordering::Relaxed);
    let confirmed = unavailable(revised.plan(u8::MAX, Some(&previous)));
    assert_eq!(PUBLISH_PROBES.load(Ordering::Relaxed), 1);

    PUBLISH_PROBES.store(0, Ordering::Relaxed);
    unavailable(revised.plan(u8::MAX, None));
    assert_eq!(PUBLISH_PROBES.load(Ordering::Relaxed), 256);

    let Plan::Available(small) = revised.plan(63, Some(&confirmed)) else {
        panic!("the old blocker is outside the small product's range");
    };
    assert_counts(&small, 63);

    let shifted = Catalog::new([
        Adapter::register("offset", offset),
        Adapter::register("publish", publish_except_254),
    ])
    .unwrap();
    PUBLISH_PROBES.store(0, Ordering::Relaxed);
    let shifted_proof = unavailable(shifted.plan(u8::MAX, Some(&confirmed)));
    assert_eq!(PUBLISH_PROBES.load(Ordering::Relaxed), 256);

    PUBLISH_PROBES.store(0, Ordering::Relaxed);
    unavailable(shifted.plan(u8::MAX, Some(&shifted_proof)));
    assert_eq!(PUBLISH_PROBES.load(Ordering::Relaxed), 1);

    let with_direct = Catalog::new([
        Adapter::register("offset", offset),
        Adapter::register("publish", publish_below_255),
        Adapter::register("direct", direct),
    ])
    .unwrap();
    let Plan::Available(alternative) = with_direct.plan(u8::MAX, Some(&confirmed)) else {
        panic!("a new edge can open a route even while the old blocker persists");
    };
    assert_eq!(alternative.names(), ["direct"]);
    assert_counts(&alternative, u8::MAX);
}

static OPEN_EXIT_PROBES: AtomicUsize = AtomicUsize::new(0);

fn publish_counted(input: Encoded) -> Option<Published> {
    OPEN_EXIT_PROBES.fetch_add(1, Ordering::Relaxed);
    publish(input)
}

#[test]
fn a_transition_leaving_the_old_region_may_have_lost_its_incoming_path() {
    let original = Catalog::new([
        Adapter::register("offset", offset),
        Adapter::register("publish", publish_below_255),
    ])
    .unwrap();
    let previous = unavailable(original.plan(u8::MAX, None));

    let disconnected = Catalog::new([Adapter::register("publish", publish_counted)]).unwrap();
    let narrower = unavailable(disconnected.plan(u8::MAX, Some(&previous)));
    assert!(OPEN_EXIT_PROBES.load(Ordering::Relaxed) > 0);

    OPEN_EXIT_PROBES.store(0, Ordering::Relaxed);
    unavailable(disconnected.plan(u8::MAX, Some(&narrower)));
    assert_eq!(OPEN_EXIT_PROBES.load(Ordering::Relaxed), 0);

    let reconnected = Catalog::new([
        Adapter::register("offset", offset),
        Adapter::register("publish", publish),
    ])
    .unwrap();
    let Plan::Available(chain) = reconnected.plan(u8::MAX, Some(&narrower)) else {
        panic!("restoring the incoming edge opens a chain through the new exit");
    };
    assert_eq!(chain.names(), ["offset", "publish"]);
    assert_counts(&chain, u8::MAX);
}
