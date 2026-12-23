use std::any::Any;

pub type Emit = fn(u8) -> Option<Box<dyn Any>>;
pub type Accept = fn(&dyn Any) -> Option<u8>;

pub fn verify(emit: Emit, accept: Accept) -> Result<(), (u8, Option<u8>)> {
    for input in u8::MIN..=u8::MAX {
        let output = emit(input).as_deref().and_then(accept);
        if output != Some(input) {
            return Err((input, output));
        }
    }
    Ok(())
}
