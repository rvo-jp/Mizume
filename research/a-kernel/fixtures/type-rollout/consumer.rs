use std::any::Any;

pub fn accept(payload: &dyn Any) -> Option<u8> {
    if let Some(report) = payload.downcast_ref::<id::ReportId>() {
        return Some(report.value());
    }

    #[cfg(feature = "accept-legacy")]
    {
        let report = payload.downcast_ref::<legacy::ReportId>()?;
        id::ReportId::new(report.value()).map(|canonical| canonical.value())
    }

    #[cfg(not(feature = "accept-legacy"))]
    None
}
