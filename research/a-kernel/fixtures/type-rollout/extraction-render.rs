use super::PREFIX;

pub fn render(value: u8) -> String {
    format!("{PREFIX}-{value:03}")
}
