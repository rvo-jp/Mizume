use std::io::{self, BufRead};
use unicode_segmentation::{UnicodeSegmentation, UNICODE_VERSION};

fn main() {
    let (major, minor, patch) = UNICODE_VERSION;
    println!("{} {major}.{minor}.{patch}", env!("LIB_RELEASE"));
    for line in io::stdin().lock().lines() {
        let line = line.unwrap();
        let mut fields = line.split_whitespace();
        let count: usize = fields.next().unwrap().parse().unwrap();
        let text: String = fields.map(|s| char::from_u32(s.parse().unwrap()).unwrap()).collect();
        assert_eq!(count, text.chars().count());
        let mut boundaries = text.grapheme_indices(true).map(|(i, _)| i).skip(1).peekable();
        let result: String = text.char_indices().skip(1).map(|(i, _)| {
            if boundaries.next_if_eq(&i).is_some() { '1' } else { '0' }
        }).collect();
        println!("{result}");
    }
}
