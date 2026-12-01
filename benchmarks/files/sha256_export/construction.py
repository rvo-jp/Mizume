"""Construct the single-pass SHA-256 checked file publication component."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from benchmarks.support import GraphEdits, ROOT, call


LIMIT = 1 << 30
HELP = "Usage: sha256-export INPUT OUTPUT EXPECTED_SHA256\n"


def construct(compiler):
    graph = GraphEdits()
    n, i32, b, read = graph.node, graph.integer, graph.binary, graph.read

    def size(value):
        return n("size", value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def field(record, field_id):
        return n("record_get", value=read(record), field=field_id)

    def record_type(name, declarations):
        fields = {name: n("record_field", name=name, ty=ty)
                  for name, ty in declarations.items()}
        record = n("record_type", name=name, fields=list(fields.values()))
        return {"record": record}, fields

    def value(ty, fields):
        return n("record_value", record=ty["record"],
                 fields=[dict(field=key, value=value) for key, value in fields.items()])

    def update(ty, binding, field, expr):
        return n("record_update", record=ty["record"], base=read(binding),
                 fields=[dict(field=field, value=expr)])

    def invoke(function, *args):
        return n("call", function=function, args=list(args))

    def function(name, params, ty, result, *statements):
        return n("function", name=name, params=list(params), returns=ty,
                 body=block(*statements), result=result)

    def flag(v):
        return n("bool", value=v)

    def all_true(expressions):
        lhs, *rest = expressions
        for rhs in rest:
            lhs = b("and", lhs, rhs)
        return lhs

    state, start, absorb, finish, ready, word, report = range(4000, 4007)
    state_type = {"record": state}
    part_type, part = record_type("HexWord", {"value":"i32", "valid":"bool"})
    expected_type, expected_fields = record_type(
        "ExpectedDigest", {f"word{index}":"i32" for index in range(8)})

    text = param("hex", "byte_view")
    begin = param("start", "size")
    offset = param("digit_index", "size")
    accumulator = let("word", "i32", i32(0))
    valid = let("valid", "bool", flag(True))
    table = [-1] * 128
    for alphabet in (b"0123456789abcdef", b"0123456789ABCDEF"):
        for digit, char in enumerate(alphabet):
            table[char] = digit
    char = n("view_byte", view=read(text), index=read(offset))
    digit = let("digit", "i32", n("i32_table", index=char, values=table, default=-1))
    scan = n("for_range", index=offset, start=read(begin), end=b("size_add", read(begin), size(8)),
             body=block(digit, n("set", binding=valid, value=b("and", read(valid), b("less_than", i32(-1), read(digit)))),
                        n("set", binding=accumulator,
                          value=b("add", b("multiply", read(accumulator), i32(16)), read(digit)))))
    decoded = value(part_type, {part["value"]:read(accumulator), part["valid"]:read(valid)})
    decode_word = function("decode_expected_word", [text, begin], part_type, decoded,
                           accumulator, valid, scan)

    supplied = param("expected_hex", "byte_view")
    parsed = n("sum_variant", name="valid_digest", payload=expected_type)
    invalid = n("sum_variant", name="invalid_digest")
    result_sum = n("sum_type", name="DecodedExpectedDigest", variants=[parsed, invalid])
    decoded_words = [
        let(f"decoded{index}", part_type, invoke(decode_word, read(supplied), size(index * 8)))
        for index in range(8)
    ]
    correct_length = b("size_equal", n("view_len", view=read(supplied)), size(64))
    valid_input = all_true([correct_length, *(field(w, part["valid"]) for w in decoded_words)])
    result = value(expected_type, {f:field(w, part["value"])
                                   for f, w in zip(expected_fields.values(), decoded_words)})
    result_type = {"sum": result_sum}
    parsed_result = n("if_value", returns=result_type, condition=valid_input,
                      when_true=n("sum_value", sum=result_sum, variant=parsed, payload=result),
                      when_false=n("sum_value", sum=result_sum, variant=invalid))
    parse = function("parse_expected_digest", [supplied], result_type, parsed_result, *decoded_words)

    actual = param("computed", state_type)
    expected = param("expected", expected_type)
    final = let("final_digest", state_type, invoke(finish, read(actual)))
    comparisons = [
        b("equal", invoke(word, read(final), i32(index)), field(expected, f))
        for index, f in enumerate(expected_fields.values())
    ]
    same = all_true([invoke(ready, read(final)), *comparisons])
    matches = function("digest_matches", [actual, expected], "bool", same, final)

    input_path, output_path = (param(name, "path") for name in ("input", "output"))
    digest = param("expected", expected_type)
    check_type, check = record_type(
        "DigestCopy", {"actual":state_type, "expected":expected_type, "observed": "bool"})
    copy_state = param("copy", check_type)
    chunk = param("block", "byte_view")
    init = value(check_type, {check["actual"]:invoke(start), check["expected"]:read(digest),
                              check["observed"]:flag(True)})
    unseen = let("rejected", check_type, value(check_type, {
        check["actual"]:invoke(start), check["expected"]:read(digest), check["observed"]:flag(False)}))
    step = update(check_type, copy_state, check["actual"],
                  invoke(absorb, field(copy_state, check["actual"]), read(chunk)))
    accept = invoke(matches, field(copy_state, check["actual"]), field(copy_state, check["expected"]))
    status = let("io_status", "i32", i32(0))
    transfer = n("fold_file", path=read(input_path), stdin_max_bytes=LIMIT, initial=init,
                 state=copy_state, block=dict(binding=chunk, width=64), update=step,
                 status=status, max_buffer_bytes=32768,
                 output=dict(path=read(output_path), copy_input=True, max_bytes=LIMIT, accept=accept,
                             rejected_state=unseen))
    transfer = n("discard", value=transfer)
    diagnostic = n("byte_buffer", name="diagnostic")
    message = '{"error":"sha256_mismatch"}\n'
    emit = n("append_text", buffer=diagnostic, text=message)
    print_diagnostic = n("write_stream", buffer=diagnostic, stream="stderr")
    response = let("return_status", "i32", read(status))
    diagnostics = n("if", condition=field(unseen, check["observed"]),
                    then_block=block(diagnostic, emit, print_diagnostic),
                    else_block=block(n("set", binding=response, value=invoke(report, read(status)))))
    entry = function("sha256_export", [input_path, output_path, digest], "i32", read(response),
                     status, unseen, transfer, response, diagnostics)
    n("command_line", entry=entry, help=HELP,
      parsers=[dict(parameter=digest, function=parse, success=parsed)])
    n("requirement", statement="Publish only the verified bytes to the named output.", targets=[entry],
      retained=True, publish_output_on_success=output_path,
      allowed_file_effects=[dict(parameter=input_path,effect="read"),dict(parameter=output_path,effect="write")],
      file_read_limits=[dict(parameter=input_path,max_bytes=LIMIT,scope=scope)
                        for scope in ("per_read","per_invocation")])

    def fixture(title, args, code, setup, expect, error="", content=None, stdout=""):
        streams = dict(stdout=stdout, stderr=error)
        if content is not None:
            streams["stdin"] = list(content)
        n("requirement", statement=title, targets=[entry], retained=True, argv=args,
          exit_code=code, files=dict(setup=setup, expect=expect), streams=streams)

    data = bytes((position * 17 + 91) % 256 for position in range(129))
    digest = sha256(data).hexdigest()
    wrong = sha256(data[:-1]).hexdigest()
    old = "old destination\n"
    fixture("Replace the old destination with the identical verified input.", ["input","out",digest], 0,
            dict(input=list(data), out=old), dict(out=list(data)))
    fixture("Accept upper-case hex and hash a binary stream through EOF.", ["-","out",digest.upper()], 0,
            dict(out=old), dict(out=list(data)), content=data)
    fixture("A verified empty file may be published.", ["input","out",sha256(b"").hexdigest()], 0,
            dict(input=[], out=old), dict(out=[]))
    fixture("The input and destination may be the same name.", ["input","input",digest], 0,
            dict(input=list(data)), dict(input=list(data)))
    fixture("An intact wrong file keeps the previous output.", ["input","out",wrong], 65,
            dict(input=list(data), out=old), dict(out=old), error=message)
    fixture("A digest mismatch creates no destination.", ["-","out",wrong], 65,
            {}, dict(out=None), error=message, content=data)
    fixture("Invalid hex is rejected at the argument boundary.", ["missing","out",digest[:-1]+"g"], 64,
            dict(out=old), dict(out=old), error=HELP)
    fixture("A short digest is rejected at the argument boundary.", ["missing","out",digest[:-1]], 64,
            dict(out=old), dict(out=old), error=HELP)
    fixture("Reject a non-ASCII argument with the expected encoded length.", ["missing","out",digest[:-2]+"é"], 64,
            dict(out=old), dict(out=old), error=HELP)
    fixture("Input open failure leaves the old destination intact.", ["missing","out",digest], 74,
            dict(out=old), dict(out=old), error='{"error":"io_failed"}\n')
    fixture("Help describes the argument order.", ["--help"], 0, {}, {}, stdout=HELP)

    def pinned(name, file, bindings):
        response, result = call(compiler, ROOT / "stdlib" / file, "overview", dict(view="module_pin", module=name))
        assert not response["isError"], result
        return dict(module=name, source=dict(snapshot=file, scope=result["scope"],sha256=result["sha256"]),
                    bindings={identifier:dict(kind=kind, **fields) for identifier, (kind,fields) in bindings.items()})
    hash_names = {
        state: ("return_record", dict(function="sha256_start")),
        start: ("function", dict(name="sha256_start")),
        absorb: ("function", dict(name="sha256_absorb_block")),
        finish: ("function", dict(name="sha256_finish")),
        ready: ("function", dict(name="sha256_ready")),
        word: ("function", dict(name="sha256_word")),
    }
    return dict(format=1, dependencies=[
        pinned("sha256","sha256.spg.json",hash_names),
        pinned("cli_io","io.spg.json",{report:("function", dict(name="report_io_status"))}),
    ], entry=entry, nodes={str(index):op["node"] for index,op in enumerate(graph.requests[1:], 1)})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("component", type=Path)
    args = parser.parse_args()
    specification = construct(args.compiler)
    nodes = specification.pop("nodes")
    header = json.dumps(specification, indent=2)
    rows = ["    " + json.dumps(key) + ": " + json.dumps(node, separators=(",",":"))
            for key,node in nodes.items()]
    args.component.write_text(header[:-2] + ',\n  "nodes": {\n' + ",\n".join(rows) + "\n  }\n}\n")


if __name__ == "__main__":
    main()
