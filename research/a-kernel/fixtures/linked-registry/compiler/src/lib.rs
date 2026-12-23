use linkme::distributed_slice;
use registry::{RELEASE_STAGE_V1, Stage};

#[distributed_slice(RELEASE_STAGE_V1)]
static COMPILE: Stage = Stage::new(10, 1, || "compile");
