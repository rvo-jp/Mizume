use super::MAX_EXACT_JSON_INTEGER;
use serde::{Deserialize, Deserializer, Serializer, de::Error};

const MAX_EXACT: i64 = MAX_EXACT_JSON_INTEGER as i64;
const MIN_EXACT: i64 = -MAX_EXACT;

pub(super) fn serialize<S: Serializer>(value: &i64, serializer: S) -> Result<S::Ok, S::Error> {
    if (MIN_EXACT..=MAX_EXACT).contains(value) {
        serializer.serialize_i64(*value)
    } else {
        serializer.serialize_str(&value.to_string())
    }
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged)]
pub(super) enum Wire {
    Integer(#[schemars(range(min = MIN_EXACT, max = MAX_EXACT))] i64),
    Decimal(#[schemars(regex(pattern = "^(0|-?[1-9][0-9]{0,18})$"))] String),
}

pub(super) fn deserialize<'de, D: Deserializer<'de>>(deserializer: D) -> Result<i64, D::Error> {
    match Wire::deserialize(deserializer)? {
        Wire::Integer(value) if (MIN_EXACT..=MAX_EXACT).contains(&value) => Ok(value),
        Wire::Integer(_) => Err(D::Error::custom(
            "use a decimal string outside the exact JSON integer range",
        )),
        Wire::Decimal(text) => {
            let digits = text.strip_prefix('-').unwrap_or(&text);
            if text == "0"
                || matches!(digits.as_bytes(), [b'1'..=b'9', rest @ ..] if rest.iter().all(u8::is_ascii_digit))
            {
                text.parse()
                    .map_err(|_| D::Error::custom("signed integer must fit i64"))
            } else {
                Err(D::Error::custom(
                    "use signed decimal digits without leading zeros",
                ))
            }
        }
    }
}
