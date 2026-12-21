//! Saved native stream inputs and expected output.
use super::{BYTE_LIMIT, FileContents, StandardStream, deserialize_unique_keys};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct StreamCheck {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) stdin: Option<FileContents>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    stdout: Option<StreamExpectation>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    stderr: Option<StreamExpectation>,
}

impl StreamCheck {
    pub(crate) fn expected(&self, stream: StandardStream) -> Option<&StreamExpectation> {
        match stream {
            StandardStream::Stdout => self.stdout.as_ref(),
            StandardStream::Stderr => self.stderr.as_ref(),
        }
    }

    pub(crate) fn channels(&self) -> impl Iterator<Item = (StandardStream, &StreamExpectation)> {
        StandardStream::ALL
            .into_iter()
            .filter_map(|stream| self.expected(stream).map(|expected| (stream, expected)))
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum StreamExpectation {
    Exact(FileContents),
    Json { json: JsonObject },
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(transparent)]
pub(crate) struct JsonObject(
    #[serde(deserialize_with = "deserialize_unique_keys")] BTreeMap<String, Scalar>,
);

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged)]
enum Scalar {
    Signed(i64),
    Unsigned(u64),
    Boolean(bool),
    String(String),
    Null,
}

impl StreamExpectation {
    pub(crate) fn expected_bytes(&self) -> usize {
        match self {
            Self::Exact(bytes) => bytes.len(),
            Self::Json { json } => serde_json::to_vec(json)
                .expect("JSON fixture serializes")
                .len(),
        }
    }

    pub(crate) fn is_json(&self) -> bool {
        matches!(self, Self::Json { .. })
    }

    pub(crate) fn capture_limit(&self) -> usize {
        match self {
            Self::Exact(bytes) => bytes.len(),
            Self::Json { .. } => BYTE_LIMIT,
        }
    }

    pub(crate) fn matches(&self, actual: &[u8]) -> bool {
        match self {
            Self::Exact(bytes) => bytes.matches(actual),
            Self::Json { json } => {
                actual.len() <= BYTE_LIMIT
                    && serde_json::from_slice::<JsonObject>(actual)
                        .is_ok_and(|value| value == *json)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::StreamExpectation;

    #[test]
    fn json_fixtures_keep_exact_integer_values_and_reject_ambiguous_keys() {
        let expected: StreamExpectation = serde_json::from_str(
            r#"{"json":{"n":18446744073709551615,"signed":-1,"success":true,"optional":null}}"#,
        )
        .unwrap();
        assert!(expected.matches(
            b"  { \"success\": true, \"signed\": -1, \"optional\": null, \"n\": 18446744073709551615 }\n"
        ));
        for actual in [
            r#"{"n":18446744073709551614,"signed":-1,"success":true,"optional":null}"#,
            r#"{"n":18446744073709551615,"signed":-1,"success":true,"optional":null,"extra":0}"#,
            r#"{"n":18446744073709551615,"signed":-1,"success":true}"#,
            r#"{"n":18446744073709551615,"signed":-1.0,"success":true,"optional":null}"#,
            r#"{"n":18446744073709551615,"\u006e":18446744073709551615,"signed":-1,"success":true,"optional":null}"#,
        ] {
            assert!(!expected.matches(actual.as_bytes()), "{actual}");
        }
        assert!(serde_json::from_str::<StreamExpectation>(r#"{"json":{"n":1,"n":1}}"#).is_err());
    }
}
