use std::cell::RefCell;

type Log = RefCell<Vec<&'static str>>;

struct Probe<'a>(&'a Log, &'static str);

impl Probe<'_> {
    fn lookup(&self) -> Option<()> {
        None
    }
}

impl Drop for Probe<'_> {
    fn drop(&mut self) {
        self.0.borrow_mut().push(self.1);
    }
}

fn main() {
    let log = Log::default();
    report_macros::select_tail!(Probe(&log, "scope"), Probe(&log, "temp"), {
        log.borrow_mut().push("fallback");
    });
    println!("tail: {}", log.take().join(","));
    let _pair = (
        report_macros::select_tail!(Probe(&log, "scope"), Probe(&log, "temp"), {
            log.borrow_mut().push("fallback");
        }),
        log.borrow_mut().push("observe"),
    );
    println!("tuple: {}", log.take().join(","));
    report_macros::select_statement!(Probe(&log, "scope"), Probe(&log, "temp"), {
        log.borrow_mut().push("fallback");
    });
    println!("stmt: {}", log.take().join(","));
    report_macros::forward!({
        let _scope = Probe(&log, "scope");
        if let Some(()) = Probe(&log, "temp").lookup() {
            ()
        } else {
            log.borrow_mut().push("fallback");
        }
    });
    println!("forwarded: {}", log.take().join(","));
    println!("owner: {}", report_macros::owner!());
}
