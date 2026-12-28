//! Project a section of the reference compiled with this version of Mizume.
use crate::kernel::{Outcome, failure};
use serde_json::{Value, json};
use std::collections::BTreeSet;

include!(concat!(env!("OUT_DIR"), "/references.rs"));

fn source(name: &str) -> Option<&'static str> {
    SOURCES
        .binary_search_by_key(&name, |&(filename, _)| filename)
        .ok()
        .map(|index| SOURCES[index].1)
}

fn reader_markdown(markdown: &str) -> String {
    markdown
        .trim_end()
        .lines()
        .filter(|line| {
            !matches!(
                line.trim(),
                "<!-- authority: user -->"
                    | "<!-- authority: agent -->"
                    | "<!-- authority: unknown -->"
            )
        })
        .collect::<Vec<_>>()
        .join("\n")
}

pub(super) fn node_reference() -> String {
    reader_markdown(source("NODES.md").expect("embedded node reference"))
}

struct Heading<'a> {
    title: &'a str,
    anchor: String,
    offset: usize,
    depth: usize,
}

fn headings(document: &str) -> Vec<Heading<'_>> {
    let mut headings = Vec::new();
    let mut used = BTreeSet::new();
    let mut offset = 0;
    let mut fence = None;
    for line in document.split_inclusive('\n') {
        let start = offset;
        offset += line.len();
        let text = line.trim_end();
        let first = text.as_bytes().first().copied();
        if matches!(first, Some(b'`' | b'~')) {
            let width = text.bytes().take_while(|byte| Some(*byte) == first).count();
            if width >= 3 {
                match fence {
                    None => fence = Some((first, width)),
                    Some((marker, opened))
                        if marker == first
                            && width >= opened
                            && text[width..].trim().is_empty() =>
                    {
                        fence = None;
                    }
                    _ => {}
                }
                continue;
            }
        }
        if fence.is_some() {
            continue;
        }
        let depth = text.bytes().take_while(|&byte| byte == b'#').count();
        if !(1..=6).contains(&depth) || !text[depth..].starts_with(' ') {
            continue;
        }
        let title = text[depth..].trim();
        let stem: String = title
            .chars()
            .flat_map(char::to_lowercase)
            .filter(|&ch| ch.is_alphanumeric() || matches!(ch, ' ' | '_' | '-'))
            .map(|ch| if ch == ' ' { '-' } else { ch })
            .collect();
        let mut anchor = stem.clone();
        let mut suffix = 1;
        while !used.insert(anchor.clone()) {
            anchor = format!("{stem}-{suffix}");
            suffix += 1;
        }
        headings.push(Heading {
            title,
            anchor,
            offset: start,
            depth,
        });
    }
    headings
}

pub(super) fn describe(reference: &str) -> Outcome<Value> {
    let (name, section) = reference
        .split_once('#')
        .map_or((reference, None), |(file, section)| (file, Some(section)));
    let document = source(name).ok_or_else(|| failure("unknown_reference", None, name))?;
    let headings = headings(document);
    let Some(section) = section else {
        return Ok(json!({"reference":name,"sections":outline(name, headings.iter())}));
    };
    let index = headings
        .iter()
        .position(|heading| heading.anchor == section)
        .ok_or_else(|| failure("unknown_reference_section", None, reference))?;
    let end = headings
        .get(index + 1)
        .map_or(document.len(), |heading| heading.offset);
    let markdown = reader_markdown(&document[headings[index].offset..end]);
    let depth = headings[index].depth;
    let descendants = headings[index + 1..]
        .iter()
        .take_while(|heading| heading.depth > depth);
    let subsections = outline(name, descendants);
    let mut result = json!({"reference":reference,"markdown":markdown.trim_end()});
    if !subsections.is_empty() {
        result["subsections"] = json!(subsections);
    }
    Ok(result)
}

fn outline<'a>(name: &str, headings: impl Iterator<Item = &'a Heading<'a>>) -> Vec<Value> {
    headings
        .map(|heading| json!({"title":heading.title,"reference":format!("{name}#{}",heading.anchor)}))
        .collect()
}
