use super::{AppliedOperation, MAX_APPLIED_OPERATIONS};
use crate::digest::{is_sha256, sha256_hex};
use crate::identity::TrackedIds;
use crate::model::{
    BYTE_LIMIT, FORMAT, Graph, Id, Input, Node, NodeTable, deserialize_unique_keys,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::{
    Deserialize, Serialize, Serializer,
    ser::{Error as _, SerializeMap},
};
use serde_json::value::to_raw_value;
use std::{
    collections::{BTreeMap, BTreeSet, btree_map::Entry},
    io::{self, Read, Write},
    sync::Arc,
};

const SHARED_FIXTURE_FORMAT: u32 = 2;
const APPLIED_OPERATION_FORMAT: u32 = 3;
const MIN_SHARED_BYTES: usize = 4096;

#[derive(Deserialize, Serialize)]
#[serde(
    deny_unknown_fields,
    bound(deserialize = "N: Deserialize<'de>, T: Deserialize<'de>")
)]
struct Snapshot<N, T = TrackedIds> {
    format: u32,
    revision: u32,
    next_id: u32,
    entry: Option<Id>,
    nodes: N,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    byte_fixtures: Option<ByteFixtures>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    tracked_ids: Option<T>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    applied_operations: Vec<AppliedOperation>,
}

#[derive(Default)]
pub(super) struct SavedSnapshot {
    pub(super) graph: Graph,
    pub(super) applied_operations: Vec<AppliedOperation>,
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

pub(super) fn write(
    mut output: impl Write,
    graph: &Graph,
    applied_operations: &[AppliedOperation],
) -> io::Result<()> {
    if graph
        .tracked_ids
        .as_ref()
        .is_some_and(|ids| !ids.valid(graph))
    {
        return Err(invalid("invalid allocation identities"));
    }
    if !valid_operations(applied_operations, graph.revision) {
        return Err(invalid("invalid durable apply outcomes"));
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
    let byte_fixtures = (byte_count >= MIN_SHARED_BYTES)
        .then(|| ByteFixtures::collect(graph))
        .transpose()?;
    let snapshot = Snapshot {
        format: if !applied_operations.is_empty() {
            APPLIED_OPERATION_FORMAT
        } else if byte_fixtures.is_some() {
            SHARED_FIXTURE_FORMAT
        } else {
            graph.format
        },
        revision: graph.revision,
        next_id: graph.next_id,
        entry: graph.entry,
        nodes: NodeRows {
            nodes: &graph.nodes,
            shared: byte_fixtures.is_some(),
        },
        byte_fixtures,
        tracked_ids: graph.tracked_ids.as_ref(),
        applied_operations: applied_operations.to_vec(),
    };
    serde_json::to_writer_pretty(&mut output, &snapshot)?;
    writeln!(output)
}

/// Serialize each node as a compact JSON value so Git can diff whole node rows.
/// The surrounding snapshot and allocation origins use the standard layout.
struct NodeRows<'a> {
    nodes: &'a NodeTable,
    shared: bool,
}

impl Serialize for NodeRows<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(self.nodes.len()))?;
        for (id, node) in self.nodes {
            let raw = if self.shared
                && example_inputs(node).is_some_and(|inputs| {
                    inputs.iter().any(|input| matches!(input, Input::Bytes(_)))
                }) {
                let mut stored = node.clone();
                let Node::Requirement { inputs, .. } = &mut stored else {
                    unreachable!("only function examples have fixture inputs");
                };
                inputs.retain(|input| !matches!(input, Input::Bytes(_)));
                to_raw_value(&stored)
            } else {
                to_raw_value(node)
            }
            .map_err(S::Error::custom)?;
            map.serialize_entry(id, &raw)?;
        }
        map.end()
    }
}

pub(crate) fn read(input: impl Read) -> io::Result<Graph> {
    Ok(read_saved(input)?.graph)
}

pub(super) fn read_saved(input: impl Read) -> io::Result<SavedSnapshot> {
    let disk: Snapshot<NodeTable> = serde_json::from_reader(input)?;
    let mut graph = Graph {
        format: disk.format,
        revision: disk.revision,
        next_id: disk.next_id,
        entry: disk.entry,
        nodes: disk.nodes,
        tracked_ids: disk.tracked_ids,
    };
    match (disk.format, disk.byte_fixtures) {
        (SHARED_FIXTURE_FORMAT | APPLIED_OPERATION_FORMAT, Some(fixtures)) => {
            fixtures.restore(&mut graph)?;
            graph.format = FORMAT;
        }
        (SHARED_FIXTURE_FORMAT, None) => return Err(invalid("missing shared byte fixtures")),
        (APPLIED_OPERATION_FORMAT, None) => graph.format = FORMAT,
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
    if disk.format == APPLIED_OPERATION_FORMAT {
        if disk.applied_operations.is_empty()
            || !valid_operations(&disk.applied_operations, graph.revision)
        {
            return Err(invalid("invalid durable apply outcomes"));
        }
        if let Some(record) = disk.applied_operations.last()
            && record.revision == graph.revision
            && record.snapshot_sha256 != super::fingerprint(&graph)?
        {
            return Err(invalid(
                "durable apply outcome does not match the saved graph",
            ));
        }
    } else if !disk.applied_operations.is_empty() {
        return Err(invalid(
            "unexpected durable apply outcomes for snapshot format",
        ));
    }
    Ok(SavedSnapshot {
        graph,
        applied_operations: disk.applied_operations,
    })
}

fn valid_operations(operations: &[AppliedOperation], current_revision: u32) -> bool {
    let mut identifiers = BTreeSet::new();
    let mut prior = 0;
    operations.len() <= MAX_APPLIED_OPERATIONS
        && operations.iter().all(|operation| {
            let valid = is_sha256(&operation.operation_id)
                && is_sha256(&operation.request_sha256)
                && is_sha256(&operation.snapshot_sha256)
                && operation.base_revision.checked_add(1) == Some(operation.revision)
                && operation.revision > prior
                && operation.revision <= current_revision
                && identifiers.insert(&operation.operation_id);
            prior = operation.revision;
            valid
        })
}

impl ByteFixtures {
    fn collect(graph: &Graph) -> io::Result<Self> {
        let mut content = BTreeMap::new();
        let mut by_bytes = BTreeMap::<&[u8], String>::new();
        let mut requirements = BTreeMap::new();
        for (id, inputs) in graph
            .nodes
            .iter()
            .filter_map(|(id, node)| Some((id, example_inputs(node)?)))
        {
            let mut references = Vec::new();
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
                    references.push(FixtureInput { index, sha256: key });
                }
            }
            if !references.is_empty() {
                requirements.insert(*id, references);
            }
        }
        Ok(Self {
            content,
            requirements,
        })
    }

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
    sha256_hex(data)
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
            publish_output_on_success: None,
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
            streams: None,
            argv: None,
        }
    }

    fn encoded(graph: &Graph) -> Vec<u8> {
        let mut bytes = Vec::new();
        write(&mut bytes, graph, &[]).unwrap();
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
        let disk: Snapshot<NodeTable> = serde_json::from_slice(&encoded(&small)).unwrap();
        assert_eq!(disk.format, FORMAT);
        let old = serde_json::to_vec_pretty(&small).unwrap();
        assert_eq!(read(old.as_slice()).unwrap(), small);
        assert_eq!(read(encoded(&small).as_slice()).unwrap(), small);

        let bytes = encoded(&graph);
        let disk: Snapshot<NodeTable> = serde_json::from_slice(&bytes).unwrap();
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
    fn a_node_edit_changes_only_its_line_and_revision_in_either_format() {
        let shared = fixture_graph();
        let mut plain = shared.clone();
        plain.nodes.remove(&Id(2));
        for mut graph in [plain, shared] {
            graph.tracked_ids = Some(TrackedIds::start(Id(1)).unwrap());
            graph.tracked_ids = crate::identity::after_edits(&graph, Id(1)).unwrap();
            let mut edited = graph.clone();
            let Node::Requirement { statement, .. } = edited.nodes.get_mut(&Id(1)).unwrap() else {
                panic!("expected requirement node");
            };
            *statement = "changed \"condition\"\nand line".into();
            edited.revision += 1;
            let before = String::from_utf8(encoded(&graph)).unwrap();
            let after = String::from_utf8(encoded(&edited)).unwrap();
            assert!(before.contains("    \"origins\": {\n      \"1\": {\n"));
            assert_eq!(before.lines().count(), after.lines().count());
            let edits: Vec<_> = before
                .lines()
                .zip(after.lines())
                .filter_map(|(before, after)| (before != after).then_some(after))
                .collect();
            assert_eq!(edits.len(), 2);
            assert!(edits[0].starts_with("  \"revision\": 1,"));
            assert!(edits[1].starts_with("    \"1\": {"));
            assert_eq!(read(after.as_bytes()).unwrap(), edited);
        }
    }

    #[test]
    fn durable_operations_preserve_shared_fixtures_and_allocation_identities() {
        let mut graph = fixture_graph();
        graph.revision = 3;
        graph.tracked_ids = Some(TrackedIds::start(Id(1)).unwrap());
        graph.tracked_ids = crate::identity::after_edits(&graph, Id(1)).unwrap();
        let operation = AppliedOperation {
            operation_id: "a".repeat(64),
            request_sha256: "b".repeat(64),
            base_revision: 2,
            revision: 3,
            snapshot_sha256: super::super::fingerprint(&graph).unwrap(),
        };
        let mut bytes = Vec::new();
        write(&mut bytes, &graph, std::slice::from_ref(&operation)).unwrap();
        let disk: Snapshot<NodeTable> = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(disk.format, APPLIED_OPERATION_FORMAT);
        assert!(disk.byte_fixtures.is_some());
        let restored = read_saved(bytes.as_slice()).unwrap();
        assert_eq!(restored.graph, graph);
        assert_eq!(restored.applied_operations, [operation]);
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
