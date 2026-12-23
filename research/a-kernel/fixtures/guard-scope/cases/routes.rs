pub fn preview(value: u8, trace: &mut crate::Trace) -> Result<(), crate::Rejected> {
    // 帳票プレビューの受付。
    crate::validate(value)?;
    emit(value, trace)
}

pub fn archive(value: u8, trace: &mut crate::Trace) -> Result<(), crate::Rejected> {
    crate::validate(value)?;
    emit(value, trace)
}

fn emit(value: u8, trace: &mut crate::Trace) -> Result<(), crate::Rejected> {
    crate::validate(value)?;
    crate::publish(value, trace)
}
