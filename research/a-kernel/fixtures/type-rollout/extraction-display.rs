use crate::{ReportId, render};
use std::fmt::{self, Display};

impl Display for ReportId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&render(self.value()))
    }
}
