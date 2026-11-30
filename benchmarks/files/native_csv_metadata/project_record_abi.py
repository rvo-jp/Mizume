"""Prototype a Clang-adapted POD result using the already checked SPG function."""
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("graph", type=Path)
parser.add_argument("ir", type=Path)
parser.add_argument("comparison_client", type=Path)
parser.add_argument("out", type=Path)
parser.add_argument("--public-layout", type=Path)
args = parser.parse_args()
graph_path, ir_path, comparison_client, out = args.graph, args.ir, args.comparison_client, args.out
graph = json.loads(graph_path.read_bytes())["nodes"]
analyze, = [
    (identifier, node) for identifier, node in graph.items()
    if node["kind"] == "function" and node["name"] == "analyze_physical_csv_columns"
]
function, declaration = analyze
record = declaration["returns"]["record"]
internal_order = graph[str(record)]["fields"]
declared = {
    identifier: {"id": identifier, "name": graph[str(identifier)]["name"], "ty": graph[str(identifier)]["ty"]}
    for identifier in internal_order
}
layout = (
    json.loads(args.public_layout.read_bytes())
    if args.public_layout is not None
    else {"record": record, "fields": list(declared.values())}
)
members = layout["fields"]
types = {"i32": ("int32_t", "i32"), "size": ("size_t", "i64")}
if (
    layout["record"] != record
    or len({member["id"] for member in members}) != len(members)
    or len({member["name"] for member in members}) != len(members)
    or any(
        declared.get(member["id"]) != member
        or member["ty"] not in types
        or not member["name"].isidentifier()
        or not member["name"].isascii()
        for member in members
    )
):
    parser.error("public layout does not match the record field identities, names, and types")
kind = "%mizume.record." + str(record)
worker = "mizume_csv_columns_result_fields"
out.mkdir(parents=True, exist_ok=True)
(out / "public-layout.json").write_text(json.dumps(layout, indent=2) + "\n")

positions = []
for index, member in enumerate(members):
    _, ir_type = types[member["ty"]]
    source = internal_order.index(member["id"])
    positions += [
        f"  %field{index} = extractvalue {kind} %result, {source}",
        f"  store {ir_type} %field{index}, ptr %field_out{index}",
    ]
extra_arguments = "".join(f", ptr %field_out{index}" for index in range(len(members)))
ir = ir_path.read_text()
assert f"@mizume.fn.{function}(" in ir and f"{kind} = type" in ir
ir += f"""

define hidden void @{worker}(ptr %row, i64 %length, i32 %header, i64 %first, i64 %second{extra_arguments}) {{
entry:
  %source = insertvalue {{ ptr, i64 }} poison, ptr %row, 0
  %view = insertvalue {{ ptr, i64 }} %source, i64 %length, 1
  %result = call {kind} @mizume.fn.{function}({{ ptr, i64 }} %view, i32 %header, i64 %first, i64 %second)
{chr(10).join(positions)}
  ret void
}}
"""
(out / "columns.ll").write_text(ir)

arguments = "const uint8_t *row, size_t length, int32_t header, size_t first, size_t second"
fields = "\n".join(f"    {types[m['ty']][0]} {m['name']};" for m in members)
signature = f"mizume_csv_result mizume_csv_columns_record({arguments})"
(out / "mizume_csv_record.h").write_text(f"""#ifndef MIZUME_CSV_RECORD_H_
#define MIZUME_CSV_RECORD_H_
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {{
#endif

typedef struct mizume_csv_result {{
{fields}
}} mizume_csv_result;

{signature};

#ifdef __cplusplus
}}
#endif
#endif
""")
out_params = "".join(f", {types[m['ty']][0]} *{m['name']}" for m in members)
out_args = "".join(f", &result.{m['name']}" for m in members)
(out / "adapter.c").write_text(f"""#include "mizume_csv_record.h"

__attribute__((visibility("hidden")))
void {worker}({arguments}{out_params});

{signature} {{
    mizume_csv_result result;
    {worker}(row, length, header, first, second{out_args});
    return result;
}}
""")
print("named fields:", ", ".join(m["name"] for m in members))

client = comparison_client.read_text().replace('"mizume_csv.h"', '"mizume_csv_record.h"')
start = client.index("static uint32_t read_le")
end = client.index("    if (start > end", start)
client = (
    client[:start]
    + "static int write_span(const char *row, size_t row_size, size_t start, size_t end) {\n"
    + client[end:]
)
start = client.index("        uint8_t metadata")
end = client.index("            status = 65;", start)
client = client[:start] + """        const mizume_csv_result result = mizume_csv_columns_record(
            (const uint8_t *)line, size, header, first, second);
        if (result.status != 0) {
""" + client[end:]
client = client.replace("read_le(metadata)", "result.columns")
client = client.replace("metadata + 4", "result.first_start, result.first_end")
client = client.replace("metadata + 12", "result.second_start, result.second_end")
(out / "project_record_fields.c").write_text(client)
