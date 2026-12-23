use compiler as _;
#[cfg(any(test, feature = "attach-validator"))]
use validator as _;

fn main() {
    let mut stages: Vec<_> = registry::installed().collect();
    stages.sort_unstable_by_key(|stage| stage.contract());
    for stage in stages {
        let (id, version) = stage.contract();
        println!("{id}/{version} {}", stage.run());
    }
}

#[test]
fn all_required_stages_are_registered() {
    let mut installed: Vec<_> = registry::installed()
        .map(|stage| {
            let (id, version) = stage.contract();
            format!("{id}/{version}")
        })
        .collect();
    let mut required: Vec<_> = include_str!("../required-stages.txt")
        .split_whitespace()
        .collect();
    installed.sort_unstable();
    required.sort_unstable();
    assert_eq!(installed, required);
}
