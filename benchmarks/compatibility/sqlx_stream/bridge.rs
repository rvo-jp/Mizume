// Linked into the native publication fixture, beside the ordinary SQLx runner.
#[unsafe(no_mangle)]
unsafe extern "C" fn sqlx_observe_events(
    view: i32,
    case: i32,
    bytes: *const u8,
    length: usize,
) -> i32 {
    let Some(&view) = VIEWS.get(view as usize) else {
        return 2;
    };
    if bytes.is_null() || length > isize::MAX as usize {
        return 2;
    }
    // The observer keeps the SQL buffer readable for the duration of this call.
    let Ok(sql) = std::str::from_utf8(unsafe { std::slice::from_raw_parts(bytes, length) }) else {
        return 2;
    };
    let filename = format!("sqlx-{case}.sqlite");
    let Ok((version, observed)) = observe(Path::new(&filename), view, sql) else {
        return 3;
    };
    if version != "3.46.0" {
        return 4;
    }

    let mut events = Vec::new();
    for token in observed {
        if token == "end" {
            events.push(r#"{"kind":"end"}"#.to_owned());
        } else if !matches!(token.as_str(), "limit" | "none") {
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
    match std::fs::write(
        format!("trace-{case}.json"),
        format!("[{}]", events.join(",")),
    ) {
        Ok(()) => 0,
        Err(_) => 6,
    }
}

// A second implementation path for the same approved row-collection behavior.
#[unsafe(no_mangle)]
unsafe extern "C" fn sqlx_observe_alternate(
    view: i32,
    case: i32,
    bytes: *const u8,
    length: usize,
) -> i32 {
    unsafe { sqlx_observe_events(view, case, bytes, length) }
}
