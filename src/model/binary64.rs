use serde::{Deserialize, Serialize};

/// Exact stored bits, with a decimal form for constructing a finite value.
#[derive(
    Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize, schemars::JsonSchema,
)]
#[serde(try_from = "Binary64Form", into = "Binary64Form")]
#[schemars(with = "Binary64Form")]
pub struct Binary64(u64);

impl Binary64 {
    pub(crate) fn from_bits(bits: u64) -> Self {
        Self(bits)
    }

    pub(crate) fn bits(self) -> u64 {
        self.0
    }
}

#[derive(Deserialize, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
enum Binary64Form {
    Bits {
        #[serde(with = "super::size_value")]
        #[schemars(with = "super::size_value::Wire")]
        bits: u64,
    },
    Decimal {
        decimal: String,
    },
}

impl From<Binary64> for Binary64Form {
    fn from(number: Binary64) -> Self {
        Self::Bits {
            bits: number.bits(),
        }
    }
}

impl TryFrom<Binary64Form> for Binary64 {
    type Error = &'static str;

    fn try_from(form: Binary64Form) -> Result<Self, Self::Error> {
        match form {
            Binary64Form::Bits { bits } => Ok(Self::from_bits(bits)),
            Binary64Form::Decimal { decimal } => {
                let invalid = "use a finite binary64 decimal or supply its exact bits";
                let value = decimal.parse::<f64>().map_err(|_| invalid)?;
                if !value.is_finite() {
                    return Err(invalid);
                }
                Ok(Self::from_bits(value.to_bits()))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Binary64;
    use serde_json::{from_value, json, to_value};

    #[test]
    fn decimal_edits_serialize_as_exact_bits() {
        for (decimal, bits) in [
            ("0.1", "4591870180066957722"),
            ("-0", "9223372036854775808"),
        ] {
            let value: Binary64 = from_value(json!({"decimal": decimal})).unwrap();
            let encoded = to_value(value).unwrap();
            assert_eq!(encoded, json!({"bits": bits}));
            assert_eq!(from_value::<Binary64>(encoded).unwrap(), value);
        }
        assert!(from_value::<Binary64>(json!({"decimal": "1e9999"})).is_err());
        assert!(from_value::<Binary64>(json!({"decimal": "NaN"})).is_err());
        assert!(from_value::<Binary64>(json!({"decimal": "0", "bits": "0"})).is_err());
    }
}
