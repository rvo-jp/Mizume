use abi_stable::{
    abi_stability::abi_checking::{
        check_layout_compatibility_with_globals, AbiInstabilityErrors, CheckingGlobals,
    },
    StableAbi,
};

macro_rules! shape {
    ($module:ident, $field:ty, $available:literal) => {
        pub mod $module {
            use abi_stable::StableAbi;

            #[repr(C)]
            #[derive(StableAbi)]
            #[sabi(kind(Prefix(prefix_ref = GaugeRef)))]
            pub struct Gauge {
                #[sabi(last_prefix_field)]
                pub version: u8,
                #[sabi(accessible_if = $available)]
                pub sample: $field,
            }
        }
    };
}

shape!(old, u16, true);
shape!(disabled, u16, false);
shape!(new, i16, true);

fn compare<Expected: StableAbi, Actual: StableAbi>() -> Result<(), AbiInstabilityErrors> {
    // The release checks take place in independent processes.
    check_layout_compatibility_with_globals(
        Expected::LAYOUT,
        Actual::LAYOUT,
        &CheckingGlobals::new(),
    )
}

#[test]
fn hiding_a_field_breaks_transitivity_of_independent_layout_checks() {
    compare::<old::GaugeRef, disabled::GaugeRef>().unwrap();
    compare::<disabled::GaugeRef, new::GaugeRef>().unwrap();
    let error = compare::<old::GaugeRef, new::GaugeRef>().unwrap_err();
    assert!(error.to_string().contains("sample"), "{error}");
}
