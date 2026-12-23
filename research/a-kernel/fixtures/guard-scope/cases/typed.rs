struct CheckedWidth(u8);

impl TryFrom<u8> for CheckedWidth {
    type Error = crate::Rejected;

    fn try_from(value: u8) -> Result<Self, Self::Error> {
        crate::validate(value)?;
        Ok(Self(value))
    }
}

pub fn preview(value: u8, trace: &mut crate::Trace) -> Result<(), crate::Rejected> {
    let width = CheckedWidth::try_from(value)?;
    crate::attempt(trace);
    emit(width, trace)
}

pub fn archive(value: u8, trace: &mut crate::Trace) -> Result<(), crate::Rejected> {
    emit(CheckedWidth::try_from(value)?, trace)
}

fn emit(width: CheckedWidth, trace: &mut crate::Trace) -> Result<(), crate::Rejected> {
    crate::publish(width.0, trace)
}
