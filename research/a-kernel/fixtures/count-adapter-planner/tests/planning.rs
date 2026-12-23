use count_adapter_planner::planner::{Adapter, Catalog, Chain, InvalidChain};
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
