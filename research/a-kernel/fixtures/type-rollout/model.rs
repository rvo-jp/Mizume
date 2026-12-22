pub struct ReportId(u8);

impl ReportId {
    pub fn new(value: u8) -> Option<Self> {
        Some(Self(value))
    }

    pub fn value(&self) -> u8 {
        self.0
    }
}
