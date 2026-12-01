"""Build a standalone inventory CLI over a checked Parquet footer."""

from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.files.parquet_row_groups.compact import (
    BAD_CURSOR, I32, I64, LIST, MAX_DEPTH, STOP, STRUCT, Edits,
    collection_header, field_header, skip_value, uleb_dependency, valid_cursor, varint,
)
from benchmarks.support import ROOT, call

MAX_GROUPS = 32768
SIGN_LIMIT = (1 << 63) - 1
META_ERROR = '{"error":"invalid_parquet_metadata"}\n'


class Inventory:
    def __init__(self, e):
        self.e = e
        self.unsigned = varint(e)
        self.field = field_header(e, self.unsigned)
        self.collection = collection_header(e, self.unsigned)
        self.skip = skip_value(e, self.unsigned, self.field, self.collection)

    def scan(self, data, cursor, mask, members, *, forbidden=()):
        """Use the wire cursor and masks for seen projected fields."""
        e = self.e
        b, r, z, i = e.binary, e.read, e.size, e.integer
        field_head, field_type, fields = self.field
        inside = e.local("inside", "bool", e.boolean(True))
        last_id = e.local("last_field", "i32", i(0))
        found = e.local("wire_field", {"record": field_type},
                        e.call(field_head, data(), r(cursor), r(last_id)))
        kind = e.local("wire_type", "i32", e.get(r(found), fields["kind"]))

        def reject():
            return e.put(cursor, z(BAD_CURSOR))

        choices = []
        for index, (identifier, (wire_type, handle)) in enumerate(members.items()):
            bit = 1 << index
            fresh = b("equal", b("bit_and", r(mask), i(bit)), i(0))
            choices.append((
                b("equal", r(last_id), i(identifier)),
                [e.when(e.both(fresh, b("equal", r(kind), i(wire_type))),
                        [e.put(mask, b("bit_xor", r(mask), i(bit))), *handle()], [reject()])],
            ))
        choices.extend((b("equal", r(last_id), i(identifier)), [reject()]) for identifier in forbidden)
        unknown = e.put(cursor, e.call(self.skip, data(), r(cursor), r(kind),
                                       i(MAX_DEPTH), e.boolean(True)))
        read_member = [
            kind, e.put(last_id, e.get(r(found), fields["identifier"])),
            e.when(b("equal", r(kind), i(STOP)), [e.put(inside, e.boolean(False))],
                   e.choose(choices, [unknown])),
        ]
        condition = e.both(r(inside), valid_cursor(e, r(cursor)))
        return [inside, last_id, e.repeat(condition, found, e.put(cursor, e.get(r(found), fields["cursor"])),
                                          e.when(valid_cursor(e, r(cursor)), read_member))]

    def integer(self, data, cursor, output, *, version=False):
        """The projected integers are nonnegative. Raw versions 1 and 2 are defined."""
        e = self.e
        b, r, z, i = e.binary, e.read, e.size, e.integer
        decode, var_type, fields = self.unsigned
        encoded = e.local("integer", {"record": var_type}, e.call(decode, data(), r(cursor)))
        word = e.local("unsigned", "size", e.get(r(encoded), fields["word"]))
        even = b("equal", b("bit_and", e.narrow(r(word)), i(1)), i(0))
        guard = [valid_cursor(e, e.get(r(encoded), fields["cursor"])), even]
        if version:
            guard.append(e.either(b("size_equal", r(word), z(2)), b("size_equal", r(word), z(4))))
        return [encoded, word, e.when(e.both(*guard), [
            e.put(output, b("size_shift_right", r(word), z(1))),
            e.put(cursor, e.get(r(encoded), fields["cursor"])),
        ], [e.put(cursor, z(BAD_CURSOR))])]

    def structures(self, data, cursor, accept, *, nonempty=False):
        """Look at list shape before skipping or interpreting its elements."""
        e = self.e
        b, r, z, i = e.binary, e.read, e.size, e.integer
        coll, coll_type, fields = self.collection
        header = e.local("structures", {"record": coll_type}, e.call(coll, data(), r(cursor)))
        count = e.local("total_items", "size", e.get(r(header), fields["count"]))
        kind = b("equal", e.get(r(header), fields["kind"]), i(STRUCT))
        shape = [kind, valid_cursor(e, e.get(r(header), fields["cursor"]))]
        if nonempty:
            shape.append(b("size_less_than", z(0), r(count)))
        return [header, count, e.when(e.both(*shape),
                                      accept(count, lambda: e.get(r(header), fields["cursor"])),
                                      [e.put(cursor, z(BAD_CURSOR))])]

    def skip_structures(self, data, cursor, *, nonempty=False):
        e = self.e
        return self.structures(data, cursor, lambda *_: [
            e.put(cursor, e.call(self.skip, data(), e.read(cursor), e.integer(LIST),
                                 e.integer(MAX_DEPTH), e.boolean(True))),
        ], nonempty=nonempty)

    def group(self):
        e = self.e
        b, r, z, i = e.binary, e.read, e.size, e.integer
        data, start = e.parameter("data", "byte_view"), e.parameter("start", "size")
        view = lambda: r(data)
        cursor = e.local("cursor", "size", r(start))
        seen = e.local("seen_fields", "i32", i(0))
        rows = e.local("rows", "size", z(0))
        uncompressed = e.local("uncompressed", "size", z(0))
        compressed = e.local("compressed", "size", z(0))
        record, fields = e.record("ParquetRowGroup", cursor="size", rows="size", uncompressed="size",
                                 compressed="size", has_compressed="bool")
        scan = self.scan(view, cursor, seen, {
            1: (LIST, lambda: self.skip_structures(view, cursor)),
            2: (I64, lambda: self.integer(view, cursor, uncompressed)),
            3: (I64, lambda: self.integer(view, cursor, rows)),
            6: (I64, lambda: self.integer(view, cursor, compressed)),
        })
        required = b("equal", b("bit_and", r(seen), i(7)), i(7))
        output = e.value(record, fields, cursor=r(cursor), rows=r(rows), uncompressed=r(uncompressed),
                         compressed=r(compressed), has_compressed=b("equal", b("bit_and", r(seen), i(8)), i(8)))
        function = e.function("read_parquet_row_group", [data, start], {"record": record}, [
            cursor, seen, rows, uncompressed, compressed, *scan,
            e.when(required, [], [e.put(cursor, z(BAD_CURSOR))]),
        ], output)
        return function, record, fields

    def report(self, *, group_count, output, data, attempted, status):
        e = self.e
        b, r, z, i, n = e.binary, e.read, e.size, e.integer, e.node
        group, group_type, fields = self.group()
        cursor = e.local("cursor", "size", z(0))
        seen = e.local("seen_fields", "i32", i(0))
        version = e.local("version", "size", z(0))
        total = e.local("declared_rows", "size", z(0))
        grouped = e.local("grouped_rows", "size", z(0))
        report = n("byte_buffer", name="inventory")

        def append(entries):
            return n("append_json_line", buffer=report, fields=entries)

        def rows(count, first):
            index = e.local("group_index", "size", z(0))
            parsed = e.local("row_group", {"record": group_type}, e.call(group, data(), r(cursor)))
            size = e.local("group_rows", "size", e.get(r(parsed), fields["rows"]))
            fits = e.size_at_most(r(size), b("size_subtract", z(SIGN_LIMIT), r(grouped)))
            item = append([
                dict(name="group", value=r(index)),
                dict(name="rows", value=r(size)),
                dict(name="uncompressed_bytes", value=e.get(r(parsed), fields["uncompressed"])),
                dict(name="compressed_bytes", value=e.get(r(parsed), fields["compressed"]),
                     when=e.get(r(parsed), fields["has_compressed"])),
            ])
            selected = e.when(e.both(valid_cursor(e, r(cursor)), fits), [
                item, e.put(grouped, b("size_add", r(grouped), r(size))),
            ], [e.put(cursor, z(BAD_CURSOR))])
            loop = e.repeat(e.both(valid_cursor(e, r(cursor)), b("size_less_than", r(index), r(count))),
                            parsed, size, e.put(cursor, e.get(r(parsed), fields["cursor"])),
                            selected, e.put(index, b("size_add", r(index), z(1))))
            return [
                e.when(e.size_at_most(r(count), z(MAX_GROUPS)), [
                    index, e.put(cursor, first()), e.put(group_count, r(count)), loop,
                ], [e.put(cursor, z(BAD_CURSOR))]),
            ]

        scan = self.scan(data, cursor, seen, {
            1: (I32, lambda: self.integer(data, cursor, version, version=True)),
            2: (LIST, lambda: self.skip_structures(data, cursor, nonempty=True)),
            3: (I64, lambda: self.integer(data, cursor, total)),
            4: (LIST, lambda: self.structures(data, cursor, rows)),
        }, forbidden=(8, 9))
        complete = e.both(b("equal", r(seen), i(15)),
                          b("size_equal", r(cursor), e.length(data())),
                          b("size_equal", r(total), r(grouped)))
        tail = append([dict(name="version", value=r(version)), dict(name="rows", value=r(total)),
                       dict(name="groups", value=r(group_count))])
        save = e.when(complete, [tail, n("save_bytes", buffer=report, path=e.read(output)), e.put(status, i(0))])
        return [e.put(attempted, e.boolean(True)), cursor, seen, version, total, grouped, report, *scan, save]


def envelope(metadata):
    return b"PAR1"+metadata+len(metadata).to_bytes(4,"little")+b"PAR1"


def build(compiler, work):
    work.mkdir(parents=True)
    graph = work/"row-groups.spg.json"
    original = json.loads((ROOT/"apps/parquet-footer/footer.component.json").read_text())
    nodes = {int(key): value for key, value in original["nodes"].items()}
    # Fork the existing envelope in the same construction transaction. IDs are of
    # this checked-in base component rather than of an independently stored program.
    e = Edits()
    for identifier, node in sorted(nodes.items()):
        if identifier in (84, 85):
            node = dict(node, retained=False)
        inserted = e.node(**node)
        assert inserted == identifier
    for identifier in (50, 51, 52, 53, 84, 85):
        e.requests.append(dict(op="remove", id=identifier))
    assert nodes[49]["name"] == "metadata" and nodes[55]["statements"] == [49,51,53]
    assert nodes[79]["statements"] == [4,7,78] and nodes[76]["statements"] == [70,71,72]
    attempted = e.local("metadata_reached", "bool", e.boolean(False))
    groups = e.local("group_count", "size", e.size(0))
    data = lambda: e.node("buffer_view", buffer=49)
    inspection = Inventory(e).report(group_count=groups, output=2, data=data, attempted=attempted, status=4)
    e.replace(55, kind="block", statements=[49, groups, *inspection])
    e.replace(79, kind="block", statements=[4, attempted, 7, 78])
    diagnostic = e.when(e.read(attempted), [e.node("append_text", buffer=70, text=META_ERROR)], [71])
    e.replace(76, kind="block", statements=[70, diagnostic, 72])
    e.replace(81, **dict(nodes[81], name="publish_row_group_inventory"))
    e.replace(82, **dict(nodes[82], help="Usage: parquet-row-groups INPUT OUTPUT\n"))

    def example(statement, metadata, output, code=0, stderr=""):
        source = list(envelope(bytes(metadata)))
        e.node("requirement", statement=statement, targets=[original["entry"]], retained=True,
               argv=["input","output"], exit_code=code, streams=dict(stdout="",stderr=stderr),
               files=dict(setup=dict(input=source,output="old"),
                          expect=dict(input=source,output=output)))

    base = [0x15,4,0x19,0x1c,0,0x16,6,0x19,0x1c,
            0x19,0x0c,0x16,60,0x16,6,0,0]
    expect = ('{"group":0,"rows":3,"uncompressed_bytes":30,"compressed_bytes":null}\n'
              '{"version":2,"rows":3,"groups":1}\n')
    example("Inspect one row group and preserve absence of an optional field.", base, expect)
    example("Reject missing root stop before publication.", base[:-1], "old", 65, META_ERROR)
    example("Reject a mismatch between file and row-group counts.",
            [*base[:6], 8, *base[7:]], "old", 65, META_ERROR)
    e.requests.append(dict(op="set_entry", entry=original["entry"]))
    component = work/"inventory.component.json"
    component.write_text(json.dumps(e.component(dependencies=[uleb_dependency()]),separators=(",",":"))+"\n")
    (work/"numeric.spg.json").write_bytes((ROOT/"stdlib/numeric.spg.json").read_bytes())
    reply, outcome = call(compiler, graph, "deliver", dict(
        revision=0, edits=[dict(op="assemble_component", component=component.name)],
        output="parquet-row-groups", receipt="summary"))
    if reply["isError"]:
        raise ValueError(outcome)
    return outcome


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.compiler.resolve(), args.work.resolve()), indent=2))
