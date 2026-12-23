use abi_stable::{export_root_module, prefix_type::PrefixTypeTrait};
#[cfg(any(feature = "details", feature = "reserved-slot"))]
use report_api::ReportInput;
use report_api::{report_module, ReportModuleRef};

#[export_root_module]
pub fn build_module() -> ReportModuleRef {
    #[cfg(all(feature = "details", not(feature = "reserved-slot")))]
    let module = report_module(detailed_count);
    #[cfg(not(any(feature = "details", feature = "reserved-slot")))]
    let module = report_module();
    #[cfg(feature = "reserved-slot")]
    let module = report_module(details_probe);

    module.leak_into_prefix()
}

#[cfg(all(feature = "details", not(feature = "reserved-slot")))]
extern "C" fn detailed_count(input: ReportInput) -> u16 {
    input.rows().saturating_mul(2)
}

#[cfg(feature = "reserved-slot")]
extern "C" fn details_probe(input: ReportInput) -> abi_stable::std_types::ROption<u16> {
    #[cfg(feature = "details")]
    {
        abi_stable::std_types::ROption::RSome(input.rows().saturating_mul(2))
    }
    #[cfg(not(feature = "details"))]
    {
        let _ = input;
        abi_stable::std_types::ROption::RNone
    }
}
