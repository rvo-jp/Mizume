// Bounded repair candidate for the bat replay. The argument stream has already
// been assembled from configuration, environment and CLI by bat itself.
fn expand_paging_aliases(args: Vec<std::ffi::OsString>) -> Vec<std::ffi::OsString> {
    if args.is_empty() {
        return args;
    }
    let end = args
        .iter()
        .enumerate()
        .skip(1)
        .find(|(_, arg)| *arg == "--")
        .map_or(args.len(), |(i, _)| i);
    let mut plain_count = 0;
    let mut expanded = vec![args[0].clone()];
    let mut saw_alias = false;
    for arg in &args[1..end] {
        match arg.to_str() {
            Some("-P" | "--no-paging" | "--no-pager") => {
                saw_alias = true;
                expanded.push(PAGING_ALIAS.into());
            }
            Some("-p" | "--plain" | "-pp") => {
                saw_alias = true;
                plain_count += if arg == "-pp" { 2 } else { 1 };
                if plain_count > 2 {
                    return args;
                }
                if plain_count == 1 {
                    expanded.push(PLAIN_ALIAS.into());
                } else {
                    expanded.extend(
                        DOUBLE_ALIAS
                            .split_whitespace()
                            .map(std::ffi::OsString::from),
                    );
                }
            }
            Some("--paging=auto" | "--paging=never" | "--paging=always" | "--no-config") => {
                expanded.push(arg.clone())
            }
            Some(value)
                if matches!(
                    value.split_once('='),
                    Some((
                        "--color" | "--decorations" | "--terminal-width" | "--pager",
                        _
                    ))
                ) =>
            {
                expanded.push(arg.clone())
            }
            Some("--style=numbers") if !saw_alias => expanded.push(arg.clone()),
            Some(name) if !name.starts_with('-') && name != "cache" => expanded.push(arg.clone()),
            _ => return args,
        }
    }
    if !saw_alias {
        return args;
    }
    expanded.extend_from_slice(&args[end..]);
    expanded
}
