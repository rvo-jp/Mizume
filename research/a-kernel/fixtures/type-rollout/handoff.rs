use std::any::Any;

pub type Emit = fn(u8) -> Option<Box<dyn Any>>;
pub type Accept = fn(&dyn Any) -> Option<u8>;

pub fn verify(emit: Emit, accept: Accept) -> Result<(), (u8, Option<u8>)> {
    verify_through(emit, accept, u8::MAX)
}

pub fn verify_through(emit: Emit, accept: Accept, maximum: u8) -> Result<(), (u8, Option<u8>)> {
    for input in u8::MIN..=maximum {
        let output = emit(input).as_deref().and_then(accept);
        if output != Some(input) {
            return Err((input, output));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn emit(input: u8) -> Option<Box<dyn Any>> {
        Some(Box::new(input))
    }

    fn first_only(payload: &dyn Any) -> Option<u8> {
        payload
            .downcast_ref::<u8>()
            .copied()
            .filter(|input| *input != 127)
    }

    fn with_later_mismatch(payload: &dyn Any) -> Option<u8> {
        first_only(payload).filter(|input| *input != 200)
    }

    #[test]
    fn the_first_mismatch_cannot_certify_a_later_included_singleton() {
        assert_eq!(verify(emit, first_only), Err((127, None)));
        assert_eq!(verify(emit, with_later_mismatch), Err((127, None)));
        let input = emit(200).unwrap();
        assert_eq!(first_only(input.as_ref()), Some(200));
        assert_eq!(with_later_mismatch(input.as_ref()), None);
    }
}
