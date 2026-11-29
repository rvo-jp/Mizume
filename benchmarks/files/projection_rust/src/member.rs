use serde::de::{DeserializeSeed, Deserializer, IgnoredAny, MapAccess, Visitor};
use serde_json::value::RawValue;
use std::fmt;

struct Key<'a>(&'a str);

impl<'de> DeserializeSeed<'de> for Key<'_> {
    type Value = bool;
    fn deserialize<D: Deserializer<'de>>(self, decoder: D) -> Result<bool, D::Error> {
        decoder.deserialize_str(self)
    }
}

impl<'de> Visitor<'de> for Key<'_> {
    type Value = bool;
    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a JSON object key")
    }
    fn visit_str<E: serde::de::Error>(self, name: &str) -> Result<bool, E> {
        Ok(name == self.0)
    }
}

struct Select<'a>(&'a str);

impl<'de> DeserializeSeed<'de> for Select<'_> {
    type Value = (Option<&'de RawValue>, bool);
    fn deserialize<D: Deserializer<'de>>(self, decoder: D) -> Result<Self::Value, D::Error> {
        decoder.deserialize_map(self)
    }
}

impl<'de> Visitor<'de> for Select<'_> {
    type Value = (Option<&'de RawValue>, bool);
    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a JSON object")
    }
    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let mut found = None;
        let mut duplicate = false;
        while let Some(matching_key) = map.next_key_seed(Key(self.0))? {
            if matching_key && found.is_none() {
                found = Some(map.next_value::<&RawValue>()?);
            } else {
                duplicate |= matching_key;
                map.next_value::<IgnoredAny>()?;
            }
        }
        Ok((found, duplicate))
    }
}

#[derive(Clone, Copy)]
pub enum MemberError {
    InvalidDocument,
    NotObject,
    Duplicate,
}

impl MemberError {
    pub fn label(self) -> &'static str {
        match self {
            Self::InvalidDocument => "invalid_document",
            Self::NotObject => "not_object",
            Self::Duplicate => "duplicate",
        }
    }
}

pub fn member<'a>(line: &'a [u8], key: &str) -> Result<Option<&'a str>, MemberError> {
    let text = std::str::from_utf8(line).map_err(|_| MemberError::InvalidDocument)?;
    if !text
        .trim_start_matches([' ', '\t', '\r', '\n'])
        .starts_with('{')
    {
        serde_json::from_str::<IgnoredAny>(text).map_err(|_| MemberError::InvalidDocument)?;
        return Err(MemberError::NotObject);
    }
    let mut decoder = serde_json::Deserializer::from_str(text);
    let (found, duplicate) = Select(key)
        .deserialize(&mut decoder)
        .map_err(|_| MemberError::InvalidDocument)?;
    decoder.end().map_err(|_| MemberError::InvalidDocument)?;
    if duplicate {
        return Err(MemberError::Duplicate);
    }
    Ok(found.map(RawValue::get))
}
