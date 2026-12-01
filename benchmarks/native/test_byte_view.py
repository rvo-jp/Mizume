"""Round-trip borrowed bytes across the real C ABI, including full-width indices."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import GraphEdits, call, regression_binary, run, submit
from benchmarks.native.native_format import DYNAMIC_RPATH, MMAP_OPTIONS, library_name


class ByteViewTests(unittest.TestCase):
    binary = regression_binary()

    def test_size_shift_right_is_unsigned_and_masks_the_full_width(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / ARTIFACTS["mizume"]
            e = GraphEdits()
            value, width = [e.node("parameter", name=name, ty="size") for name in ("value", "width")]
            shifted = e.binary("size_shift_right", e.read(value), e.read(width))
            function = e.node("function", name="shift", params=[value, width], returns="size",
                              body=e.node("block", statements=[]), result=shifted)
            e.node("module", name="sizes", functions=[function], exports=[function])
            word = 2**64 - 1
            for shift in (0, 1, 63, 64, 65, word):
                e.node("requirement", statement="Shift a full width size", targets=[function], retained=True,
                       inputs=[{"size": str(word)}, {"size": str(shift)}],
                       expected_result={"size": str(word >> (shift & 63))})
            e.commit(self.binary, graph)
            reply, report = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], report)
            self.assertEqual(report["native_checks"], 6)

    def test_view_equal_compares_lengths_and_bytes_in_a_native_output_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / ARTIFACTS["mizume"]
            e = GraphEdits()
            left = e.node("parameter", name="left", ty="byte_view")
            right = e.node("parameter", name="right", ty="byte_view")
            output = e.node("parameter", name="unused_output", ty="byte_output")
            equal = e.node("view_equal", left=e.read(left), right=e.read(right))
            function = e.node("function", name="equal_bytes", params=[left, right, output],
                              returns="bool", body=e.node("block", statements=[]), result=equal)
            range_left = e.node("parameter", name="left", ty="byte_view")
            range_right = e.node("parameter", name="right", ty="byte_view")
            left_at, right_at, length = [e.node("parameter", name=name, ty="size")
                                          for name in ("left_at", "right_at", "length")]
            range_equal = e.node("view_equal", left=e.read(range_left), right=e.read(range_right),
                                 range=dict(left_offset=e.read(left_at), right_offset=e.read(right_at),
                                            length=e.read(length)))
            ranged = e.node("function", name="equal_ranges", params=[range_left, range_right, left_at, right_at, length],
                            returns="bool", body=e.node("block", statements=[]), result=range_equal)
            functions = [function, ranged]
            e.node("module", name="bytes", functions=functions, exports=functions)
            for a, b, wanted in [
                ([], [], True), ([0], [], False), ([0, 255], [0, 255], True),
                ([0, 255], [0, 0], False), ([0], [0, 0], False),
            ]:
                e.node("requirement", statement="Compare bytes while keeping the output fixture",
                       targets=[function], retained=True, expected_result=wanted,
                       inputs=[a, b, {"output": {"initial": [77], "expected": [77]}}])
            for lo, ro, count, wanted in [
                (1, 0, 1, True), (0, 0, 1, False), (2, 2, 0, True),
                (2, 1, 1, False), (1, 0, 2**64 - 1, False), (0, 2**64 - 1, 0, False),
            ]:
                e.node("requirement", statement="Compare only valid windows", targets=[ranged], retained=True,
                       inputs=[[0, 70], [70, 80], *({"size": str(value)} for value in (lo, ro, count))],
                       expected_result=wanted)
            e.commit(self.binary, graph)
            reply, verified = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], verified)
            self.assertEqual(verified["native_checks"], 11)

    def test_view_compare_is_lexicographic_on_unsigned_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / ARTIFACTS["mizume"]
            e = GraphEdits()
            a, b = [e.node("parameter", name=name, ty="byte_view") for name in ("a", "b")]
            compare = e.function("compare", [a, b], e.node("view_compare", left=e.read(a), right=e.read(b)))
            e.node("module", name="order", functions=[compare], exports=[compare])
            cases = [(b"", b""), (b"", b"x"), (b"x", b""), (b"ab", b"abc"), (b"abc", b"ab"),
                     (b"\x00\xff", b"\x00\x80"), (b"\xff", b"\x00"), (b"abc", b"abc"),
                     (b"x" * 130 + b"b", b"x" * 130 + b"a")]
            for left, right in cases:
                e.node("requirement", statement="Compare same-length and prefix byte sequences",
                       targets=[compare], retained=True, inputs=[list(left), list(right)],
                       expected_result=int(left > right) - int(left < right))
            e.commit(self.binary, graph)
            reply, evidence = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(evidence["native_checks"], len(cases))

    def test_view_find_matches_the_first_byte_in_any_range(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / ARTIFACTS["mizume"]
            e = GraphEdits()
            view = e.node("parameter", name="input", ty="byte_view")
            offset = e.node("parameter", name="offset", ty="size")
            predicate = dict(kind="view_find", view=e.read(view), start=e.read(offset),
                             ranges=[[65, 90], [10, 10], [88, 123], [128, 255], [0, 1]])
            find = e.node(**predicate)
            function = e.node("function", name="first_match", params=[view, offset],
                              returns="size", body=e.node("block", statements=[]), result=find)
            e.node("module", name="scan", functions=[function], exports=[function])
            inputs = [
                (b"", 0), (b"aZ", 1), (b"1"*31, 0),
                (b"1"*15+b"Z4", 0), (b"1"*16+b"X4", 0),
                (b"1"*31+b"\xff4", 1), (b"1"*32+b"Y4", 1),
                (b"1"*22+b"\x0a3Z", 23), (b"1"*32+b"\x01", 31),
                (b"1234", 4), (b"12", 2**64-1),
            ]
            for data, start in inputs:
                match = next((index for index in range(start, len(data))
                              if any(low <= data[index] <= high
                                     for low, high in predicate["ranges"])), len(data))
                e.node("requirement", statement="Find the earliest matching byte or the length",
                       targets=[function], retained=True, inputs=[list(data), {"size": str(start)}],
                       expected_result={"size": str(match)})
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            reply, verified = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], verified)
            self.assertEqual(verified["native_checks"], len(inputs))
            for ranges in ([], [[30, 29]], [[0, 0]]*17):
                reply, rejected = call(self.binary, graph, "apply", dict(revision=1, edits=[
                    dict(op="replace", id=find, node=predicate | {"ranges": ranges})]))
                self.assertTrue(reply["isError"], rejected)
                self.assertIn("invalid_byte_ranges", {diag["code"] for diag in rejected["diagnostics"]})
                self.assertEqual(graph.read_bytes(), before)

    def test_borrowed_slices_compose_with_total_unsigned_arithmetic(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / ARTIFACTS["mizume"]
            e = GraphEdits()
            view, expected = [e.node("parameter", name=name, ty="byte_view")
                              for name in ("view", "expected")]
            start, end = [e.node("parameter", name=name, ty="size") for name in ("start", "end")]
            window = e.node("view_slice", view=e.read(view), start=e.read(start), end=e.read(end))
            saved = e.node("let", name="window", ty="byte_view", value=window)
            equal = e.node("view_equal", left=e.read(saved), right=e.read(expected))
            check = e.node("function", name="check_window", params=[view, expected, start, end],
                           returns="bool", body=e.node("block", statements=[saved]), result=equal)
            word = e.node("parameter", name="word", ty="i32")
            factor = e.node("parameter", name="factor", ty="size")
            extended = e.node("size_from_u32", value=e.read(word))
            product = e.binary("size_multiply", extended, e.read(factor))
            convert = e.node("function", name="scale_word", params=[word, factor],
                             returns="size", body=e.node("block", statements=[]), result=product)
            e.node("module", name="windows", functions=[check, convert], exports=[check, convert])

            size = lambda value: {"size": str(value)}
            full = [0, 7, 255, 9]
            maximum = 2**64 - 1
            windows = (
                (full, full, 0, 4, True),
                (full, [7, 255], 1, 3, True),
                (full, [7, 9], 1, 3, False),
                (full, [], 4, 4, True),
                (full, [], 2, 1, True),
                (full, [], 3, 5, True),
                (full, [], maximum, maximum, True),
                ([], [], 0, 0, True),
            )
            for data, window, start, end, matches in windows:
                e.node("requirement", statement="A checked subview borrows only its valid extent",
                       targets=[check], retained=True, expected_result=matches,
                       inputs=[data, window, size(start), size(end)])
            products = [(0, maximum), (-1, 1), (-1, maximum), (-2**31, 1), (127, 40)]
            for word, factor in products:
                expected = ((word & (2**32 - 1)) * factor) & maximum
                e.node("requirement", statement="Widen the unsigned word and multiply modulo 2^64",
                       targets=[convert], retained=True, expected_result=size(expected),
                       inputs=[word, size(factor)])
            e.commit(self.binary, graph)
            reply, result = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["native_checks"], len(windows) + len(products))

    def test_view_return_checks_its_exported_borrow_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            graph = root / "views.spg.json"
            e = GraphEdits()
            left, right = [e.node("parameter", name=name, ty="byte_view")
                           for name in ("left", "right")]
            origin = e.read(left)
            # Both arguments have the same type. Their identities carry the lifetime contract.
            tail = e.node("view_slice", view=origin, start=e.node("size", value=1),
                          end=e.node("view_len", view=e.read(left)))
            local = e.node("let", name="tail", ty="byte_view", value=tail)
            alias_read = e.read(local)
            remaining = e.node("view_slice", view=alias_read, start=e.node("size", value=0),
                               end=e.node("view_len", view=e.read(local)))
            reassignment = e.node("set", binding=local, value=remaining)
            contract = dict(kind="function", name="tail", params=[left, right], returns="byte_view",
                            borrows_from=left, body=e.node("block", statements=[local, reassignment]),
                            result=e.read(local))
            function = e.node(**contract)
            view, other = [e.node("parameter", name=name, ty="byte_view")
                           for name in ("view", "other")]
            forwarded = e.node("call", function=function, args=[e.read(view), e.read(other)])
            relay = e.node("function", name="relay", params=[view, other], returns="byte_view",
                           borrows_from=view, body=e.node("block", statements=[]), result=forwarded)
            a, b, expected = [e.node("parameter", name=name, ty="byte_view")
                              for name in ("a", "b", "expected")]
            result = e.node("call", function=relay, args=[e.read(a), e.read(b)])
            bound = e.node("let", name="result", ty="byte_view", value=result)
            matches = e.node("view_equal", left=e.read(bound), right=e.read(expected))
            check = e.node("function", name="matches_tail", params=[a, b, expected], returns="bool",
                           body=e.node("block", statements=[bound]), result=matches)
            e.node("module", name="borrowed", functions=[function, relay, check],
                   exports=[function, relay, check])
            cases = [(b"", b""), (b"x", b""), (b"X\0\xff", b"\0\xff"),
                     (b"x" * 40, b"x" * 39)]
            for data, wanted in cases:
                e.node("requirement", statement="Composing two borrowed returns preserves the input range",
                       targets=[check], retained=True, expected_result=True,
                       inputs=[list(data), [19, 23, 27], list(wanted)])
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            reply, evidence = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(evidence["native_checks"], len(cases))
            reply, api = call(self.binary, graph, "overview", dict(view="public_api", names=["tail"]))
            self.assertFalse(reply["isError"], api)
            summary, = api["functions"]
            self.assertEqual(summary["result_borrows_argument"], 0)
            self.assertNotIn("result", summary)

            replacements = [
                ("escaping_byte_view", function, {key: val for key, val in contract.items()
                                                  if key != "borrows_from"}),
                ("borrowed_return_origin", origin, dict(kind="read", binding=right)),
                ("borrowed_return_origin", alias_read, dict(kind="read", binding=right)),
                ("invalid_borrowed_return", function, contract | {"borrows_from": a}),
            ]
            for code, node, value in replacements:
                with self.subTest(code=code):
                    reply, rejected = call(self.binary, graph, "apply", dict(revision=1, edits=[
                        dict(op="replace", id=node, node=value)]))
                    self.assertTrue(reply["isError"], rejected)
                    self.assertIn(code, {diag["code"] for diag in rejected["diagnostics"]})
                    self.assertEqual(graph.read_bytes(), before)

            def pin(file):
                return dict(snapshot=file.name, sha256=sha256(file.read_bytes()).hexdigest())

            candidate = root / "updated.spg.json"
            # Keep node IDs and argument types while changing the lifetime contract.
            # A separately valid module cannot replace the imported interface in place.
            alt = json.loads(before)
            alt["nodes"][str(function)]["borrows_from"] = right
            for node in alt["nodes"].values():
                if node["kind"] == "read" and node["binding"] == left:
                    node["binding"] = right
            alt["nodes"][str(relay)]["borrows_from"] = other
            alt["nodes"] = {key: node for key, node in alt["nodes"].items()
                            if node["kind"] != "requirement"}
            candidate.write_text(json.dumps(alt))
            client = root / "client.spg.json"
            reply, imported = call(self.binary, client, "apply", dict(revision=0, edits=[
                dict(op="import_module", module="borrowed", **pin(graph))]))
            self.assertFalse(reply["isError"], imported)
            before = client.read_bytes()
            reply, rejected = call(self.binary, client, "apply", dict(revision=1, edits=[
                dict(op="update_module", module="borrowed", **{"from": pin(graph), "to": pin(candidate)})]))
            self.assertTrue(reply["isError"], rejected)
            self.assertEqual(rejected["diagnostics"][0]["code"], "module_api_changed")
            self.assertEqual(client.read_bytes(), before)

    def test_packing_earlier_parameters_keeps_the_returned_view_source(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / "pack.spg.json"
            e = GraphEdits()
            left, right = [e.node("record_field", name=name, ty="i32") for name in ("left", "right")]
            record = e.node("record_type", name="Options", fields=[left, right])
            a, b = e.parameters(("left", "right"))
            data = e.node("parameter", name="data", ty="byte_view")
            function = e.node("function", name="identity", params=[a, b, data], returns="byte_view",
                              borrows_from=data, body=e.node("block", statements=[]), result=e.read(data))
            e.node("module", name="views", functions=[function], exports=[function])
            view = e.node("parameter", name="data", ty="byte_view")
            result = e.node("call", function=function, args=[e.integer(1), e.integer(2), e.read(view)])
            length = e.node("view_len", view=result)
            check = e.function("length", [view], e.node("size_low_i32", value=length))
            client = e.node("module", name="client", functions=[check], exports=[check])
            e.node("requirement", statement="Keep the borrowed view after rewriting the call",
                   targets=[check], retained=True, inputs=[[1, 2, 3]], expected_result=3)
            e.commit(self.binary, graph)
            reply, packed = call(self.binary, graph, "apply", dict(revision=1, verify=True, edits=[dict(
                op="pack_parameters", function=function, variant="packed_identity", name="options",
                pack=dict(start=0, record=record), caller_modules=[client])]))
            self.assertFalse(reply["isError"], packed)
            self.assertEqual(packed["refactorings"][0]["updated_calls"], 1)
            reply, api = call(self.binary, graph, "overview", dict(view="public_api", module="views"))
            self.assertFalse(reply["isError"], api)
            self.assertEqual({row["name"]: row["result_borrows_argument"] for row in api["functions"]},
                             {"identity": 2, "packed_identity": 1})

    def test_byte_predicates_and_ranges_return_the_same_first_position(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / ARTIFACTS["mizume"]
            e = GraphEdits()
            functions = []

            def find(name, predicate):
                view = e.node("parameter", name="view", ty="byte_view")
                start = e.node("parameter", name="start", ty="size")
                byte = e.node("parameter", name="byte", ty="i32")
                window = e.node("view_find_where", view=e.read(view), start=e.read(start),
                                byte=byte, predicate=predicate(byte))
                function = e.node("function", name=name, params=[view, start], returns="size",
                                  body=e.node("block", statements=[]), result=window)
                functions.append(function)
                return function

            def octet_is(byte, value):
                return e.binary("equal", e.read(byte), e.integer(value))

            line_break = find("break_in_text", lambda byte:
                e.binary("or", octet_is(byte, 10), octet_is(byte, 13)))
            fallback = find("by_widened_word", lambda byte:
                e.binary("size_equal", e.node("size_from_u32", value=e.read(byte)),
                         e.node("size", value=127)))
            always = find("always", lambda _: e.node("bool", value=True))
            never = find("never", lambda _: e.node("bool", value=False))
            e.node("module", name="searches", functions=functions, exports=functions)
            cases = [
                (b"", 0), (b"\r\n", 0), (b"\r\n", 1), (b"\r\n", 2),
                (b"x" * 33 + b"\x7f\r", 5), (b"x" * 15 + b"\n\x7f", 0),
                (b"x" * 16 + b"\r\x7f", 0), (b"abcdefghijk", 2**64 - 1),
                (bytes(range(256)), 1), (bytes(range(255, -1, -1)), 17),
            ]
            for data, start in cases:
                end = len(data)
                expected = (
                    (line_break, next((at for at in range(start, end) if data[at] in (10, 13)), end)),
                    (fallback, next((at for at in range(start, end) if data[at] == 127), end)),
                    (always, min(start, end)), (never, end),
                )
                for function, index in expected:
                    e.node("requirement", statement="Return the first matching byte or the bound",
                           targets=[function], retained=True, inputs=[list(data), {"size": str(start)}],
                           expected_result={"size": str(index)})
            e.commit(self.binary, graph)
            reply, result = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["native_checks"], len(cases) * len(functions))

    def test_view_fold_derives_a_nominal_table_and_keeps_the_dynamic_initial_case(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / ARTIFACTS["mizume"]
            e = GraphEdits()
            codes = (-3, 617, 74)
            variants = [e.node("choice_variant", name=f"stage_{index}", code=code)
                        for index, code in enumerate(codes)]
            choice = e.node("choice_type", name="counter", variants=variants)
            mode = {"choice": choice}
            prior = e.node("parameter", name="state", ty=mode)
            octet = e.node("parameter", name="octet", ty="i32")
            value = e.node("let", name="next", ty=mode, value=e.read(prior))
            advances = []
            for index, variant in enumerate(variants):
                matches = e.node("choice_is", value=e.read(prior), choice=choice, variant=variant)
                next_mode = e.node("choose", choice=choice, variant=variants[(index+1)%len(variants)])
                assign = e.node("set", binding=value, value=next_mode)
                advances.append(e.node("if", condition=matches,
                    then_block=e.node("block", statements=[assign]), else_block=e.node("block", statements=[])))
            step_body = e.node("if", condition=e.binary("equal", e.read(octet), e.integer(0)),
                               then_block=e.node("block", statements=advances),
                               else_block=e.node("block", statements=[]))
            step = e.node("function", name="advance", params=[prior,octet], returns=mode,
                          body=e.node("block", statements=[value,step_body]), result=e.read(value))

            def scan(name, dynamic):
                view = e.node("parameter", name="input", ty="byte_view")
                params = [view]
                if dynamic:
                    seed_code = e.node("parameter", name="seed_code", ty="i32")
                    params.append(seed_code)
                    seed = e.node("choice_from_code", value=e.read(seed_code), choice=choice, fallback=variants[0])
                else:
                    seed = e.node("choose", choice=choice, variant=variants[0])
                state = e.node("parameter", name="state", ty=mode)
                byte = e.node("parameter", name="octet", ty="i32")
                update = e.node("call", function=step, args=[e.read(state),e.read(byte)])
                fold = e.node("fold_view", view=e.read(view), initial=seed, state=state, byte=byte, update=update)
                result = e.node("choice_code", value=fold)
                return e.function(name, params, result)

            finite = scan("finite", False)
            dynamic = scan("dynamic", True)
            e.node("module", name="view", functions=[step,finite,dynamic], exports=[finite,dynamic])
            inputs = (b"", b"1", b"1"*16, b"1"*15+b"\0", b"1"*16+b"\0", b"\0\0", b"1\0"*6, b"\xff\0\xff")
            for data in inputs:
                for target, start, args in ((finite,0,[]), (dynamic,1,[617]), (dynamic,2,[74]), (dynamic,0,[0])):
                    wanted = codes[(start + data.count(0)) % len(codes)]
                    e.node("requirement", statement="Run the same total transition over each byte",
                           targets=[target], retained=True, inputs=[list(data),*args], expected_result=wanted)
            e.commit(self.binary,graph)
            reply, verified = call(self.binary,graph,"verify",dict(strict=True,summary=True))
            self.assertFalse(reply["isError"],verified)
            self.assertEqual(verified["native_checks"],len(inputs)*4)

    def test_owned_buffer_views_cannot_escape_and_checked_truncation_precedes_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()
            out = e.node("parameter",name="out",ty="byte_output")
            written = e.node("view_write_byte",view=e.read(out),index=e.node("size",value=0),value=e.integer(65))
            writer = e.node("function",name="write_byte",params=[out],returns="bool",
                            body=e.node("block",statements=[]),result=written)
            path = e.node("parameter",name="file",ty="path")
            data = e.node("byte_buffer",name="data")
            initialize = e.node("append_repeated_byte",buffer=data,value=e.integer(90),count=e.integer(3))
            view = e.node("buffer_view",buffer=data,writable=True)
            invoked = e.node("call",function=writer,args=[view])
            stage = e.node("let",name="wrote",ty="bool",value=invoked)
            total = e.node("size",value=2)
            shrink = e.node("truncate_bytes",buffer=data,length=total)
            save = e.node("save_bytes",buffer=data,path=e.read(path))
            entry = e.node("function",name="run",params=[path],returns="i32",result=e.integer(0),
                           body=e.node("block",statements=[data,initialize,stage,shrink,save]))
            e.requests.append(dict(op="set_entry",entry=entry))
            e.node("requirement",statement="Keep only the written prefix",targets=[entry],inputs=["out.bin"],
                   exit_code=0,files={"expect":{"out.bin":"AZ"}},retained=True)
            e.commit(self.binary,graph)
            reply, incoming = call(self.binary, graph, "nodes", dict(incoming_to=data, incoming_kind="binding"))
            self.assertFalse(reply["isError"], incoming)
            self.assertEqual(incoming["incoming"]["sources"],
                             [dict(id=source, kind="binding") for source in (initialize, view, shrink, save)])
            before = graph.read_bytes()
            reply, report = call(self.binary,graph,"verify",{})
            self.assertFalse(reply["isError"],report)
            self.assertTrue(report["checks"][0]["passed"],report)

            escape = dict(op="replace",id=stage,node=dict(kind="let",name="view",ty="byte_output",value=view))
            reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[escape,dict(op="remove",id=invoked)]))
            self.assertTrue(reply["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"escaping_buffer_view")
            self.assertEqual(graph.read_bytes(),before)

            oversize = dict(op="replace",id=total,node=dict(kind="size",value=4))
            reply, rejected = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[oversize]))
            self.assertTrue(reply["isError"],rejected)
            self.assertEqual(rejected["diagnostics"][0]["acceptance"]["actual"]["code"],65)
            self.assertEqual(graph.read_bytes(),before)
            reply, staged = call(self.binary,graph,"apply",dict(revision=1,edits=[oversize]))
            self.assertFalse(reply["isError"],staged)
            reply, built = call(self.binary,graph,"build",dict(output="run"))
            self.assertFalse(reply["isError"],built)
            target = root / "out.bin"
            target.write_bytes(b"prior")
            self.assertEqual(run([root/"run", "out.bin"],root,30)[0],65)
            self.assertEqual(target.read_bytes(),b"prior")

    def test_owned_subviews_cannot_be_stored_via_let_or_set(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()
            borrowed = e.node("parameter", name="input", ty="byte_view")
            argument = e.node("parameter", name="arg", ty="byte_view")
            helper = e.node("function", name="pass_view", params=[argument], returns="byte_view",
                            borrows_from=argument, body=e.node("block", statements=[]),
                            result=e.read(argument))
            data = e.node("byte_buffer", name="data")
            view = e.node("buffer_view", buffer=data)

            def slice_of(value):
                return e.node("view_slice", view=value, start=e.node("size", value=0),
                              end=e.node("size", value=0))

            trim_byte = e.node("parameter", name="byte", ty="i32")
            trimmed = e.node("view_trim_where", view=slice_of(slice_of(view)), byte=trim_byte,
                             predicate=e.node("bool", value=True))
            derived = e.node("call", function=helper, args=[trimmed])
            length = e.node("view_len", view=derived)
            saved = e.node("let", name="external", ty="byte_view", value=e.read(borrowed))
            result = e.node("let", name="length", ty="size", value=length)
            body = e.node("block", statements=[data, saved, result])
            measure = e.node("function", name="measure", params=[borrowed], returns="i32", body=body,
                             result=e.node("size_low_i32", value=e.read(result)))
            e.requests.append(dict(op="set_entry", entry=measure))
            e.node("command_line", entry=measure, help="Usage: measure INPUT\n")
            e.node("requirement", statement="Consume a local subview immediately", targets=[measure],
                   retained=True, argv=["input"], exit_code=0)
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            reply, verified = call(self.binary, graph, "verify", {})
            self.assertFalse(reply["isError"], verified)
            self.assertTrue(verified["checks"][0]["passed"], verified)
            for label, binding in (
                ("let", dict(kind="let", name="local", ty="byte_view", value=derived)),
                ("set", dict(kind="set", binding=saved, value=derived)),
            ):
                with self.subTest(binding=label):
                    new = e.next_id
                    changes = [
                        dict(op="remove", id=length),
                        dict(op="replace", id=result, node=dict(kind="let", name="length", ty="size", value=new)),
                        dict(op="insert", node=dict(kind="size", value=0)),
                        dict(op="insert", node=binding),
                        dict(op="replace", id=body, node=dict(kind="block", statements=[data, saved, result, new+1])),
                    ]
                    reply, refused = call(self.binary, graph, "apply", dict(revision=1, edits=changes))
                    self.assertTrue(reply["isError"], refused)
                    self.assertIn(("escaping_buffer_view", view),
                                  [(row["code"], row["node"]) for row in refused["diagnostics"]])
                    self.assertEqual(graph.read_bytes(), before)

    def test_checked_reads_and_persisted_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()
            view = e.node("parameter", name="bytes", ty="byte_view")
            index = e.node("parameter", name="at", ty="size")
            read = e.node("view_byte", view=e.read(view), index=e.read(index))
            byte = e.function("byte", [view, index], read)
            data = e.node("parameter", name="data", ty="byte_view")
            length = e.node("function", name="length", params=[data], returns="size",
                            body=e.node("block", statements=[]), result=e.node("view_len", view=e.read(data)))
            arg = e.node("parameter", name="index", ty="size")
            plus_one = e.binary("size_add", e.read(arg), e.node("size", value=1))
            increment = e.node("function", name="next", params=[arg], returns="size",
                               body=e.node("block", statements=[]), result=plus_one)
            word_bytes = e.node("parameter", name="bytes", ty="byte_view")
            word_at = e.node("parameter", name="index", ty="size")
            word = e.function("word", [word_bytes, word_at],
                              e.node("view_u32_le", view=e.read(word_bytes), index=e.read(word_at), on_short=-31))
            e.node("c_export", function=word, symbol="word", signature={"params":["const_bytes","size"],"returns":"u32"})
            searched = e.node("parameter", name="bytes", ty="byte_view")
            start = e.node("parameter", name="start", ty="size")
            locate = e.node("view_find", view=e.read(searched), start=e.read(start), ranges=[[128,255]])
            find = e.node("function", name="find", params=[searched,start], returns="size",
                          body=e.node("block", statements=[]), result=locate)
            e.node("c_export", function=find, symbol="find", signature={"params":["const_bytes","size"],"returns":"size"})
            funcs = [byte, length, increment, word, find]
            for format_ in ("u16_le", "u16_be", "u32_le", "u32_be"):
                source = e.node("parameter", name="bytes", ty="byte_view")
                offset = e.node("parameter", name="index", ty="size")
                symbol = f"read_{format_}"
                value = e.node("view_word", view=e.read(source), index=e.read(offset),
                               format=format_, on_short=-31)
                fn = e.function(symbol, [source, offset], value)
                funcs.append(fn)
                e.node("c_export", function=fn, symbol=symbol,
                       signature={"params":["const_bytes","size"],"returns":"u32"})
            e.node("module", name="bytes", functions=funcs, exports=funcs)
            e.node("c_export", function=increment, symbol="next", signature={"params": ["size"], "returns": "size"})
            signature = {"params": ["const_bytes", "size"], "returns": "i32"}
            export = {"kind": "c_export", "function": byte, "symbol": "get_byte", "signature": signature}
            binding = e.node(**export)
            e.node("c_export", function=length, symbol="length", signature={"params": ["const_bytes"], "returns": "size"})
            e.commit(self.binary, graph)
            original = graph.read_bytes()
            mcp_graph = root / "mcp.spg.json"
            result, payload = call(self.binary, mcp_graph, "apply", {"revision": 0, "edits": e.requests[1:]})
            self.assertFalse(result["isError"], payload)
            self.assertEqual(mcp_graph.read_bytes(), original)
            submit(self.binary, graph, [{"op":"compile","artifact":"dylib","output":str(root / library_name("libbytes"))}])
            submit(self.binary, graph, [{"op":"compile","artifact":"c_header","output":str(root / "bytes.h")}])
            client = root / "client.c"
            client.write_text("""#include "bytes.h"
#include <sys/mman.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static int check_word_formats(void) {
    _Alignas(8) const unsigned char bytes[] = {0,255,128,2,1};
    const struct {
        uint32_t (*read)(const void *, size_t, size_t);
        size_t width;
        uint32_t value;
    } formats[] = {
        {read_u16_le,2,0x80ff}, {read_u16_be,2,0xff80},
        {read_u32_le,4,0x010280ff}, {read_u32_be,4,0xff800201},
    };
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0) return 1;
    unsigned char *mapping = mmap(NULL,2*page,PROT_READ|PROT_WRITE,MIZUME_TEST_MAP_FLAGS,-1,0);
    if (mapping == MAP_FAILED || mprotect(mapping+page,page,PROT_NONE)) return 1;
    int failed = 0;
    for (size_t i=0; i<sizeof(formats)/sizeof(formats[0]); ++i) {
        size_t width = formats[i].width;
        unsigned char *last = mapping + page - width;
        memcpy(last,bytes+1,width);
        uint32_t (*reader)(const void *, size_t, size_t) = formats[i].read;
        failed |= reader(bytes+1,width,0)!=formats[i].value ||
                  reader(last,width,0)!=formats[i].value ||
                  reader(last,width,1)!=(uint32_t)-31 ||
                  reader(last+1,width-1,0)!=(uint32_t)-31 ||
                  reader(NULL,0,SIZE_MAX)!=(uint32_t)-31 ||
                  reader(bytes+1,width,SIZE_MAX-1)!=(uint32_t)-31;
    }
    return munmap(mapping,2*page) || failed;
}

int main(void) {
    unsigned char bytes[] = {0, 128, 255};
    if (next(SIZE_MAX) != 0 || next(UINT32_MAX) != (size_t)UINT32_MAX+1 ||
        get_byte(NULL,0,0) != -1 || length(NULL,0) != 0 ||
        get_byte(bytes+1,2,1) != 255 || get_byte(bytes,3,1) != 128 ||
        get_byte(bytes,3,2) != 255 || get_byte(bytes,3,3) != -1 ||
        get_byte(bytes,3,SIZE_MAX) != -1 || get_byte(bytes,3,0) != 0) return 1;
    unsigned char raw[] = {7,1,2,128,255};
    if (word(raw,5,1) != UINT32_C(0xff800201) || word(raw+1,4,0) != UINT32_C(0xff800201)) return 3;
    for (size_t n=0; n<=3; ++n)
        if (word(raw,n,0)!=(uint32_t)-31 || word(raw,5,5-n)!=(uint32_t)-31) return 4;
    if (word(NULL,0,SIZE_MAX)!=(uint32_t)-31 || word(raw,5,SIZE_MAX-1)!=(uint32_t)-31) return 5;
    if (find(NULL,0,0)!=0 || check_word_formats()) return 7;
    size_t high = (size_t)UINT32_MAX + 1, n = high + 1;
    unsigned char *p = mmap(NULL,n,PROT_READ|PROT_WRITE,MIZUME_TEST_MAP_FLAGS,-1,0);
    if (p == MAP_FAILED) { perror("map full-width input"); return 2; }
    p[0]=42; p[high]=231;
    int ok = word(p,n,high-3)==UINT32_C(0xe7000000) && word(p,n,high-2)==(uint32_t)-31 &&
             read_u16_le(p,n,high-1)==0xe700 && read_u32_be(p,n,high-3)==0xe7 &&
             length(p,n)==n && get_byte(p,n,high)==231 && get_byte(p,n,n)==-1 &&
             find(p,n,high-31)==high && find(p,n,SIZE_MAX)==n;
    return munmap(p,n) || !ok;
}
""")
            for command in (["clang", "-std=c17", *MMAP_OPTIONS, "-O2", "-Wall", "-Werror", client,
                              "-L.", "-lbytes", DYNAMIC_RPATH, "-o", "client"], [root / "client"]):
                code, _, err, _ = run(command, root, 30)
                self.assertEqual(code, 0, err)

            output = {"artifact":"object","output":"exports.o"}
            reply, artifact = call(self.binary, graph, "build", output)
            self.assertFalse(reply["isError"], artifact)
            self.assertEqual(artifact["revision"],1)
            code, _, err, _ = run(["clang", "-std=c17", *MMAP_OPTIONS, "-O2", "-Wall", "-Werror", client,
                                   "exports.o", "-o", "object-client"], root, 30)
            self.assertEqual(code,0,err)
            self.assertEqual(run([root / "object-client"], root, 30)[0],0)
            reply, reused_name = call(self.binary, graph, "build", output)
            self.assertTrue(reply["isError"], reused_name)
            self.assertEqual(reused_name["diagnostics"][0]["code"],"output_exists")
            reply, wrong_suffix = call(self.binary, graph, "build", {**output,"output":"object.bin"})
            self.assertTrue(reply["isError"], wrong_suffix)
            self.assertEqual(wrong_suffix["diagnostics"][0]["code"],"invalid_output")
            self.assertEqual(graph.read_bytes(), original)

            state = json.loads(original)
            nodes = state["nodes"]
            result_view = nodes[str(length)]["result"]
            length_export = next(int(k) for k, v in nodes.items() if v.get("symbol") == "length")
            new_id = state["next_id"]
            self.assertEqual(nodes[str(binding)]["signature"], signature)

            for changes, expected in [
                ([{"op":"replace","id":binding,"node":{**export,"arity":2}}], "invalid_c_export"),
                ([{"op":"replace","id":binding,"node":{**export,"signature":{**signature,"params":["size","const_bytes"]}}}], "invalid_c_export"),
                ([{"op":"replace","id":read,"node":{"kind":"view_byte","view":nodes[str(read)]["index"],"index":nodes[str(read)]["view"]}}], "type_mismatch"),
                ([{"op":"insert","node":{"kind":"read","binding":view}},
                  {"op":"insert","node":{"kind":"array","name":"kept","ty":"byte_view","elements":[new_id]}},
                  {"op":"replace","id":nodes[str(byte)]["body"],"node":{"kind":"block","statements":[new_id+1]}}],
                 "invalid_array_type"),
                ([{"op":"set_entry","entry":byte}], "invalid_entry"),
                ([{"op":"replace","id":length,"node":{**nodes[str(length)],"returns":"byte_view"}},
                  {"op":"replace","id":result_view,"node":{"kind":"read","binding":data}},
                  {"op":"remove","id":nodes[str(result_view)]["view"]},
                  {"op":"remove","id":length_export}], "escaping_byte_view"),
            ]:
                args = {"revision":state["revision"],"edits":changes}
                code, out, _, _ = run([self.binary,"call",graph,"apply",json.dumps(args)],root,30)
                self.assertIn(expected, [d["code"] for d in json.loads(out)["diagnostics"]], (code, out))
                self.assertEqual(original, graph.read_bytes())

    def test_checked_view_copy_handles_overlap_and_preserves_deferred_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "copy.spg.json"
            e = GraphEdits()
            source = e.node("parameter", name="source", ty="byte_view")
            output = e.node("parameter", name="target", ty="byte_output")
            offset = e.node("parameter", name="offset", ty="size")
            copied = e.node("view_copy", source=e.read(source), output=e.read(output), offset=e.read(offset))
            code = e.node("if_value", returns="i32", condition=copied,
                          when_true=e.integer(0), when_false=e.integer(65))
            copy = e.function("copy_bytes", [source, output, offset], code)
            signature = dict(params=["const_u8_bytes", "mutable_u8_bytes", "size"], returns="i32")
            exported = e.node("c_export", function=copy, symbol="copy_bytes", signature=signature)
            e.node("module", name="copies", functions=[copy], exports=[copy])

            path = e.node("parameter", name="file", ty="path")
            buffer = e.node("byte_buffer", name="output")
            seed = e.node("append_text", buffer=buffer, text="prior")
            save = e.node("save_bytes", buffer=buffer, path=e.read(path))
            incoming = e.node("byte_view_literal", bytes=list(b"new"))
            owned_view = e.node("buffer_view", buffer=buffer, writable=True)
            write_after_save = e.node("call", function=copy, args=[
                incoming, owned_view, e.node("size", value=0),
            ])
            main = e.node("function", name="save_first", params=[path], returns="i32", result=write_after_save,
                          body=e.node("block", statements=[buffer, seed, save]))
            e.requests.append(dict(op="set_entry", entry=main))
            e.node("requirement", statement="Copying into a buffer may not change its pending saved snapshot",
                   targets=[main], retained=True, publish_output_on_success=path,
                   inputs=["out.bin"], exit_code=0, files=dict(expect={"out.bin": "prior"}))
            e.commit(self.binary, graph)
            reply, verified = call(self.binary, graph, "verify", dict(strict=True))
            self.assertFalse(reply["isError"], verified)
            self.assertTrue(verified["checks"][0]["passed"], verified)
            for artifact, destination in [("object", "copies.o"), ("c_header", "copies.h")]:
                reply, report = call(self.binary, graph, "build", dict(artifact=artifact, output=destination))
                self.assertFalse(reply["isError"], report)

            program = root / "copy-client.c"
            program.write_text("""
#include "copies.h"
#include <assert.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

int main(void) {
    uint8_t bytes[] = "abcdef";
    assert(!copy_bytes(bytes, 4, bytes, 6, 2) && !memcmp(bytes, "ababcd", 6));
    memcpy(bytes, "abcdef", 6);
    assert(!copy_bytes(bytes+2, 4, bytes, 6, 0) && !memcmp(bytes, "cdefef", 6));
    assert(!copy_bytes(bytes, 6, bytes, 6, 0) && !memcmp(bytes, "cdefef", 6));
    assert(copy_bytes(bytes, 6, bytes, 6, 1)==65 && !memcmp(bytes, "cdefef", 6));
    assert(copy_bytes(bytes, 6, bytes, 6, SIZE_MAX)==65 && !memcmp(bytes, "cdefef", 6));
    assert(!copy_bytes(NULL, 0, bytes, 6, 6) && !memcmp(bytes, "cdefef", 6));
    assert(!copy_bytes(NULL, 0, NULL, 0, 0));
    assert(copy_bytes(NULL, 0, NULL, 0, 1)==65);

    const size_t page = (size_t)sysconf(_SC_PAGESIZE);
    uint8_t *mapping = mmap(NULL, 2*page, PROT_READ|PROT_WRITE, MIZUME_TEST_MAP_FLAGS, -1, 0);
    assert(mapping != MAP_FAILED && !mprotect(mapping+page, page, PROT_NONE));
    uint8_t *limit = mapping+page-3;
    assert(!copy_bytes(bytes, 3, limit, 3, 0) && !memcmp(limit, "cde", 3));
    assert(copy_bytes(bytes, 3, limit, 3, 1)==65 && !memcmp(limit, "cde", 3));
    assert(!copy_bytes(limit, 3, bytes, 6, 3) && !memcmp(bytes, "cdecde", 6));
    return munmap(mapping, 2*page);
}
""")
            compile_client = ["clang", "-std=c17", *MMAP_OPTIONS, "-O2", "-Wall", "-Werror",
                              program, "copies.o", "-o", "copy-client"]
            for command in (compile_client, [root / "copy-client"]):
                status, _, error, _ = run(command, root, 30)
                self.assertEqual(status, 0, error)

            before = graph.read_bytes()
            for symbol in ("memmove", "memcpy", "memset", "bzero"):
                edit = dict(op="replace", id=exported,
                            node=dict(kind="c_export", function=copy, symbol=symbol, signature=signature))
                reply, refused = call(self.binary, graph, "apply", dict(revision=1, edits=[edit]))
                self.assertTrue(reply["isError"], refused)
                self.assertEqual(refused["diagnostics"][0]["code"], "native_runtime_symbol_conflict")
                self.assertEqual(graph.read_bytes(), before)

    def test_guarded_loop_reads_preserve_fallbacks_and_overlapping_views(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "guarded.spg.json"
            e = GraphEdits()

            def size(value):
                return e.node("size", value=value)

            def block(statements):
                return e.node("block", statements=statements)

            def make_reader(name):
                data = e.node("parameter", name="data", ty="byte_view")
                other = e.node("parameter", name="other", ty="byte_view")
                output = e.node("parameter", name="output", ty="byte_output")
                first = e.node("parameter", name="first", ty="size")
                last = e.node("parameter", name="last", ty="size")
                count = e.node("let", name="count", ty="size", value=e.read(last))
                lane = {"right_lane": 2, "cross_lane": 3}.get(name, 0)
                stride = 4 if lane else 2
                checked = other if name == "other_view" else data
                length = e.node("view_len", view=e.read(checked))
                shape = e.binary("size_equal", length, e.binary("size_multiply", e.read(count), size(stride)))
                if name != "wrapped_count":
                    shape = e.binary("and", shape, e.binary("size_less_than", e.read(count), size(128)))
                index = e.node("parameter", name="index", ty="size")
                step = e.binary("size_multiply", e.read(index), size(stride))
                if lane:
                    step = e.binary("size_add", step, size(lane))
                offset = e.node("let", name="offset", ty="size", value=step)
                each = [offset]
                if name == "changed_offset":
                    shifted = e.binary("size_add", e.read(offset), size(1))
                    each.append(e.node("set", binding=offset, value=shifted))
                word = "u32_be" if name == "wide_read" else "u16_be"
                element = e.node("view_word", view=e.read(data), index=e.read(offset), format=word, on_short=231)
                relative = e.binary("size_subtract", e.read(index), e.read(first))
                write = e.node("view_write_byte", view=e.read(output), index=relative, value=element)
                each.append(e.node("discard", value=write))
                visit = e.node("for_range", index=index, start=e.read(first), end=e.read(count), body=block(each))
                active = []
                if name == "changed_count":
                    active.append(e.node("set", binding=count, value=size(2)))
                active.append(visit)
                yes, no = ([], active) if name == "else_arm" else (active, [])
                guard = e.node("if", condition=shape, then_block=block(yes), else_block=block(no))
                body = block([count, guard])
                f = e.node("function", name=name, params=[data, other, output, first, last],
                           returns="i32", body=body, result=e.integer(0))
                params = ["const_u8_bytes", "const_u8_bytes", "mutable_u8_bytes", "size", "size"]
                e.node("c_export", function=f, symbol=name, signature=dict(params=params, returns="i32"))
                return f

            names = ["stable", "changed_count", "changed_offset", "other_view", "else_arm", "wrapped_count",
                     "right_lane", "cross_lane", "wide_read"]
            functions = [make_reader(name) for name in names]
            e.node("module", name="guarded", functions=functions, exports=functions)
            e.commit(self.binary, graph)
            for artifact, output in [("object", "guarded.o"), ("c_header", "guarded.h")]:
                reply, report = call(self.binary, graph, "build", dict(artifact=artifact, output=output))
                self.assertFalse(reply["isError"], report)

            client = root / "client.c"
            client.write_text("""
#include "guarded.h"
#include <assert.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

int main(void) {
    const size_t page = (size_t)sysconf(_SC_PAGESIZE);
    uint8_t *memory = mmap(NULL, 2*page, PROT_READ|PROT_WRITE, MIZUME_TEST_MAP_FLAGS, -1, 0);
    assert(memory != MAP_FAILED && !mprotect(memory+page, page, PROT_NONE));
    uint8_t out[130] = {0};
    for (size_t n = 0; n < 130; ++n) {
        uint8_t *data = memory+page-2*n;
        for (size_t i = 0; i < n; ++i) { data[2*i] = 0; data[2*i+1] = (uint8_t)i; }
        memset(out, 251, sizeof(out));
        assert(!stable(n ? data : NULL, 2*n, NULL, 0, out, n, 0, n));
        for (size_t i = 0; i < n; ++i) assert(out[i] == (n < 128 ? i : 251));
        assert(out[n] == 251);
    }
    uint8_t *last_word = memory+page-2;
    last_word[0] = 0; last_word[1] = 9;
    assert(!changed_count(last_word, 2, NULL, 0, out, 2, 0, 1) && out[0]==9 && out[1]==231);
    assert(!changed_offset(last_word, 2, NULL, 0, out, 1, 0, 1) && out[0]==231);
    assert(!other_view(NULL, 0, last_word, 2, out, 1, 0, 1) && out[0]==231);
    assert(!else_arm(NULL, 0, NULL, 0, out, 1, 0, 1) && out[0]==231);
    assert(!wrapped_count(NULL, 0, NULL, 0, out, 1, SIZE_MAX/2, SIZE_MAX/2+1) && out[0]==231);
    assert(!wide_read(last_word, 2, NULL, 0, out, 1, 0, 1) && out[0]==231);
    uint8_t *stereo = last_word-2;
    stereo[0] = 0; stereo[1] = 4;
    assert(!right_lane(stereo, 4, NULL, 0, out, 1, 0, 1) && out[0]==9);
    out[0] = 251;
    assert(!right_lane(stereo, 3, NULL, 0, out, 1, 0, 1) && out[0]==251);
    assert(!cross_lane(stereo, 4, NULL, 0, out, 1, 0, 1) && out[0]==231);

    uint8_t data[128], expected[128];
    memset(data, 0, sizeof(data));
    for (size_t i=0; i<64; ++i) data[i*2+1] = (uint8_t)(i+1);
    memcpy(expected, data, sizeof(data));
    for (size_t i=0; i<64; ++i) {
        unsigned word = 256*expected[i*2] + expected[i*2+1];
        if (word <= 255) expected[2+i] = (uint8_t)word;
    }
    assert(!stable(data, sizeof(data), NULL, 0, data+2, 64, 0, 64));
    assert(!memcmp(data, expected, sizeof(data)));
    return munmap(memory, 2*page);
}
""")
            compile_client = ["clang", "-std=c17", *MMAP_OPTIONS, "-O2", "-Wall", "-Werror",
                              client, "guarded.o", "-o", "client"]
            for command in (compile_client, [root / "client"]):
                code, _, error, _ = run(command, root, 30)
                self.assertEqual(code, 0, error)

    def test_reopened_native_examples_and_dependency_substitution(self):
        with tempfile.TemporaryDirectory() as tmp:
            graph = Path(tmp).resolve() / ARTIFACTS["mizume"]
            e = GraphEdits()
            def reader(name, adjustment):
                data = e.node("parameter", name="bytes", ty="byte_view")
                offset = e.node("parameter", name="offset", ty="size")
                result = e.node("view_byte", view=e.read(data), index=e.read(offset))
                if adjustment:
                    result = e.binary("add", result, e.integer(adjustment))
                return e.function(name, [data, offset], result)

            get = reader("get", 0)
            changed = reader("substitute", 1)
            data = e.node("parameter", name="input", ty="byte_view")
            offset = e.node("parameter", name="offset", ty="size")
            client = e.function("client", [data, offset], e.node("call", function=get, args=[e.read(data), e.read(offset)]))
            e.node("module", name="library", functions=[get, changed, client], exports=[get, client])
            # Include zero, high-bit bytes, quote and backslash in the same immutable fixture.
            values = [0, 255, 34, 92, 128]
            cases = (([], 0, -1), (values, 1, 255), (values, 3, 92), (values, 2**64-1, -1))
            for fixture, index, expected in cases:
                for substituted in (False, True):
                    options = {"substitute": {"function": get, "replacement": changed}} if substituted else {}
                    e.node("requirement", statement="Observe a checked binary input", targets=[client],
                           inputs=[fixture, {"size": index}], expected_result=expected + int(substituted), **options)
            e.commit(self.binary, graph)
            original = graph.read_bytes()
            result, report = call(self.binary, graph, "verify", {})
            self.assertFalse(result["isError"], report)
            self.assertEqual(len(report["function_checks"]), 2 * len(cases))
            self.assertTrue(all(c["passed"] for c in report["function_checks"]))

            for inputs in ((values, 1), (values, {"size": 1, "ignored": 2}), ([256], {"size": 1})):
                requirement = {"kind":"requirement", "statement":"Bad fixture", "targets":[client],
                               "inputs":inputs, "expected_result":255}
                result, _ = call(self.binary, graph, "apply", {"revision":1,"edits":[{"op":"insert","node":requirement}]})
                self.assertTrue(result["isError"])
                self.assertEqual(original, graph.read_bytes())

            exit_only = {"kind":"requirement", "statement":"Wrong domain", "targets":[client],
                         "inputs":[values], "exit_code":64}
            result, payload = call(self.binary, graph, "apply", {"revision":1,"edits":[{"op":"insert","node":exit_only}]})
            self.assertTrue(result["isError"])
            self.assertIn("invalid_library_input", [e["code"] for e in payload["diagnostics"]])
            self.assertEqual(original, graph.read_bytes())

    def test_writable_view_respects_the_c_capacity_and_uses_full_width_indices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()

            def write_result(name, params, destination, offset, value):
                written = e.node("let", name="written", ty="i32", value=e.integer(0))
                guarded = e.node("view_write_byte", view=destination, index=offset, value=value)
                update = e.node("set", binding=written, value=e.integer(1))
                then = e.node("block", statements=[update])
                other = e.node("block", statements=[])
                branch = e.node("if", condition=guarded, then_block=then, else_block=other)
                body = e.node("block", statements=[written, branch])
                return e.node("function", name=name, params=params, body=body, result=e.read(written), returns="i32")

            dst = e.node("parameter", name="destination", ty="byte_output")
            at = e.node("parameter", name="index", ty="size")
            value = e.node("parameter", name="value", ty="i32")
            target_expr = e.read(dst)
            store = write_result("put", [dst, at, value], target_expr, e.read(at), e.read(value))
            signature = {"params":["mutable_bytes","size","i32"], "returns":"i32"}
            binding = e.node("c_export", function=store, symbol="put", signature=signature)

            dest = e.node("parameter", name="destination", ty="byte_output")
            view = e.read(dest)
            length = e.node("view_len", view=view)
            capacity = e.node("function", name="capacity", params=[dest], body=e.node("block", statements=[]),
                              result=length, returns="size")
            capacity_export = e.node("c_export", function=capacity, symbol="capacity",
                                     signature={"params":["mutable_bytes"], "returns":"size"})

            src = e.node("parameter", name="source", ty="byte_view")
            dest2 = e.node("parameter", name="destination", ty="byte_output")
            first = e.node("view_byte", view=e.read(src), index=e.node("size", value=0))
            copy = write_result("copy_first", [src, dest2], e.read(dest2), e.node("size", value=0), first)
            e.node("c_export", function=copy, symbol="copy_first",
                   signature={"params":["const_bytes","mutable_bytes"], "returns":"i32"})
            apis = [store, capacity, copy]
            e.node("module", name="bytes", functions=apis, exports=apis)
            e.commit(self.binary, graph)
            original = graph.read_bytes()
            submit(self.binary, graph, [{"op":"compile","artifact":"dylib","output":str(root / library_name("libbytes"))}])
            (root / "client.c").write_text("""#include <stddef.h>
#include <stdint.h>
#include <sys/mman.h>
#include <stdio.h>
extern int32_t put(void *, size_t, size_t, int32_t);
extern size_t capacity(void *, size_t);
extern int32_t copy_first(const void *, size_t, void *, size_t);
int main(void) {
    unsigned char bytes[] = {7, 8, 9, 10};
    if (!put(bytes+1,2,0,255) || !put(bytes+1,2,1,0) ||
        put(bytes+1,2,2,14) || put(bytes+1,2,SIZE_MAX,14) ||
        put(bytes+1,2,0,-1) || put(bytes+1,2,1,256) ||
        put(NULL,0,0,14) || capacity(NULL,0) != 0 ||
        bytes[0] != 7 || bytes[1] != 255 || bytes[2] != 0 || bytes[3] != 10)
        return 1;
    if (!copy_first(bytes+1,2,bytes+2,2) || bytes[2] != 255 ||
        copy_first(NULL,0,bytes+2,2) || bytes[2] != 255 || bytes[3] != 10)
        return 2;
    size_t high = (size_t)UINT32_MAX + 1, n = high + 1;
    unsigned char *p = mmap(NULL,n,PROT_READ|PROT_WRITE,MIZUME_TEST_MAP_FLAGS,-1,0);
    if (p == MAP_FAILED) { perror("map full-width output"); return 3; }
    p[0] = 42;
    int ok = capacity(p,n) == n && put(p,n,high,231) && !put(p,n,n,1) &&
             p[0] == 42 && p[high] == 231;
    return munmap(p,n) || !ok;
}
""")
            for command in (["clang", "-std=c17", *MMAP_OPTIONS, "-O2", "-Wall", "-Werror", "client.c",
                              "-L.", "-lbytes", DYNAMIC_RPATH, "-o", "client"], [root / "client"]):
                code, _, err, _ = run(command, root, 30)
                self.assertEqual(code, 0, err)

            nodes = json.loads(original)["nodes"]
            for changes, expected in [
                ([dict(op="replace", id=target_expr, node=dict(kind="i32", value=0))], "type_mismatch"),
                ([dict(op="replace", id=binding, node=dict(nodes[str(binding)], signature={**signature,
                      "params":["const_bytes","size","i32"]}))], "invalid_c_export"),
                ([dict(op="replace", id=capacity, node=dict(nodes[str(capacity)], returns="byte_output")),
                  dict(op="replace", id=length, node=dict(kind="read", binding=dest)),
                  dict(op="remove", id=view), dict(op="remove", id=capacity_export)], "escaping_byte_view"),
            ]:
                reply, payload = call(self.binary, graph, "apply", {"revision":1,"edits":changes})
                self.assertTrue(reply["isError"], payload)
                self.assertIn(expected, [diagnostic["code"] for diagnostic in payload["diagnostics"]])
                self.assertEqual(graph.read_bytes(), original)

    def test_return_and_writable_outputs_are_verified_in_the_same_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()
            payload = e.node("parameter", name="payload", ty="byte_output")
            metadata = e.node("parameter", name="metadata", ty="byte_output")
            value = e.integer(65)
            data = e.node("view_write_byte", view=e.read(payload), index=e.node("size", value=0), value=value)
            note = e.node("view_write_byte", view=e.read(metadata), index=e.node("size", value=0), value=e.integer(2))
            first = e.node("let", name="data_written", ty="bool", value=data)
            second = e.node("let", name="metadata_written", ty="bool", value=note)
            body = e.node("block", statements=[first, second])
            api = e.node("function", name="emit", params=[payload, metadata], body=body,
                         result=e.integer(0), returns="i32")
            other = e.function("unrelated", [], e.integer(7))
            e.node("module", name="output", functions=[api, other], exports=[api, other])

            def output(initial, expected):
                return {"output":{"initial":initial,"expected":expected}}

            template = {"kind":"requirement", "targets":[api], "expected_result":0, "retained":True}
            saved = {**template, "statement":"Keep both results of one call", "inputs":[
                output([13, 14], [65, 14]), output([13, 14], [2, 14]),
            ]}
            case = e.node(**saved)
            e.node(**template, statement="An empty capacity has no writes",
                   inputs=[output([], []), output([], [])])
            e.node("requirement", statement="Mixed pure and writable calls in one driver", targets=[other], expected_result=7)
            unchecked = e.node(**template, statement="Only the second buffer is part of this result",
                               inputs=[{"output":{"initial":[13, 14]}}, output([13, 14], [2, 14])])
            e.node(**template, statement="Both buffers are scratch space",
                   inputs=[{"output":{"initial":[]}}, {"output":{"initial":[13, 14]}}])
            e.commit(self.binary, graph)
            original = graph.read_bytes()
            (root / "base.spg.json").write_bytes(original)

            reply, checked = call(self.binary, graph, "verify", {})
            self.assertFalse(reply["isError"], checked)
            values = checked["function_checks"]
            self.assertTrue(all(row["passed"] for row in values))
            self.assertEqual(values[0]["outputs"], [{"argument":0,"bytes":2},{"argument":1,"bytes":2}])
            self.assertEqual(values[1]["outputs"], [{"argument":0,"bytes":0},{"argument":1,"bytes":0}])
            self.assertNotIn("outputs", values[2])
            self.assertEqual(values[3]["outputs"], [{"argument":1,"bytes":2}])
            self.assertNotIn("outputs", values[4])

            reply, compact = call(self.binary, graph, "nodes", {"ids":[case,unchecked],"file_sizes_only":True})
            self.assertFalse(reply["isError"], compact)
            self.assertEqual(compact["nodes"][0]["node"]["inputs"], [{"output_bytes":2},{"output_bytes":2}])
            self.assertEqual(compact["nodes"][1]["node"]["inputs"],
                             [{"output_bytes":2,"output_checked":False},{"output_bytes":2}])

            edit = dict(op="replace",id=value,node=dict(kind="i32",value=66))
            reply, failure = call(self.binary, graph, "apply", {"revision":1,"verify":True,"edits":[edit]})
            self.assertTrue(reply["isError"], failure)
            error, = failure["diagnostics"]
            self.assertEqual(error["code"], "function_example_failed")
            observation = error["function_result"]
            self.assertEqual(observation["actual"], observation["expected"])
            difference = {"index":0,"actual":66,"expected":65}
            self.assertEqual(observation["outputs"][0]["first_difference"], difference)
            self.assertEqual(graph.read_bytes(), original)

            changed = {**saved, "inputs":[output([13, 14], [66, 14]), saved["inputs"][1]]}
            reply, receipt = call(self.binary, graph, "apply", {"revision":1,"verify":True,"edits":[
                edit, dict(op="set_requirement_retained", id=case, retained=False),
                dict(op="replace",id=case,node=changed),
            ]})
            self.assertFalse(reply["isError"], receipt)
            reply, review = call(self.binary, graph, "review", {
                "base":"base.spg.json","section":"prior_examples","compare_baseline":True,
            })
            self.assertFalse(reply["isError"], review)
            compared, = review["items"]
            self.assertEqual(compared["comparison"], "regression")
            self.assertEqual(compared["observation"]["outputs"][0]["first_difference"], difference)
            self.assertTrue(all("first_difference" not in row for row in compared["baseline"]["observation"]["outputs"]))

            bad = {**saved, "inputs":[output([13, 14], [66]), saved["inputs"][1]]}
            reply, rejected = call(self.binary, graph, "apply", {"revision":2,"edits":[dict(op="insert",node=bad)]})
            self.assertTrue(reply["isError"], rejected)
            self.assertEqual(rejected["diagnostics"][0]["code"], "invalid_output_fixture")

    def test_native_object_calls_a_typed_foreign_symbol(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()
            signature = dict(params=["const_bytes","mutable_bytes","u32"],returns="size")
            binding = e.node("c_import",symbol="host_transform",signature=signature)
            params = [e.node("parameter",name=name,ty=ty) for name,ty in
                      (("input","byte_view"),("output","byte_output"),("mask","i32"))]
            arguments = [e.read(p) for p in params]
            foreign = e.node("unsafe_c_call", **{"import":binding,"args":arguments})
            convert = e.node("function",name="convert",params=params,
                             body=e.node("block",statements=[]),returns="size",result=foreign)
            pure = e.function("pure", [], e.integer(9))
            e.node("module",name="ffi",functions=[convert,pure],exports=[convert,pure])
            e.node("c_export",symbol="convert",function=convert,signature=signature)
            policy = e.node("requirement",statement="The effect of an external call needs separate verification",
                            targets=[convert],allowed_file_effects=[])
            e.node("requirement",statement="An unrelated native example can run",targets=[pure],expected_result=9)
            e.commit(self.binary,graph)
            original = graph.read_bytes()
            reply, overview = call(self.binary,graph,"overview",dict(names=["convert"],include_file_effects=True))
            self.assertFalse(reply["isError"],overview)
            self.assertEqual(overview["roots"][0]["file_effects"]["external_call"],
                             {"function":convert,"operation":foreign})
            reply, verified = call(self.binary,graph,"verify",{})
            self.assertFalse(reply["isError"],verified)
            self.assertEqual(verified["pending_file_effects"][0]["requirement"],policy)
            example = dict(kind="requirement",statement="Test the native dependent API",targets=[convert],
                           inputs=[[1],{"output":{"initial":[0]}},-1],expected_result={"size":1})
            reply, refused = call(self.binary,graph,"apply",dict(revision=1,verify=True,
                                   edits=[dict(op="insert",node=example)]))
            self.assertTrue(reply["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"external_link_required")
            self.assertEqual(graph.read_bytes(),original)
            reply, unlinked = call(self.binary,graph,"build",dict(artifact="dylib",output=library_name("ffi")))
            self.assertTrue(reply["isError"],unlinked)
            self.assertEqual(unlinked["diagnostics"][0]["code"],"external_link_required")
            mismatch = dict(op="replace",id=arguments[0],node=dict(kind="read",binding=params[1]))
            reply, invalid = call(self.binary,graph,"apply",dict(revision=1,edits=[mismatch]))
            self.assertTrue(reply["isError"],invalid)
            self.assertEqual(invalid["diagnostics"][0]["code"],"type_mismatch")
            self.assertEqual(graph.read_bytes(),original)

            reply, built = call(self.binary,graph,"build",dict(artifact="object",output="mizume.o"))
            self.assertFalse(reply["isError"],built)
            for artifact, name in (("c_header","api.h"),("c_import_header","shim.h")):
                reply, header = call(self.binary,graph,"build",dict(artifact=artifact,output=name))
                self.assertFalse(reply["isError"],header)
                self.assertEqual(header["revision"],1)
            self.assertNotIn("host_transform",(root / "api.h").read_text())
            self.assertNotIn(" convert(",(root / "shim.h").read_text())
            host = root / "host.c"
            host.write_text("""#include "api.h"
#include "shim.h"
size_t host_transform(const void *input, size_t length, void *output, size_t capacity, uint32_t mask) {
    if (length > capacity) return 0;
    for (size_t i = 0; i < length; ++i)
        ((uint8_t *)output)[i] = ((const uint8_t *)input)[i] ^ (uint8_t)mask;
    return length;
}
int main(void) {
    const uint8_t input[] = {1, 7, 128};
    uint8_t output[] = {0, 0, 0, 0, 42};
    return convert(input,3,output,4,UINT32_MAX) != 3 || output[0] != 254 || output[1] != 248 ||
           output[2] != 127 || output[3] != 0 || output[4] != 42 || convert(NULL,0,NULL,0,0) != 0;
}
""")
            for command in (["clang", "-std=c17", "-O2", "-Wall", "-Werror", "host.c", "mizume.o", "-o", "client"],
                            ["clang++", "-std=c++17", "-O2", "-Wall", "-Werror", "-x", "c++", "host.c", "-x", "none",
                             "mizume.o", "-o", "cpp-client"],
                            [root / "cpp-client"],
                            [root / "client"]):
                code, _, error, _ = run(command,root,30)
                self.assertEqual(code,0,error)
            host.write_text(host.read_text().replace("uint32_t mask", "int32_t mask"))
            code, _, error, _ = run(["clang","-std=c17","-fsyntax-only",host],root,30)
            self.assertNotEqual(code,0)
            self.assertIn("conflicting types for 'host_transform'",error)
            self.assertEqual(graph.read_bytes(),original)

    def test_borrowed_record_keeps_two_slices_and_owned_data_tied_to_one_argument(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / "column-borrows.spg.json"
            e = GraphEdits()
            head = e.node("record_field", name="head", ty="byte_view")
            tail = e.node("record_field", name="tail", ty="byte_view")
            split = e.node("record_field", name="split", ty="size")
            record = e.node("record_type", name="Columns", fields=[head, tail, split])
            columns = {"borrowed_record": record}
            row = e.node("parameter", name="row", ty="byte_view")
            unrelated = e.node("parameter", name="unrelated", ty="byte_view")
            comma = e.node("view_find", view=e.read(row), start=e.node("size", value=0),
                           ranges=[[44, 44]])
            separator = e.node("let", name="separator", ty="size", value=comma)
            first = e.node("view_slice", view=e.read(row), start=e.node("size", value=0),
                           end=e.read(separator))
            tail_source = e.read(row)
            second = e.node("view_slice", view=tail_source,
                            start=e.binary("size_add", e.read(separator), e.node("size", value=1)),
                            end=e.node("view_len", view=e.read(row)))
            parsed = e.node("record_value", record=record, fields=[
                dict(field=head, value=first), dict(field=tail, value=second),
                dict(field=split, value=e.read(separator))])
            decode = e.node("function", name="decode", params=[row, unrelated], returns=columns,
                            borrows_from=row, body=e.node("block", statements=[separator]), result=parsed)

            forwarded = e.node("parameter", name="row", ty="byte_view")
            bundled = e.node("let", name="reborrowed", ty=columns, value=e.node(
                "call", function=decode, args=[e.read(forwarded), e.read(forwarded)]))
            first_from_bundle = e.node("record_get", value=e.read(bundled), field=head)
            reborrow = e.node("function", name="head_of", params=[forwarded], returns="byte_view",
                              borrows_from=forwarded, body=e.node("block", statements=[bundled]),
                              result=first_from_bundle)

            expected = [e.node("parameter", name=name, ty="byte_view")
                        for name in ("row", "head", "tail")]
            input_row, expected_head, expected_tail = expected
            encoded = e.node("call", function=decode,
                             args=[e.read(input_row), e.read(expected_tail)])
            bundle = e.node("let", name="columns", ty=columns, value=encoded)
            marker = e.node("record_get", value=e.read(bundle), field=split)
            first_view = e.node("call", function=reborrow, args=[e.read(input_row)])
            second_view = e.node("record_get", value=e.read(bundle), field=tail)
            length_matches = e.binary("size_equal", marker, e.node("view_len", view=e.read(expected_head)))
            fields_match = e.binary("and",
                                    e.node("view_equal", left=first_view, right=e.read(expected_head)),
                                    e.node("view_equal", left=second_view, right=e.read(expected_tail)))
            check = e.node("function", name="check", params=expected, returns="bool",
                           body=e.node("block", statements=[bundle]),
                           result=e.binary("and", length_matches, fields_match))
            e.node("module", name="columns", functions=[decode, reborrow, check], exports=[decode, check])
            for whole, before, after in ((b"", b"", b""), (b"one,two", b"one", b"two"),
                                         (b"a\0,b\xff", b"a\0", b"b\xff"), (b"x", b"x", b"")):
                e.node("requirement", statement="The two views and delimiter agree",
                       targets=[check], retained=True, inputs=[list(whole), list(before), list(after)],
                       expected_result=True)
            e.commit(self.binary, graph)
            reply, verified = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], verified)
            self.assertEqual(verified["native_checks"], 4)

            saved = graph.read_bytes()
            reply, refused = call(self.binary, graph, "apply", dict(revision=1, edits=[
                dict(op="replace", id=tail_source, node=dict(kind="read", binding=unrelated))]))
            self.assertTrue(reply["isError"], refused)
            self.assertIn(("borrowed_return_origin", second),
                          [(error["code"], error["node"]) for error in refused["diagnostics"]])
            self.assertEqual(graph.read_bytes(), saved)

            changes = GraphEdits(revision=1, next_id=e.next_id)
            local = changes.node("byte_buffer", name="local_buffer")
            borrowed = changes.node("buffer_view", buffer=local)
            packed = changes.node("call", function=decode,
                                  args=[borrowed, changes.node("byte_view_literal", bytes=[])])
            stored = changes.node("let", name="escaped_local", ty=columns, value=packed)
            changes.node("function", name="escapes", params=[], returns="i32",
                         body=changes.node("block", statements=[local, stored]), result=changes.integer(0))
            reply, refused = call(self.binary, graph, "apply",
                                  dict(revision=1, edits=changes.requests[1:]))
            self.assertTrue(reply["isError"], refused)
            self.assertIn(("escaping_buffer_view", borrowed),
                          [(error["code"], error["node"]) for error in refused["diagnostics"]])
            self.assertEqual(graph.read_bytes(), saved)

            changes = GraphEdits(revision=1, next_id=e.next_id)
            input_view = changes.node("parameter", name="line", ty="byte_view")
            state = changes.node("parameter", name="previous", ty=columns)
            byte = changes.node("parameter", name="byte", ty="i32")
            source = changes.node("call", function=decode,
                                  args=[changes.read(input_view), changes.node("byte_view_literal", bytes=[])])
            fold = changes.node("fold_view", state=state, byte=byte, initial=source,
                                view=changes.read(input_view), update=changes.read(state))
            temporary = changes.node("let", name="temporary", ty=columns, value=fold)
            changes.node("function", name="stores_in_fold", params=[input_view], returns="i32",
                         body=changes.node("block", statements=[temporary]), result=changes.integer(0))
            reply, refused = call(self.binary, graph, "apply", dict(revision=1, edits=changes.requests[1:]))
            self.assertTrue(reply["isError"], refused)
            self.assertIn(("invalid_fold_binding", state),
                          [(error["code"], error["node"]) for error in refused["diagnostics"]])
            self.assertEqual(graph.read_bytes(), saved)

            check_body = json.loads(saved)["nodes"][str(check)]["body"]
            next_id = e.next_id
            reply, refused = call(self.binary, graph, "apply", dict(revision=1, edits=[
                dict(op="insert", node=dict(kind="read", binding=bundle)),
                dict(op="insert", node=dict(kind="set", binding=bundle, value=next_id)),
                dict(op="replace", id=check_body,
                     node=dict(kind="block", statements=[bundle, next_id + 1])),
            ]))
            self.assertTrue(reply["isError"], refused)
            self.assertIn("immutable_binding", {error["code"] for error in refused["diagnostics"]})
            self.assertEqual(graph.read_bytes(), saved)

            moved = json.loads(saved)
            moved["nodes"][str(head)]["name"] = "renamed"
            new_provider = graph.parent / "new-provider.spg.json"
            new_provider.write_text(json.dumps(moved))
            client = graph.parent / "client.spg.json"

            def pin(path):
                return dict(snapshot=path.name, sha256=sha256(path.read_bytes()).hexdigest())

            reply, imported = call(self.binary, client, "apply", dict(revision=0, edits=[
                dict(op="import_module", module="columns", **pin(graph))]))
            self.assertFalse(reply["isError"], imported)
            before = client.read_bytes()
            reply, refused = call(self.binary, client, "apply", dict(revision=1, edits=[
                dict(op="update_module", module="columns",
                     **{"from": pin(graph), "to": pin(new_provider)})]))
            self.assertTrue(reply["isError"], refused)
            self.assertIn("module_api_changed", {error["code"] for error in refused["diagnostics"]})
            self.assertEqual(client.read_bytes(), before)
