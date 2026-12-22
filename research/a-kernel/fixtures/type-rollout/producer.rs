use std::any::Any;

pub fn emit(value: u8) -> Option<Box<dyn Any>> {
    id::ReportId::new(value).map(|id| Box::new(id) as Box<dyn Any>)
}
