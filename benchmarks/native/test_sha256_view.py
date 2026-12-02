"""Check the shared SPG SHA-256 view against independent digests."""

from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, regression_binary


class Sha256ViewTests(unittest.TestCase):
    def test_borrowed_subranges_match_an_independent_digest(self):
        binary = regression_binary()
        with TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            standard = work / "sha256.spg.json"
            copyfile(ROOT / "stdlib" / standard.name, standard)
            graph = work / "verify.spg.json"
            edits = []
            for name, expected in (
                ("sha256", "bce9b37b4614a60ce62c23e18c823b74be190e4989860f377433e538ce0ce54e"),
                ("sha256_approval", "a04e5900485f1cb667f0493885f3f0c658db0abe58bad92eb14e56b039e894d5"),
                ("sha256_view", None),
            ):
                reply, pin = call(binary, standard, "overview", {"view": "module_pin", "module": name})
                self.assertFalse(reply["isError"], pin)
                if expected is not None:
                    self.assertEqual(pin["sha256"], expected)
                if name != "sha256":
                    edits.append({"op": "import_module", "snapshot": standard.name, "module": name,
                                  "scope": "module", "sha256": pin["sha256"]})
            reply, imported = call(binary, graph, "apply", {"revision": 0, "edits": edits})
            self.assertFalse(reply["isError"], imported)
            data = json.loads(graph.read_text())
            ids = {node.get("name"): int(id_) for id_, node in data["nodes"].items() if node["kind"] == "function"}

            e = GraphEdits(data["revision"], data["next_id"])
            source, digest = [e.node("parameter", name=name, ty="byte_view") for name in ("source", "digest")]
            length = e.node("view_len", view=e.read(source))
            bounds = e.binary("size_subtract", length, e.node("size", value=1))
            view = e.node("view_slice", view=e.read(source), start=e.node("size", value=1), end=bounds)
            state = e.node("call", function=ids["sha256_hash_view"], args=[view])
            reference = e.node("call", function=ids["parse_expected_digest"], args=[e.read(digest)])
            checked = e.node("call", function=ids["digest_matches"], args=[state, reference])
            verify = e.node("function", name="verify_subrange", params=[source, digest], returns="bool",
                            body=e.node("block", statements=[]), result=checked)
            e.node("module", name="digest_check", functions=[verify], exports=[verify])
            for count in (0, 1, 55, 56, 63, 64, 65, 128, 129):
                sample = bytes(range(count))
                approved = sha256(sample).hexdigest().encode("ascii")
                for expected in (True, False):
                    comparison = approved if expected else b"0" * 64
                    e.node("requirement", statement="Approve exactly the borrowed subrange",
                           targets=[verify], retained=True, expected_result=expected,
                           inputs=[list(b"\xff" + sample + b"\xfe"), list(comparison)])
            for split in (63, 64):
                source, digest = [e.node("parameter", name=name, ty="byte_view") for name in ("source", "digest")]
                length = e.node("view_len", view=e.read(source))
                first = e.node("view_slice", view=e.read(source), start=e.node("size", value=0),
                               end=e.node("size", value=split))
                second = e.node("view_slice", view=e.read(source), start=e.node("size", value=split), end=length)
                absorb = ids["sha256_absorb_view"]
                first_state = e.node("call", function=absorb, args=[e.node("call", function=ids["sha256_start"], args=[]), first])
                unchanged = e.node("call", function=absorb,
                                   args=[first_state, e.node("byte_view_literal", bytes=[])])
                combined = e.node("call", function=absorb, args=[unchanged, second])
                reference = e.node("call", function=ids["parse_expected_digest"], args=[e.read(digest)])
                compared = e.node("call", function=ids["digest_matches"], args=[combined, reference])
                verify = e.node("function", name=f"verify_split_{split}", params=[source, digest],
                                returns="bool", body=e.node("block", statements=[]), result=compared)
                e.node("module", name=f"digest_split_{split}", functions=[verify], exports=[verify])
                for count in (64, 65, 128, 129):
                    sample = bytes(range(count))
                    approved = sha256(sample).hexdigest().encode("ascii")
                    e.node("requirement", statement="Check a digest separated by an empty input view",
                           targets=[verify], retained=True, expected_result=split == 64,
                           inputs=[list(sample), list(approved)])
            e.commit(binary, graph)
            reply, verified = call(binary, graph, "verify", {"strict": True, "summary": True})
            self.assertFalse(reply["isError"], verified)
            self.assertEqual(verified["native_checks"], 26)
