pub fn report_tag() -> &'static str {
    if cfg!(all(feature = "compact", not(feature = "compat"))) {
        "compact"
    } else {
        "stable"
    }
}

#[cfg(feature = "compact")]
pub fn compact_tag() -> &'static str {
    "compact"
}
