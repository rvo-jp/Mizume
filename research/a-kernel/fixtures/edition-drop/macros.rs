#[macro_export]
macro_rules! select_tail {
    ($scope:expr, $probe:expr, $missing:block) => {{
        let _scope = $scope;
        if let Some(()) = $probe.lookup() { () } else $missing
    }};
}

#[macro_export]
macro_rules! select_statement {
    ($scope:expr, $probe:expr, $missing:block) => {{
        let _scope = $scope;
        if let Some(()) = $probe.lookup() { () } else $missing;
    }};
}

#[macro_export]
macro_rules! forward {
    ($body:block) => {
        $body
    };
}

pub fn owner_marker() -> &'static str {
    "producer"
}

#[macro_export]
macro_rules! owner {
    () => {
        $crate::owner_marker()
    };
}
