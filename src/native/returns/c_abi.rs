//! Load each tested C symbol from the separately generated native library.
use crate::{
    lower::llvm_type,
    model::{BYTE_LIMIT, CArgument, CLengthEncoding, CSignatureRef, Graph, Id, Type},
};
use std::{fmt::Write, path::Path};

pub(super) fn loader<'a>(
    ir: &mut String,
    path: &Path,
    boundaries: impl Iterator<Item = (Id, &'a str)>,
    flags: u32,
) {
    emit_string(
        ir,
        "mizume.test.library_path",
        path.as_os_str().as_encoded_bytes(),
    );
    for (id, symbol) in boundaries {
        emit_string(ir, &format!("mizume.test.name.{id}"), symbol.as_bytes());
    }
    // Resolve the symbols through this specific opened library.
    ir.push_str(
        r#"
declare ptr @dlopen(ptr, i32)
declare ptr @dlsym(ptr, ptr)
@mizume.test.library = internal global ptr null
define internal ptr @mizume.test.symbol(ptr %name) {
entry:
  %handle = load ptr, ptr @mizume.test.library
  %loaded = icmp ne ptr %handle, null
  br i1 %loaded, label %lookup, label %load
load:
"#,
    );
    writeln!(
        ir,
        "  %opened = call ptr @dlopen(ptr @mizume.test.library_path, i32 {flags})"
    )
    .unwrap();
    ir.push_str(
        r#"
  %ok = icmp ne ptr %opened, null
  br i1 %ok, label %ready, label %failure
ready:
  store ptr %opened, ptr @mizume.test.library
  br label %lookup
lookup:
  %library = phi ptr [ %handle, %entry ], [ %opened, %ready ]
  %function = call ptr @dlsym(ptr %library, ptr %name)
  ret ptr %function
failure:
  ret ptr null
}
"#,
    );
}

fn emit_string(ir: &mut String, name: &str, bytes: &[u8]) {
    write!(
        ir,
        "@{name} = private constant [{} x i8] c\"",
        bytes.len() + 1
    )
    .unwrap();
    for byte in bytes {
        write!(ir, "\\{byte:02X}").unwrap();
    }
    ir.push_str("\\00\"\n");
}

pub(super) fn lookup(ir: &mut String, case: usize, id: Id) -> String {
    writeln!(
        ir,
        r#"  %cfn{case} = call ptr @mizume.test.symbol(ptr @mizume.test.name.{id})
  %present{case} = icmp ne ptr %cfn{case}, null
  br i1 %present{case}, label %c_boundary{case}, label %invalid
c_boundary{case}:"#
    )
    .unwrap();
    format!("%cfn{case}")
}

fn expand_view(ir: &mut String, case: usize, argument: usize, operand: &str, counted: bool) {
    let name = format!("%c_view{case}_{argument}");
    writeln!(
        ir,
        "  {name}.address = extractvalue {operand}, 0\n  {name}.length = extractvalue {operand}, 1"
    )
    .unwrap();
    if counted {
        writeln!(
            ir,
            "  {name}.count = alloca i64\n  store i64 {name}.length, ptr {name}.count"
        )
        .unwrap();
    }
}

pub(super) fn invoke(
    graph: &Graph,
    ir: &mut String,
    case: usize,
    target: &str,
    signature: CSignatureRef<'_>,
    args: &[String],
) {
    // Byte fixtures use actual allocation lengths capped by the snapshot validator.
    // Narrowing a generated fixture to a signed C length cannot overflow.
    const { assert!(BYTE_LIMIT <= i32::MAX as usize) };
    for (argument, (ty, counted)) in signature.abi_parameters().enumerate() {
        if ty.graph_type().is_borrowed_bytes() {
            expand_view(ir, case, argument, &args[argument], counted);
        }
    }
    let args: Vec<_> = signature
        .public_arguments()
        .iter()
        .map(|&component| match component {
            CArgument::Value { parameter } => args[parameter].clone(),
            CArgument::Address { parameter } => format!("ptr %c_view{case}_{parameter}.address"),
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::I32,
            } => {
                let name = format!("%c_view{case}_{parameter}");
                writeln!(ir, "  {name}.i32 = trunc i64 {name}.length to i32").unwrap();
                format!("i32 {name}.i32")
            }
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::Size,
            } => {
                if signature.passes_length_by_reference(parameter) {
                    format!("ptr %c_view{case}_{parameter}.count")
                } else {
                    format!("i64 %c_view{case}_{parameter}.length")
                }
            }
            CArgument::Resource => unreachable!("C exports do not accept opaque resources"),
        })
        .collect();
    let args = args.join(", ");
    let scalar_type = llvm_type(signature.returns().graph_type());
    let Some(result) = signature.result() else {
        writeln!(ir, "  %r{case} = call {scalar_type} {target}({args})").unwrap();
        return;
    };
    writeln!(
        ir,
        "  %c_scalar{case} = call {scalar_type} {target}({args})"
    )
    .unwrap();
    let record_type = llvm_type(Type::Record(result.record));
    let fields = graph
        .record_fields(result.record)
        .expect("validated C result record");
    let mut aggregate = "zeroinitializer".to_owned();
    for (position, &field) in fields.iter().enumerate() {
        let observed = if field == result.returned {
            format!("{scalar_type} %c_scalar{case}")
        } else {
            let argument = result
                .lengths
                .iter()
                .find(|length| length.field == field)
                .expect("validated C result field")
                .parameter;
            let value = format!("%c_observed{case}_{argument}");
            writeln!(
                ir,
                "  {value} = load i64, ptr %c_view{case}_{argument}.count"
            )
            .unwrap();
            format!("i64 {value}")
        };
        let next = if position + 1 == fields.len() {
            format!("%r{case}")
        } else {
            format!("%c_aggregate{case}_{position}")
        };
        writeln!(
            ir,
            "  {next} = insertvalue {record_type} {aggregate}, {observed}, {position}"
        )
        .unwrap();
        aggregate = next;
    }
}
