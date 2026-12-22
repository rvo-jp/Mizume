mod policy;

use policy as reports;

fn render(limit: Option<u32>) -> Vec<u32> {
    reports::rows(limit)
}

fn scheduled(limit: Option<u32>) -> Vec<u32> {
    render(limit)
}

fn preview(limit: Option<u32>) -> Vec<u32> {
    reports::rows(policy::RowLimit::AtMost(limit.unwrap_or(2)))
}

fn main() {
    let scheduled_rows = scheduled(::core::option::Option::Some(3));
    let export_rows = render(::core::option::Option::None);
    assert_eq!(scheduled_rows, vec![1, 2, 3]);
    assert_eq!(export_rows, vec![1, 2, 3, 4]);
    assert_eq!(preview(::core::option::Option::None), vec![1, 2]);
}
