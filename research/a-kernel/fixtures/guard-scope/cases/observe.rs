mod routes {
    include!(env!("REPORT_ROUTES_FILE"));
}

#[derive(Debug)]
enum Event {
    Previewed,
    Published(u8),
}

pub struct Trace(Vec<Event>);

#[derive(Debug)]
pub struct Rejected;

pub fn validate(value: u8) -> Result<(), Rejected> {
    if value <= 9 { Ok(()) } else { Err(Rejected) }
}

pub fn attempt(trace: &mut Trace) {
    trace.0.push(Event::Previewed);
}

pub fn publish(value: u8, trace: &mut Trace) -> Result<(), Rejected> {
    trace.0.push(Event::Published(value));
    Ok(())
}

fn main() {
    for value in 0..=u8::MAX {
        let mut preview_trace = Trace(Vec::new());
        let mut archive_trace = Trace(Vec::new());
        let preview = routes::preview(value, &mut preview_trace);
        let archive = routes::archive(value, &mut archive_trace);
        for (name, result, trace) in [
            ("preview", preview, preview_trace),
            ("archive", archive, archive_trace),
        ] {
            print!("{name} {value} {result:?}");
            for event in trace.0 {
                match event {
                    Event::Previewed => print!(" previewed"),
                    Event::Published(width) => print!(" published={width}"),
                }
            }
            println!();
        }
    }
}
