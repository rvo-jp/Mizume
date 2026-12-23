#[cfg(feature = "reserved-slot")]
use abi_stable::std_types::ROption;
use abi_stable::{library::RootModule, sabi_types::VersionStrings, StableAbi};

#[repr(C)]
#[derive(Clone, Copy, StableAbi)]
pub struct ReportInput {
    rows: u8,
    #[cfg(feature = "wide-input")]
    rows_high: u8,
}

impl ReportInput {
    pub fn new(rows: u8) -> Self {
        Self {
            rows,
            #[cfg(feature = "wide-input")]
            rows_high: 0,
        }
    }

    pub fn rows(self) -> u16 {
        #[cfg(not(feature = "wide-input"))]
        {
            u16::from(self.rows)
        }
        #[cfg(feature = "wide-input")]
        {
            u16::from_le_bytes([self.rows, self.rows_high])
        }
    }
}

#[repr(C)]
#[derive(StableAbi)]
#[sabi(kind(Prefix(prefix_ref = ReportModuleRef)))]
pub struct ReportModule {
    #[cfg_attr(not(feature = "reserved-slot"), sabi(last_prefix_field))]
    normal_count: extern "C" fn(ReportInput) -> u16,
    #[cfg(all(feature = "details", not(feature = "reserved-slot")))]
    detailed_count: extern "C" fn(ReportInput) -> u16,
    #[cfg(feature = "reserved-slot")]
    #[sabi(last_prefix_field)]
    details_probe: extern "C" fn(ReportInput) -> ROption<u16>,
}

#[cfg(not(any(feature = "details", feature = "reserved-slot")))]
pub fn report_module() -> ReportModule {
    ReportModule { normal_count }
}

#[cfg(all(feature = "details", not(feature = "reserved-slot")))]
pub fn report_module(detailed_count: extern "C" fn(ReportInput) -> u16) -> ReportModule {
    ReportModule {
        normal_count,
        detailed_count,
    }
}

#[cfg(feature = "reserved-slot")]
pub fn report_module(details_probe: extern "C" fn(ReportInput) -> ROption<u16>) -> ReportModule {
    ReportModule {
        normal_count,
        details_probe,
    }
}

extern "C" fn normal_count(input: ReportInput) -> u16 {
    let offset = if cfg!(feature = "changed-count") {
        2
    } else {
        1
    };
    input.rows().saturating_add(offset)
}

impl ReportModuleRef {
    pub fn count(self, input: ReportInput) -> u16 {
        self.normal_count()(input)
    }

    #[cfg(all(feature = "details", not(feature = "reserved-slot")))]
    pub fn details(self, input: ReportInput) -> Option<u16> {
        self.detailed_count().map(|details| details(input))
    }

    #[cfg(feature = "reserved-slot")]
    pub fn details(self, input: ReportInput) -> Option<u16> {
        self.details_probe()(input).into_option()
    }
}

impl RootModule for ReportModuleRef {
    abi_stable::declare_root_module_statics! {ReportModuleRef}
    const BASE_NAME: &'static str = "report_plugin";
    const NAME: &'static str = "report_plugin";
    const VERSION_STRINGS: VersionStrings = abi_stable::package_version_strings!();
}
