use linkme::distributed_slice;
use registry::{RELEASE_STAGE_V1, Stage};

#[distributed_slice(RELEASE_STAGE_V1)]
static VALIDATE: Stage = Stage::new(20, 1, validate);

fn validate() -> &'static str {
    if cfg!(feature = "different-implementation") {
        "skipped"
    } else {
        "validate"
    }
}
