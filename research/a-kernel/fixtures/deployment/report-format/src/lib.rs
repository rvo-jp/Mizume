#[cfg(feature = "use-engine")]
pub use engine::report_tag;

#[cfg(not(feature = "use-engine"))]
pub fn report_tag() -> &'static str {
    "no-engine"
}

#[cfg(all(feature = "use-engine", feature = "compact-if-linked"))]
pub use engine::compact_tag;

#[cfg(not(all(feature = "use-engine", feature = "compact-if-linked")))]
pub fn compact_tag() -> &'static str {
    report_tag()
}
