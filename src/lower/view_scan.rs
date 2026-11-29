use super::{FieldLayout, FileFoldCode, Function};
use crate::{
    model::{Graph, Id, MAX_BYTE_RANGES, Node},
    native::affine_fold::view::predicate_ranges,
};
use std::{collections::BTreeMap, fmt::Write};

pub(super) const INTRINSIC: &str = "declare i8 @llvm.vector.reduce.umin.v16i8(<16 x i8>)\n";

pub(super) fn emit_where(
    graph: &Graph,
    fields: &BTreeMap<Id, FieldLayout>,
    id: Id,
    node: &Node,
    module: &mut String,
) -> bool {
    let Node::ViewFindWhere {
        byte, predicate, ..
    } = *node
    else {
        unreachable!("only byte predicates are emitted here");
    };
    if let Some(ranges) = predicate_ranges(graph, byte, predicate)
        && ranges.len() <= MAX_BYTE_RANGES
    {
        let body = match ranges.as_slice() {
            [] => "  ret i64 %len",
            [[0, 255]] => {
                "  %inside = icmp ult i64 %start, %len\n  %first = select i1 %inside, i64 %start, i64 %len\n  ret i64 %first"
            }
            _ => {
                emit(id, &ranges, module);
                return true;
            }
        };
        writeln!(
            module,
            "define internal i64 @mizume.view_find.{id}({{ ptr, i64 }} %view, i64 %start) {{\n  %len = extractvalue {{ ptr, i64 }} %view, 1\n{body}\n}}"
        )
        .unwrap();
        return false;
    }
    let mut code = Function::new(graph, fields, None, FileFoldCode::default());
    let matches = code.expression(predicate);
    module.push_str(&code.constants);
    writeln!(
        module,
        r#"define internal i64 @mizume.view_find.{id}({{ ptr, i64 }} %view, i64 %start) {{
entry:
  %len = extractvalue {{ ptr, i64 }} %view, 1
  %data = extractvalue {{ ptr, i64 }} %view, 0
  br label %test
test:
  %position = phi i64 [ %start, %entry ], [ %next, %continue ]
  %inside = icmp ult i64 %position, %len
  br i1 %inside, label %step, label %absent
step:
  %address = getelementptr inbounds i8, ptr %data, i64 %position
  %octet = load i8, ptr %address, align 1
  %param_{byte} = zext i8 %octet to i32
{body}  br i1 {matches}, label %present, label %continue
present:
  ret i64 %position
continue:
  %next = add nuw i64 %position, 1
  br label %test
absent:
  ret i64 %len
}}"#,
        body = code.body,
    )
    .unwrap();
    false
}

pub(super) fn emit(id: Id, ranges: &[[u8; 2]], module: &mut String) {
    writeln!(
        module,
        r#"define internal i64 @mizume.view_find.{id}({{ ptr, i64 }} %view, i64 %start) {{
entry:
  %len = extractvalue {{ ptr, i64 }} %view, 1
  %data = extractvalue {{ ptr, i64 }} %view, 0
  %inside = icmp ult i64 %start, %len
  br i1 %inside, label %vector_test, label %absent
vector_test:
  %i = phi i64 [ %start, %entry ], [ %vector_next, %vector_continue ]
  %remaining = sub i64 %len, %i
  %whole_vector = icmp uge i64 %remaining, 16
  br i1 %whole_vector, label %vector_load, label %tail_test
vector_load:
  %vector_ptr = getelementptr inbounds i8, ptr %data, i64 %i
  %vector = load <16 x i8>, ptr %vector_ptr, align 1"#
    )
    .unwrap();
    let predicate = match_bytes(module, "vector", ranges, true);
    writeln!(
        module,
        r#"  %offsets = select <16 x i1> {predicate}, <16 x i8> <i8 0, i8 1, i8 2, i8 3, i8 4, i8 5, i8 6, i8 7, i8 8, i8 9, i8 10, i8 11, i8 12, i8 13, i8 14, i8 15>, <16 x i8> <i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16, i8 16>
  %first_offset = call i8 @llvm.vector.reduce.umin.v16i8(<16 x i8> %offsets)
  %vector_hit = icmp ult i8 %first_offset, 16
  br i1 %vector_hit, label %present_vector, label %vector_continue
present_vector:
  %widened = zext i8 %first_offset to i64
  %hit = add nuw i64 %i, %widened
  ret i64 %hit
vector_continue:
  %vector_next = add nuw i64 %i, 16
  br label %vector_test
tail_test:
  %j = phi i64 [ %i, %vector_test ], [ %tail_next, %tail_continue ]
  %more = icmp ult i64 %j, %len
  br i1 %more, label %tail_load, label %absent
tail_load:
  %tail_ptr = getelementptr inbounds i8, ptr %data, i64 %j
  %tail = load i8, ptr %tail_ptr, align 1"#
    )
    .unwrap();
    let predicate = match_bytes(module, "tail", ranges, false);
    writeln!(
        module,
        r#"  br i1 {predicate}, label %present_tail, label %tail_continue
tail_continue:
  %tail_next = add nuw i64 %j, 1
  br label %tail_test
present_tail:
  ret i64 %j
absent:
  ret i64 %len
}}"#
    )
    .unwrap();
}

fn match_bytes(ir: &mut String, value: &str, ranges: &[[u8; 2]], vector: bool) -> String {
    let (ty, bool_ty) = if vector {
        ("<16 x i8>", "<16 x i1>")
    } else {
        ("i8", "i1")
    };
    let literal = |byte| {
        if vector {
            let lane = format!("i8 {byte}");
            format!("<{}>", [lane.as_str(); 16].join(", "))
        } else {
            format!("{byte}")
        }
    };
    let mut predicate = String::new();
    for (index, &[first, last]) in ranges.iter().enumerate() {
        let result = format!("%{value}_matches_{index}");
        let (op, compared, bound) = if first == last {
            ("eq", format!("%{value}"), first)
        } else if first == 0 {
            ("ule", format!("%{value}"), last)
        } else if last == 255 {
            ("uge", format!("%{value}"), first)
        } else {
            let shifted = format!("%{value}_shifted_{index}");
            writeln!(ir, "  {shifted} = sub {ty} %{value}, {}", literal(first)).unwrap();
            ("ule", shifted, last - first)
        };
        writeln!(
            ir,
            "  {result} = icmp {op} {ty} {compared}, {}",
            literal(bound)
        )
        .unwrap();
        if predicate.is_empty() {
            predicate = result;
        } else {
            let union = format!("%{value}_union_{index}");
            writeln!(ir, "  {union} = or {bool_ty} {predicate}, {result}").unwrap();
            predicate = union;
        }
    }
    predicate
}
