pub fn assemble_report(input: Job) -> Report {
    let manifest_value = manifest(&input);
    let rows_value = rows(input.raw, &input.index);
    let layout_value = layout(input.style, input.index);
    finish(layout_value, rows_value, manifest_value)
}
