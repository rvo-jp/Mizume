// A formatter can publish an optional character operation once for its element type.
use std::fmt::Debug;

trait Element: Debug {
    const CHARACTER: Option<fn(&Self) -> char> = None;
}

impl Element for char {
    const CHARACTER: Option<fn(&Self) -> char> = Some(|c| *c);
}

impl Element for i32 {}
impl Element for i8 {}
impl<T: Debug> Element for Vec<T> {}
impl Element for String {}

#[derive(Debug)]
struct User<'a>(&'a str);
impl Element for User<'_> {}

fn field<'a, T: Element + 'a>(
    values: impl IntoIterator<Item = &'a T>,
    spec: &str,
) -> Option<String> {
    match spec {
        "s" | "?s" => {
            let convert = T::CHARACTER?;
            let text: String = values.into_iter().map(convert).collect();
            Some(if spec == "s" {
                text
            } else {
                format!("{text:?}")
            })
        }
        "" => Some(format!("{:?}", values.into_iter().collect::<Vec<_>>())),
        _ => None,
    }
}

fn main() {
    let storage = String::from("borrowed");
    let user = User(&storage);
    assert_eq!(user.0, "borrowed");
    for (name, value) in [
        ("char", field(['A', '\t'].iter(), "s")),
        ("debug", field(['A', '\t'].iter(), "?s")),
        ("empty", field([].iter() as std::slice::Iter<'_, char>, "s")),
        (
            "filtered",
            field(['A', 'x', 'B'].iter().filter(|c| **c != 'x'), "s"),
        ),
        ("int", field([65_i32].iter(), "s")),
        ("signed_byte", field([65_i8].iter(), "s")),
        (
            "empty_int",
            field([].iter() as std::slice::Iter<'_, i32>, "s"),
        ),
        ("nested", field([vec!['A', 'B']].iter(), "")),
        ("old_strings", field([String::from("a")].iter(), "")),
        ("borrowed", field([user].iter(), "")),
    ] {
        print!("{name}\t");
        match value {
            Some(text) => {
                print!("=");
                for byte in text.bytes() {
                    print!("{byte:02x}");
                }
            }
            None => print!("!"),
        }
        println!();
    }
}
