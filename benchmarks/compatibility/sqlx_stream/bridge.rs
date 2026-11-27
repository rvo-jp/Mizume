// Linked into the native publication fixture, beside the ordinary SQLx runner.
#[unsafe(no_mangle)]
extern "C" fn sqlx_observe_events(view: i32, case: i32) -> i32 {
    let (Some(&view_name), Some(&case_name)) = (VIEWS.get(view as usize), CASES.get(case as usize)) else {
        return 2;
    };
    let filename = format!("sqlx-{case}.sqlite");
    let Ok((version, observed)) = observe(Path::new(&filename), view_name, case_name) else {
        return 3;
    };
    if std::fs::remove_file(filename).is_err() {
        return 6;
    }
    if version != "3.46.0" {
        return 4;
    }

    let mut events = Vec::new();
    for token in observed {
        if token == "end" {
            events.push(r#"{"kind":"end"}"#.to_owned());
        } else if token != "limit" {
            let Some((kind @ ("error" | "row" | "changes"), number)) = token.split_once(':') else {
                return 5;
            };
            let Ok(number) = number.parse::<i64>() else {
                return 5;
            };
            events.push(if kind == "error" {
                format!(r#"{{"kind":"error","code":"{number}"}}"#)
            } else {
                format!(r#"{{"kind":"value","channel":"{kind}","value":{number}}}"#)
            });
        }
    }
    match std::fs::write(format!("trace-{case}.json"), format!("[{}]", events.join(","))) {
        Ok(()) => 0,
        Err(_) => 6,
    }
}

// A second implementation path for the same approved row-collection behavior.
#[unsafe(no_mangle)]
extern "C" fn sqlx_observe_alternate(view: i32, case: i32) -> i32 {
    sqlx_observe_events(view, case)
}
