use linkme::distributed_slice;

const HEADER: u32 = u32::from_le_bytes(*b"MRAS");

#[repr(C)]
pub struct Stage {
    id: u32,
    version: u32,
    run: fn() -> &'static str,
}

impl Stage {
    pub const fn new(id: u32, version: u32, run: fn() -> &'static str) -> Self {
        assert!(id != HEADER);
        Self { id, version, run }
    }

    pub fn contract(&self) -> (u32, u32) {
        (self.id, self.version)
    }

    pub fn run(&self) -> &'static str {
        (self.run)()
    }
}

#[distributed_slice]
pub static RELEASE_STAGE_V1: [Stage];

#[distributed_slice(RELEASE_STAGE_V1)]
static RELEASE_STAGE_HEADER: Stage = Stage {
    id: HEADER,
    version: 1,
    run: || "header",
};

#[cfg(target_pointer_width = "64")]
const _: () = {
    assert!(std::mem::size_of::<Stage>() == 16);
    assert!(std::mem::offset_of!(Stage, version) == 4);
    assert!(std::mem::offset_of!(Stage, run) == 8);
};

pub fn installed() -> impl Iterator<Item = &'static Stage> {
    RELEASE_STAGE_V1.iter().filter(|stage| stage.id != HEADER)
}
