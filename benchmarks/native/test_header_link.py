"""Check real linkage without executing constructors or accepting header-only definitions."""

from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name


class HeaderLinkTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_link_probes_an_existing_library_without_executing_it(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            header = root / "approved.h"
            header.write_text("""
void set_option(int enabled);
unsigned long long get_version(void);
void missing_option(int enabled);
int abs(int value);
static inline int only_inline(int value) { return value; }
""")
            source = root / "published.c"
            marker = root / "library-was-loaded"
            source.write_text(f"""
#include <stdio.h>

__attribute__((constructor)) static void mark_load(void) {{
    FILE *opened = fopen({json.dumps(str(marker))}, "wb");
    if (opened) fclose(opened);
}}

void set_option(int enabled) {{ (void) enabled; }}
unsigned long long get_version(void) {{ return 17ULL; }}
void misspelled_option(int enabled) {{ (void) enabled; }}
""")
            library = root / library_name("published")
            run(["clang", "-std=c17", *SHARED_COMPILER_OPTIONS, source, "-o", library],
                check=True, timeout=20, capture_output=True)

            def check(symbols, *artifact):
                result = run([self.binary, "check-header-link", header, *artifact, *symbols],
                             cwd=root, timeout=20, capture_output=True)
                self.assertTrue(result.stdout, result.stderr)
                self.assertFalse(marker.exists())
                return result.returncode, json.loads(result.stdout)

            names = ("set_option", "get_version")
            code, accepted = check(names, library)
            self.assertEqual(code, 0, accepted)
            self.assertEqual(accepted["linked_symbols"], list(names))
            self.assertEqual(accepted["header_sha256"], sha256(header.read_bytes()).hexdigest())
            self.assertEqual(accepted["library_sha256"], sha256(library.read_bytes()).hexdigest())

            manifest = root / "approved-bundle.json"
            manifest.write_text(json.dumps(dict(format=1, library=library.name,
                                                files={library.name: accepted["library_sha256"]})))
            code, bundled = check(names, "--bundle", manifest)
            self.assertEqual(code, 0, bundled)
            self.assertIn("runtime_bundle_sha256", bundled)

            for missing in ("missing_option", "only_inline", "abs"):
                with self.subTest(missing=missing):
                    code, refused = check((*names, missing), library)
                    self.assertEqual(code, 1, refused)
                    [diagnostic] = refused["diagnostics"]
                    self.assertEqual(diagnostic["code"], "c_header_link_failed")
                    self.assertIn(missing, diagnostic["message"])
            code, refused = check(("misspelled_option",), library)
            self.assertEqual(code, 1, refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "c_header_probe_failed")
