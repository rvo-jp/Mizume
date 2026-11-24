"""Round-trip borrowed bytes across the real C ABI, including full-width indices."""
import json
from pathlib import Path
import tempfile
import unittest

from api_migration import ARTIFACTS, GraphEdits, ROOT, run, submit
from literal_repair_replay import call


class ByteViewTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def test_checked_reads_and_persisted_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph = root / ARTIFACTS["coctra"]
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
            funcs = [byte, length, increment, word]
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
            submit(self.binary, graph, [{"op":"compile","artifact":"dylib","output":str(root / "libbytes.dylib")}])
            client = root / "client.c"
            client.write_text("""#include <stddef.h>
#include <stdint.h>
#include <sys/mman.h>
extern int32_t get_byte(const void *, size_t, size_t);
extern size_t length(const void *, size_t);
extern size_t next(size_t);
extern uint32_t word(const void *, size_t, size_t);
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
    size_t high = (size_t)UINT32_MAX + 1, n = high + 1;
    unsigned char *p = mmap(NULL,n,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
    if (p == MAP_FAILED) return 2;
    p[0]=42; p[high]=231;
    int ok = word(p,n,high-3)==UINT32_C(0xe7000000) && word(p,n,high-2)==(uint32_t)-31 &&
             length(p,n)==n && get_byte(p,n,high)==231 && get_byte(p,n,n)==-1;
    return munmap(p,n) || !ok;
}
""")
            for command in (["clang", "-std=c17", "-D_DARWIN_C_SOURCE", "-O2", "-Wall", "-Werror", client,
                              "-L.", "-lbytes", "-Wl,-rpath,@loader_path", "-o", "client"], [root / "client"]):
                code, _, err, _ = run(command, root, 30)
                self.assertEqual(code, 0, err)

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

    def test_reopened_native_examples_and_dependency_substitution(self):
        with tempfile.TemporaryDirectory() as tmp:
            graph = Path(tmp).resolve() / ARTIFACTS["coctra"]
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
