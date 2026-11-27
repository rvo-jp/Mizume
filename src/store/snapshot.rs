use crate::model::{BYTE_LIMIT, FORMAT, Graph, Id, Input, Node, deserialize_unique_keys};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet, btree_map::Entry},
    io::{self, Read, Write},
    sync::Arc,
};

const SHARED_FIXTURE_FORMAT: u32 = 2;
const MIN_SHARED_BYTES: usize = 4096;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields, bound(deserialize = "N: Deserialize<'de>"))]
struct Snapshot<N> {
    format: u32,
    revision: u32,
    next_id: u32,
    entry: Option<Id>,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    nodes: BTreeMap<Id, N>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    byte_fixtures: Option<ByteFixtures>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    tracked_ids: Option<crate::identity::TrackedIds>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ByteFixtures {
    #[serde(deserialize_with = "deserialize_unique_keys")]
    content: BTreeMap<String, String>,
    #[serde(deserialize_with = "deserialize_unique_keys")]
    requirements: BTreeMap<Id, Vec<FixtureInput>>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct FixtureInput {
    index: usize,
    sha256: String,
}

pub(crate) fn write(output: impl Write, graph: &Graph) -> io::Result<()> {
    if graph
        .tracked_ids
        .as_ref()
        .is_some_and(|ids| !ids.valid(graph))
    {
        return Err(invalid("invalid allocation identities"));
    }
    let byte_count = graph
        .nodes
        .values()
        .filter_map(example_inputs)
        .flatten()
        .filter_map(|input| match input {
            Input::Bytes(bytes) => Some(bytes.len()),
            _ => None,
        })
        .fold(0_usize, usize::saturating_add);
    if byte_count < MIN_SHARED_BYTES {
        serde_json::to_writer_pretty(output, graph)?;
        return Ok(());
    }

    let mut content = BTreeMap::new();
    let mut by_bytes = BTreeMap::<&[u8], String>::new();
    let mut requirements = BTreeMap::new();
    let mut nodes = BTreeMap::new();
    for (&id, node) in &graph.nodes {
        let mut reference_inputs = Vec::new();
        if let Some(inputs) = example_inputs(node) {
            for (index, input) in inputs.iter().enumerate() {
                if let Input::Bytes(bytes) = input {
                    let key = match by_bytes.entry(bytes.as_ref()) {
                        Entry::Occupied(slot) => slot.get().clone(),
                        Entry::Vacant(slot) => {
                            let key = checksum(bytes);
                            if content
                                .insert(key.clone(), STANDARD.encode(bytes))
                                .is_some()
                            {
                                return Err(invalid(
                                    "distinct shared byte fixtures have the same checksum",
                                ));
                            }
                            slot.insert(key.clone());
                            key
                        }
                    };
                    reference_inputs.push(FixtureInput { index, sha256: key });
                }
            }
        }
        if reference_inputs.is_empty() {
            nodes.insert(id, Cow::Borrowed(node));
        } else {
            let mut stored = node.clone();
            let Node::Requirement { inputs, .. } = &mut stored else {
                unreachable!("only function examples have fixture inputs");
            };
            inputs.retain(|input| !matches!(input, Input::Bytes(_)));
            nodes.insert(id, Cow::Owned(stored));
            requirements.insert(id, reference_inputs);
        }
    }
    let snapshot = Snapshot {
        format: SHARED_FIXTURE_FORMAT,
        revision: graph.revision,
        next_id: graph.next_id,
        entry: graph.entry,
        nodes,
        byte_fixtures: Some(ByteFixtures {
            content,
            requirements,
        }),
        tracked_ids: graph.tracked_ids.clone(),
    };
    serde_json::to_writer_pretty(output, &snapshot)?;
    Ok(())
}

pub(crate) fn read(input: impl Read) -> io::Result<Graph> {
    let disk: Snapshot<Node> = serde_json::from_reader(input)?;
    let mut graph = Graph {
        format: disk.format,
        revision: disk.revision,
        next_id: disk.next_id,
        entry: disk.entry,
        nodes: disk.nodes.into(),
        tracked_ids: disk.tracked_ids,
    };
    match (disk.format, disk.byte_fixtures) {
        (SHARED_FIXTURE_FORMAT, Some(fixtures)) => {
            fixtures.restore(&mut graph)?;
            graph.format = FORMAT;
        }
        (SHARED_FIXTURE_FORMAT, None) => return Err(invalid("missing shared byte fixtures")),
        (_, Some(_)) => {
            return Err(invalid(
                "unexpected shared byte fixtures for snapshot format",
            ));
        }
        (_, None) => {}
    }
    if let Some(ids) = &graph.tracked_ids
        && !ids.valid(&graph)
    {
        return Err(invalid("invalid allocation identities"));
    }
    Ok(graph)
}

impl ByteFixtures {
    fn restore(self, graph: &mut Graph) -> io::Result<()> {
        if self.content.is_empty() || self.requirements.is_empty() {
            return Err(invalid(
                "missing shared byte fixture contents or references",
            ));
        }
        let mut contents = BTreeMap::<_, Arc<[u8]>>::new();
        for (key, encoded) in self.content {
            if encoded.len() > BYTE_LIMIT.div_ceil(3) * 4 {
                return Err(invalid("shared byte fixture exceeds the byte limit"));
            }
            let data = STANDARD
                .decode(encoded)
                .map_err(|_| invalid("invalid shared byte fixture encoding"))?;
            if data.len() > BYTE_LIMIT || checksum(&data) != key {
                return Err(invalid("shared byte fixture size or checksum mismatch"));
            }
            contents.insert(key, data.into());
        }

        let mut used = BTreeSet::new();
        for (id, references) in self.requirements {
            let Some(Node::Requirement {
                expected_result: Some(_),
                inputs,
                ..
            }) = graph.nodes.get_mut(&id)
            else {
                return Err(invalid(format!(
                    "shared byte fixture has no function example {id}"
                )));
            };
            if references.is_empty() || inputs.iter().any(|input| matches!(input, Input::Bytes(_)))
            {
                return Err(invalid(format!(
                    "invalid shared byte fixture inputs for example {id}"
                )));
            }
            let mut inline = std::mem::take(inputs).into_iter();
            inputs.reserve(inline.len() + references.len());
            for FixtureInput { index, sha256 } in references {
                if index < inputs.len() || index - inputs.len() > inline.len() {
                    return Err(invalid(format!(
                        "invalid shared byte fixture index for example {id}"
                    )));
                }
                inputs.extend(inline.by_ref().take(index - inputs.len()));
                let Some((key, bytes)) = contents.get_key_value(&sha256) else {
                    return Err(invalid(format!(
                        "missing shared byte fixture for example {id}"
                    )));
                };
                inputs.push(Input::Bytes(Arc::clone(bytes)));
                used.insert(key);
            }
            inputs.extend(inline);
        }
        if used.len() != contents.len() {
            return Err(invalid("unreferenced shared byte fixture"));
        }
        Ok(())
    }
}

fn example_inputs(node: &Node) -> Option<&[Input]> {
    match node {
        Node::Requirement {
            expected_result: Some(_),
            inputs,
            ..
        } => Some(inputs),
        _ => None,
    }
}

fn checksum(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}

fn invalid(message: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn example(inputs: Vec<Input>) -> Node {
        Node::Requirement {
            retained: true,
            delegation: None,
            allowed_file_effects: None,
            file_read_limits: None,
            forbid_calls: None,
            parameter_flow: None,
            preserve_reference: false,
            preserve_result_from: None,
            postcondition: None,
            statement: "saved inputs in order".into(),
            targets: vec![Id(3)],
            expected_result: Some(crate::model::Literal::Integer(4).into()),
            substitute: None,
            exit_code: None,
            inputs,
            files: None,
        }
    }

    fn encoded(graph: &Graph) -> Vec<u8> {
        let mut bytes = Vec::new();
        write(&mut bytes, graph).unwrap();
        bytes
    }

    fn fixture_graph() -> Graph {
        let bytes = Arc::<[u8]>::from([0, 127, 255].repeat(1000));
        Graph {
            next_id: 4,
            nodes: BTreeMap::from([
                (
                    Id(1),
                    example(vec![
                        Input::Bytes(Arc::clone(&bytes)),
                        Input::I32(5),
                        Input::Bytes(Arc::from([])),
                    ]),
                ),
                (
                    Id(2),
                    example(vec![Input::Size { size: 9 }, Input::Bytes(bytes)]),
                ),
            ])
            .into(),
            ..Graph::default()
        }
    }

    #[test]
    fn writes_legacy_for_small_examples_and_restores_shared_formats() {
        let graph = fixture_graph();
        let mut small = graph.clone();
        small.nodes.remove(&Id(2));
        assert_eq!(encoded(&small), serde_json::to_vec_pretty(&small).unwrap());
        assert_eq!(read(encoded(&small).as_slice()).unwrap(), small);

        let bytes = encoded(&graph);
        let disk: Snapshot<Node> = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(disk.format, SHARED_FIXTURE_FORMAT);
        assert_eq!(disk.byte_fixtures.unwrap().content.len(), 2);

        let restored = read(bytes.as_slice()).unwrap();
        assert_eq!(restored, graph);
        assert_eq!(encoded(&restored), bytes);
        let first = example_inputs(&restored.nodes[&Id(1)]).unwrap();
        let other = example_inputs(&restored.nodes[&Id(2)]).unwrap();
        let (Input::Bytes(first), Input::Bytes(other)) = (&first[0], &other[1]) else {
            panic!("expected restored byte inputs");
        };
        assert!(Arc::ptr_eq(first, other));
    }

    #[test]
    fn rejects_incomplete_and_inconsistent_shared_fixtures() {
        let bytes = encoded(&fixture_graph());
        let disk: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        let key = disk["byte_fixtures"]["requirements"]["2"][0]["sha256"]
            .as_str()
            .unwrap()
            .to_owned();
        let invalid = [
            ("/byte_fixtures", "missing shared byte fixtures"),
            (
                "/byte_fixtures/content",
                "invalid shared byte fixture encoding",
            ),
            (
                "/byte_fixtures/requirements",
                "invalid shared byte fixture index for example 1",
            ),
            (
                "/byte_fixtures/requirements/2",
                "missing shared byte fixture for example 2",
            ),
        ];
        for (index, (pointer, message)) in invalid.into_iter().enumerate() {
            let mut candidate = disk.clone();
            let field = candidate.pointer_mut(pointer).unwrap();
            match index {
                0 => *field = serde_json::Value::Null,
                1 => field[key.as_str()] = serde_json::json!("~"),
                2 => field["1"][1]["index"] = serde_json::json!(0),
                _ => field[0]["sha256"] = serde_json::json!("missing"),
            }
            let error = read(serde_json::to_vec(&candidate).unwrap().as_slice()).unwrap_err();
            assert!(error.to_string().contains(message), "{error}");
        }
        let mut changed = disk;
        changed["byte_fixtures"]["content"][key.as_str()] = serde_json::json!("AA==");
        assert!(
            read(serde_json::to_vec(&changed).unwrap().as_slice())
                .unwrap_err()
                .to_string()
                .contains("checksum")
        );
    }
}
