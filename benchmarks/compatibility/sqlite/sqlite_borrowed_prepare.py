"""Exercise a borrowed SQLite statement acquisition against source controls."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from unittest.mock import patch

from benchmarks.compatibility.sqlite.sqlite_prepare_scope import NEW, checkout, compiler_args
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, exported_symbols, library_name
from benchmarks.recovery.literal_repair_replay import call


FIXTURE = Path(__file__).with_name("sqlite_borrowed_prepare_fixture.c").resolve()
SIGNATURE = dict(params=["i32"], returns="i32")


class Role(NamedTuple):
    reused: bool
    executions: int

    @property
    def flags(self):
        return int(self.reused)

    @property
    def expected(self):
        return self.executions * (42 if self.reused else 142)


ROLES = dict(prepare_once=Role(False, 1), prepare_reused=Role(True, 2))
EXPECTED = {name: [-7, role.expected] for name, role in ROLES.items()}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def prepare(root, archives):
    upstream = checkout(archives, root / NEW, NEW)
    objects = []
    for source in (upstream, FIXTURE):
        output = root / f"{source.stem}.o"
        command([*compiler_args(), "-O2", "-fPIC", "-fvisibility=hidden", "-I", upstream.parent,
                 "-c", source, "-o", output], root)
        objects.append(output)
    archive = root / "sqlite.a"
    command(["ar", "rcs", archive, *objects], root)
    pinned = archive.with_name(f"{digest(archive)}.a")
    archive.rename(pinned)
    return pinned


def attach_role(edits, role, name, database, statement, probe, slots):
    available, = edits.parameters(["available"])
    result, child_status, owner_status, remaining = (
        edits.node("let", name=label, ty="i32", value=edits.integer(initial))
        for label, initial in (("result", -7), ("finalize_status", 0), ("close_status", 0), ("remaining", 0))
    )
    outer = edits.node("with_c_resource", resource=database, args=[edits.read(available)], body=0,
                       on_unavailable=0, release_result=owner_status)
    flags = edits.integer(role.flags)
    child = edits.node("with_c_resource", resource=statement, acquire_scope=outer, args=[flags],
                       release_result=child_status, body=0, on_unavailable=0)
    results = [edits.node("unsafe_c_call", scope=child, args=[], **{"import": probe})
               for _ in range(role.executions)]
    total = results[0]
    for current in results[1:]:
        total = edits.binary("add", total, current)
    success = edits.node("block", statements=[edits.node("set", binding=result, value=total)])
    unavailable = edits.node("block", statements=[edits.node("set", binding=result, value=edits.integer(-8))])
    edits.requests[child]["node"].update(body=success, on_unavailable=unavailable)
    filled = edits.node("set", binding=remaining,
                        value=edits.node("unsafe_c_call", scope=outer, args=[], **{"import": slots}))
    outer_body = edits.node("block", statements=[child, filled])
    empty = edits.node("block", statements=[])
    edits.requests[outer]["node"].update(body=outer_body, on_unavailable=empty)
    error = edits.binary("add", edits.read(child_status), edits.binary("add", edits.read(owner_status),
                                                                        edits.read(remaining)))
    output = edits.binary("add", edits.read(result), edits.binary("multiply", error, edits.integer(1000)))
    function = edits.node("function", name=name, params=[available], returns="i32", result=output,
                          body=edits.node("block", statements=[result, child_status, owner_status, remaining, outer]))
    export = edits.node("c_export", symbol=name, function=function, signature=SIGNATURE)
    for available, expected in ((0, -7), (1, role.expected)):
        edits.node("requirement", targets=[export], statement="Preserve this preparation policy",
                   retained=True, inputs=[available], expected_result=expected)
    return function, outer, child, flags


def graph_for(binary, graph, archive):
    edits = GraphEdits()
    dependency = edits.node("native_archive", name="SQLite", sha256=archive.stem)
    pin = dict(dependency=dependency)
    database = edits.node("c_resource", c_tag="sqlite3", acquire="fixture_open_database", acquire_params=["i32"],
                          release="sqlite3_close", release_returns="i32", require_release_result=True, archive=pin)
    statement = edits.node("c_resource", c_tag="sqlite3_stmt", acquire="fixture_prepare_statement",
                           acquire_params=["u32"], acquire_borrow=dict(resource=database, argument=1),
                           release="sqlite3_finalize", release_returns="i32", require_release_result=True, archive=pin)
    probe = edits.node("c_import", symbol="fixture_step_statement", signature=dict(params=[], returns="i32"),
                       borrow=dict(resource=statement, argument=0))
    slots = edits.node("c_import", symbol="fixture_occupied_slots", signature=dict(params=[], returns="i32"),
                       borrow=dict(resource=database, argument=0))
    roles = {name: attach_role(edits, role, name, database, statement, probe, slots) for name, role in ROLES.items()}
    functions = [value[0] for value in roles.values()]
    edits.node("module", name="SQLite", functions=functions, exports=functions)
    edits.commit(binary, graph)
    return roles, database, statement


def published_values(library, symbols=tuple(ROLES), inputs=(0, 1)):
    assert exported_symbols(library) == set(symbols)
    image = ctypes.CDLL(str(library))
    values = {}
    for name in symbols:
        entry = getattr(image, name)
        entry.argtypes = (ctypes.c_int32,)
        entry.restype = ctypes.c_int32
        values[name] = [entry(value) for value in inputs]
    return values


def test_mizume(root, binary, archive, *, check_api_view=False):
    root.mkdir()
    graph = root / "sqlite.spg.json"
    roles, database, statement = graph_for(binary, graph, archive)
    command(["git", "init", "--quiet"], root)
    approved = checkpoint(graph, "Approve both statement preparation roles")
    prior = graph.read_bytes()
    nodes = json.loads(prior)["nodes"]
    if check_api_view:
        reply, api = call(binary, graph, "overview", dict(view="public_c_api", module="SQLite"))
        assert not reply["isError"] and api["revision"] == 1, api
        assert {entry["symbol"] for entry in api["exports"]} == set(roles), api
        for entry in api["exports"]:
            name = entry["symbol"]
            assert entry["function"] == roles[name][0] and entry["signature"] == SIGNATURE, entry
            example, = entry["requirements"]
            backed_by = nodes[str(example["id"])]
            assert example["occurrences"] == 2 and example["evidence"] == "saved_example", entry
            assert backed_by["targets"] == [entry["id"]] and backed_by["retained"], backed_by
        for input_value, expected_result, statuses in (
            (1, 84, {"prepare_once": "differs", "prepare_reused": "matches"}),
            (0, -7, {name: "matches" for name in roles}),
            (2, 84, {name: "unrecorded" for name in roles}),
        ):
            reply, comparison = call(binary, graph, "overview", dict(
                view="public_c_api", module="SQLite",
                case=dict(inputs=[input_value], expected_result=expected_result),
            ))
            assert not reply["isError"] and comparison["revision"] == api["revision"], comparison
            assert {row["symbol"]: row["saved_example"]["status"]
                    for row in comparison["exports"]} == statuses, comparison
    child = roles["prepare_once"][2]
    wrong_parent = roles["prepare_reused"][1]

    for target, source, kind in (
        (database, statement, "acquire_borrow"),
        (roles["prepare_once"][1], child, "acquire_scope"),
    ):
        reply, result = call(binary, graph, "nodes", dict(incoming_to=target))
        assert not reply["isError"] and dict(id=source, kind=kind) in result["incoming"]["sources"], result
    header = root / "generated.h"
    crosscheck = root / "check.c"
    crosscheck.write_text('#include "sqlite_borrowed_prepare_fixture.h"\n#include "generated.h"\n')
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archive.parent)}):
        reply, result = call(binary, graph, "build", dict(artifact="c_import_header", output=header.name))
        assert not reply["isError"], result
        command(["clang", "-fsyntax-only", "-Wall", "-Werror", "-I", FIXTURE.parent,
                 "-I", archive.parent / NEW, crosscheck], root)
        diagnostics = {}
        for label, position, replacement, expected in (
            ("missing_scope", child, dict(nodes[str(child)], acquire_scope=None), "invalid_c_resource_scope"),
            ("other_function", child, dict(nodes[str(child)], acquire_scope=wrong_parent), "invalid_c_resource_scope"),
            ("self_scope", child, dict(nodes[str(child)], acquire_scope=child), "invalid_c_resource_scope"),
            ("invalid_position", statement, dict(nodes[str(statement)], acquire_borrow=dict(
                nodes[str(statement)]["acquire_borrow"], argument=2,
            )), "invalid_c_acquire_borrow"),
        ):
            reply, result = call(binary, graph, "apply", dict(
                revision=1, edits=[dict(op="replace", id=position, node=replacement)]))
            assert reply["isError"] and graph.read_bytes() == prior, result
            assert expected in [issue["code"] for issue in result["diagnostics"]], result
            diagnostics[label] = expected

        output = library_name("candidate")
        failure = dict(revision=1, artifact="dylib", output=output, preserve_from=approved, edits=[
            dict(op="replace", id=roles["prepare_once"][3], node=dict(kind="i32", value=1)),
        ])
        reply, result = call(binary, graph, "deliver", failure)
        assert reply["isError"] and graph.read_bytes() == prior and not (root / output).exists(), result
        diagnostics["persistent_applied_to_short"] = [issue["code"] for issue in result["diagnostics"]]

        reply, result = call(binary, graph, "deliver", dict(failure, edits=[], receipt="summary"))
        assert not reply["isError"] and result["artifact"]["status"] == "published", result
        assert result["verified_requirements_count"] == 4 and graph.read_bytes() == prior
        values = published_values(root / output)
        assert values == EXPECTED, values
        return dict(values=values, checked=result["verified_requirements_count"], diagnostics=diagnostics)


CPP = r'''
#include <memory>
#include "sqlite_borrowed_prepare_fixture.h"

template<uint32_t flags, int executions>
int32_t run(int32_t available) {
    std::unique_ptr<sqlite3, decltype(&sqlite3_close)> database(fixture_open_database(available), sqlite3_close);
    if (!database) return -7;
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> stmt(
        fixture_prepare_statement(flags, database.get()), sqlite3_finalize);
    int32_t total = -8, finalized = 0;
    if (stmt) {
        total = 0;
        for (int i = 0; i < executions; ++i) total += fixture_step_statement(stmt.get());
        finalized = sqlite3_finalize(stmt.release());
    }
    int remaining = fixture_occupied_slots(database.get());
    int closed = sqlite3_close(database.release());
    return total + 1000 * (finalized + remaining + closed);
}
'''

RUST = r'''
use core::{ffi::c_void, ptr::NonNull};

unsafe extern "C" {
    fn fixture_open_database(available: i32) -> *mut c_void;
    fn fixture_prepare_statement(flags: u32, database: *mut c_void) -> *mut c_void;
    fn fixture_step_statement(statement: *mut c_void) -> i32;
    fn fixture_occupied_slots(database: *mut c_void) -> i32;
    fn sqlite3_close(database: *mut c_void) -> i32;
    fn sqlite3_finalize(statement: *mut c_void) -> i32;
}
struct Connection(NonNull<c_void>);
struct Statement<'db> { raw: NonNull<c_void>, _parent: &'db Connection }

impl Drop for Connection {
    fn drop(&mut self) { assert_eq!(unsafe { sqlite3_close(self.0.as_ptr()) }, 0); }
}
impl Drop for Statement<'_> {
    fn drop(&mut self) { assert_eq!(unsafe { sqlite3_finalize(self.raw.as_ptr()) }, 0); }
}
impl Connection {
    fn prepare(&self, flags: u32) -> Option<Statement<'_>> {
        NonNull::new(unsafe { fixture_prepare_statement(flags, self.0.as_ptr()) })
            .map(|raw| Statement { raw, _parent: self })
    }
}
fn run<const FLAGS: u32, const EXECUTIONS: usize>(available: i32) -> i32 {
    let Some(raw) = NonNull::new(unsafe { fixture_open_database(available) }) else { return -7; };
    let database = Connection(raw);
    let mut total = -8;
    if let Some(statement) = database.prepare(FLAGS) {
        total = (0..EXECUTIONS).map(|_| unsafe { fixture_step_statement(statement.raw.as_ptr()) }).sum();
    }
    let remaining = unsafe { fixture_occupied_slots(database.0.as_ptr()) };
    total + 1000 * remaining
}
'''


def controls(root, archive):
    out = {}
    for arm in ("cpp", "rust"):
        directory = root / arm
        directory.mkdir()
        normal = build_control(directory, archive, arm, faulty=False)
        corrupted = build_control(directory, archive, arm, faulty=True)
        assert normal == EXPECTED, normal
        mismatches = sorted(name for name in EXPECTED if corrupted[name] != EXPECTED[name])
        assert mismatches == ["prepare_once"] and corrupted["prepare_once"] == [-7, 42], corrupted
        out[arm] = dict(values=normal, policy_mismatches=mismatches, mutated_values=corrupted)
    assert out["cpp"] == out["rust"]
    return out


def build_control(directory, archive, arm, *, faulty, aliases=(), inputs=(0, 1)):
    aliases = tuple(aliases)
    stem = "faulty" if faulty else "roles"
    extension = "cpp" if arm == "cpp" else "rs"
    source = directory / f"{stem}.{extension}"
    image = directory / library_name(stem)
    wrappers = []
    for name, role in ROLES.items():
        requested_flags = 1 if faulty and name == "prepare_once" else role.flags
        if arm == "cpp":
            wrapper = f'''extern "C" __attribute__((visibility("default"))) int32_t {name}(int32_t available) {{
    return run<{requested_flags}, {role.executions}>(available);
}}'''
        else:
            wrapper = f'''#[unsafe(no_mangle)]
pub extern "C" fn {name}(available: i32) -> i32 {{
    run::<{requested_flags}, {role.executions}>(available)
}}'''
        wrappers.append(wrapper)
    for name, target in aliases:
        if arm == "cpp":
            wrapper = f'''extern "C" __attribute__((visibility("default"))) int32_t {name}(int32_t available) {{
    return {target}(available);
}}'''
        else:
            wrapper = f'''#[unsafe(no_mangle)]
pub extern "C" fn {name}(available: i32) -> i32 {{
    {target}(available)
}}'''
        wrappers.append(wrapper)
    source.write_text((CPP if arm == "cpp" else RUST) + "\n".join(wrappers) + "\n")
    if arm == "cpp":
        flags = ["clang++", "-std=c++20", "-O2", "-fvisibility=hidden", *SHARED_COMPILER_OPTIONS,
                 "-I", FIXTURE.parent, "-I", archive.parent / NEW, source, archive]
        if LINUX:
            flags.extend(("-lm", "-pthread"))
    else:
        flags = ["rustc", "--edition=2024", "-O", "--crate-type=cdylib", source, "-C", f"link-arg={archive}"]
        if LINUX:
            flags.extend(("-C", "link-arg=-lm", "-C", "link-arg=-pthread"))
    command([*flags, "-o", image], directory)
    return published_values(image, [*ROLES, *(name for name, _ in aliases)], inputs)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--check-api-view", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-borrowed-") as temporary:
        root = Path(temporary).resolve()
        archive = prepare(root, args.archives.resolve())
        mizume = test_mizume(root / "mizume", args.binary.resolve(), archive,
                             check_api_view=args.check_api_view)
        conventional = controls(root, archive)
        assert mizume["values"] == conventional["cpp"]["values"]
        print(json.dumps(dict(sqlite=NEW, mizume=mizume, source_controls=conventional), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
