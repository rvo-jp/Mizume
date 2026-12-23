use std::fmt::{Display, Write};

pub(super) fn span_fits(
    body: &mut String,
    name: &str,
    length: &str,
    offset: &str,
    width: u64,
) -> String {
    let result = format!("%{name}_fits");
    if width == 1 {
        writeln!(body, "  {result} = icmp ult i64 {offset}, {length}").unwrap();
    } else {
        // Subtract from the length so an index near SIZE_MAX cannot wrap into bounds.
        writeln!(
            body,
            r#"  %{name}_wide = icmp uge i64 {length}, {width}
  %{name}_last = sub i64 {length}, {width}
  %{name}_in_range = icmp ule i64 {offset}, %{name}_last
  {result} = and i1 %{name}_wide, %{name}_in_range"#
        )
        .unwrap();
    }
    result
}

pub(super) struct UnalignedWord {
    pub(super) bits: u64,
    pub(super) big_endian: bool,
}

impl UnalignedWord {
    pub(super) fn load(&self, body: &mut String, target: &str, base: &str, offset: impl Display) {
        let bits = self.bits;
        let raw = if self.big_endian {
            format!("{target}_raw")
        } else {
            target.to_owned()
        };
        writeln!(body, "  {target}_address = getelementptr i8, ptr {base}, i64 {offset}\n  {raw} = load i{bits}, ptr {target}_address, align 1").unwrap();
        if self.big_endian {
            self.swap(body, &raw, target);
        }
    }

    pub(super) fn store(
        &self,
        body: &mut String,
        name: &str,
        base: &str,
        offset: impl Display,
        value: &str,
    ) {
        let bits = self.bits;
        let swapped;
        let value = if self.big_endian {
            swapped = format!("%{name}_swapped");
            self.swap(body, value, &swapped);
            &swapped
        } else {
            value
        };
        writeln!(body, "  %{name}_address = getelementptr i8, ptr {base}, i64 {offset}\n  store i{bits} {value}, ptr %{name}_address, align 1").unwrap();
    }

    fn swap(&self, body: &mut String, input: &str, output: &str) {
        // All supported native targets are little endian.
        let bits = self.bits;
        writeln!(
            body,
            "  {output} = call i{bits} @llvm.bswap.i{bits}(i{bits} {input})"
        )
        .unwrap();
    }
}
