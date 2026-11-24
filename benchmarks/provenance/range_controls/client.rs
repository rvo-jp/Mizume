use std::cell::Cell;
use std::fmt::{self, Display, Formatter};

// Implement one forwarding operation for each tuple arity supplied by the fixture.
struct Joined<'a, T>(&'a T, &'a str);

struct Shared(Cell<i32>);

impl Display for Shared {
    fn fmt(&self, f: &mut Formatter<'_>) -> fmt::Result {
        Display::fmt(&self.0.get(), f)
    }
}

macro_rules! join_arity {
    ($first:ident:$zero:tt $(,$ty:ident:$index:tt)*) => {
        impl<$first: Display, $($ty: Display),*> Display for Joined<'_, ($first, $($ty,)*)> {
            fn fmt(&self, f: &mut Formatter<'_>) -> fmt::Result {
                Display::fmt(&self.0.$zero, f)?;
                $(f.write_str(self.1)?; Display::fmt(&self.0.$index, f)?;)*
                Ok(())
            }
        }
    };
}

include!("arities.rs");

fn emit(key: &str, output: String) {
    print!("{key}\t=");
    for byte in output.bytes() {
        print!("{byte:02x}");
    }
    println!();
}

fn main() {
    let alias = Shared(Cell::new(-1));
    let tuple = (&alias, &alias);
    let borrowed = Joined(&tuple, ", ");
    emit("alias_before", format!("{borrowed:03}"));
    alias.0.set(8);
    emit("alias_after", format!("{borrowed:03}"));
    emit("mixed_int", format!("{:+03}", Joined(&(-3_i16, 100_i32, 1_i64), ", ")));
    emit("mixed_float", format!("{:5.5}", Joined(&(3_f32, 3.14_f64, 3.1415_f64), ", ")));
    emit("mixed_text", format!("{}", Joined(&(3, "x", -1), ", ")));
    emit("numeric_on_text", format!("{:+03}", Joined(&(3, "x", -1), ", ")));
    emit("empty_element", format!("{}", Joined(&("", "a"), "|")));
    emit("arity", wide_tuple());
    for (name, text) in [
        ("empty", ""), ("tab", "\t"), ("delimiter", "AB"), ("mixed", "AB\t\"A\0"),
        ("accent", "é"), ("wide", "日"), ("combining", "a\u{301}"),
    ] {
        emit(&format!("string/{name}/raw"), text.to_owned());
        emit(&format!("string/{name}/debug"), format!("{text:?}"));
    }
    for byte in 0_u8..128 {
        let chars = vec![char::from(byte)];
        let nested = vec![vec![], chars.clone()];
        let text: String = chars.iter().collect();
        emit(&format!("char/{byte}/{{}}"), format!("{chars:?}"));
        emit(&format!("char/{byte}/{{:s}}"), text.clone());
        emit(&format!("char/{byte}/{{:?s}}"), format!("{text:?}"));
        emit(&format!("nested/{byte}"), format!("{nested:?}"));
    }
}
