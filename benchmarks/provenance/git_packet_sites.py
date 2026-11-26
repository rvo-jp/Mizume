"""Resolve paired reads and writes in the program identified by a packet-only comparison."""
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from git_report_codec import c_function, report_writer
from git_report_contract import BUILD

DEBUG_BUILD = [v for v in BUILD if not v.startswith("CFLAGS=")] + ["CFLAGS=-O1 -g -fno-omit-frame-pointer"]

# Append return PCs to the same trace record as the payload. Keep offsets
# relative to the image (ASLR), and resolve them only after the child exits.
FRAMES = r'''
	if (getenv("MIZUME_PACKET_ROLE") &&
	    !strcmp(get_trace_prefix(), getenv("MIZUME_PACKET_ROLE"))) {
		void *frames[48];
		Dl_info image, frame;
		int count = backtrace(frames, ARRAY_SIZE(frames));
		if (!dladdr((void *)packet_trace_identity, &image))
			die("cannot resolve packet tracer");
		strbuf_setlen(&out, out.len - 1);
		strbuf_addf(&out, "\timage=%s\tframes=", image.dli_fname);
		for (i = 0; i < count; i++)
			if (dladdr(frames[i], &frame) && frame.dli_fbase == image.dli_fbase)
				strbuf_addf(&out, "%lx,", (unsigned long)frames[i] - (unsigned long)image.dli_fbase - 1);
		strbuf_addch(&out, '\n');
	}
'''


def build_observer(tree):
    file = tree / "pkt-line.c"
    old = file.read_text()
    anchor = "\ttrace_strbuf(&trace_packet, &out);"
    if old.count(anchor) != 1 or '#include "cache.h"' not in old:
        raise ValueError("unsupported packet trace sink")
    file.write_text(old.replace('#include "cache.h"', '#include "cache.h"\n#include <dlfcn.h>\n#include <execinfo.h>')
                    .replace(anchor, FRAMES + anchor))
    subprocess.run(["make", "-s", "-j8", *DEBUG_BUILD, "all"], cwd=tree, check=True, stdout=2)
    subprocess.run(["dsymutil", tree / "git"], check=True)


def events(path):
    rows = []
    for line in path.read_text().splitlines():
        if "\tframes=" not in line:
            continue
        m = re.fullmatch(r"packet:\s+\S+([<>]) (.*?)\timage=(.+?)\tframes=([0-9a-f,]+)", line)
        if not m:
            raise ValueError(line)
        image = Path(m[3]).resolve()
        rows.append((m[1], m[2], image, tuple(m[4].rstrip(",").split(","))))
    if not rows:
        raise ValueError("no instrumented packets for the inferred role")
    return rows


def caller(tree, row, cache):
    _, _, image, frames = row
    if not image.is_relative_to(tree):
        raise ValueError("stack outside the measured build: " + str(image))
    key = image, frames
    if key not in cache:
        out = subprocess.check_output(["atos", "-o", image, "-offset", "-i", "-fullPath",
                                       *["0x" + pc for pc in frames]], text=True)
        stack = []
        for function, path, _ in re.findall(r"^(.+?) \(in [^)]*\) \((.+?):(\d+)\)$", out, re.M):
            source = Path(path)
            if source.is_relative_to(tree):
                stack.append((source.relative_to(tree).as_posix(), function))
        if not stack:
            raise ValueError("unresolved binary; matching debug symbols required")
        # The first project frame is the shared trace implementation. Retain
        # the nearest project caller outside that translation unit.
        cache[key] = next((f"{f} / {name}" for f, name in stack if f != stack[0][0]), None)
        if cache[key] is None:
            raise ValueError(stack)
    return cache[key]


def locations(tree, captured, pairs):
    counts, cache = Counter(), {}
    for i, j in pairs:
        a, b = captured[i], captured[j]
        reads = [[(n, row) for n, row in enumerate(trace) if row[0] == "<"] for trace in (a,b)]
        words = [[row[1] for _, row in side] for side in reads]
        observed = set()
        for tag, a0, a1, b0, b1 in SequenceMatcher(None, *words, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            for side, trace, lo, hi in ((reads[0],a,a0,a1), (reads[1],b,b0,b1)):
                for n, row in side[lo:hi]:
                    after = next((r for r in trace[n+1:] if r[0] == ">"), None)
                    if after:
                        observed.add((caller(tree, row, cache), caller(tree, after, cache)))
        if not observed:
            raise ValueError(("no downstream write", i,j))
        counts.update(observed)
    return [dict(read=r, next_write=w, pairs=n) for (r,w),n in sorted(counts.items())]


def negotiate(source, old_function, writer, requested_capability):
    # Follow the observed writer back to its existing request flag. These
    # matchers cover the pinned C idioms, not arbitrary control flow.
    fn = re.match(r"static void (\w+)\(", old_function)[1]
    (guard, args), = re.findall(r"if \((\w+)\)\s*" + re.escape(fn) + r"\(([^;]+?)\);", source)
    wire, = re.findall(r'if \(parse_feature_request\(feature_list, "([^"]+)"\)\)\s*' +
                       re.escape(guard) + r" = 1;", source)
    field = "extended_" + guard
    result = source
    substitutions = [
        (r"(static int " + guard + r";)", r"\1\nstatic int " + field + ";"),
        (r'(strbuf_addstr\(&cap,\s*"[^"]*?\b)' + re.escape(wire) + r'(?= )',
         r"\g<1>" + wire + " " + requested_capability),
        (r'(if \(parse_feature_request\(feature_list, "' + re.escape(wire) + r'"\)\)\s*' + guard + r' = 1;)',
         r'\1\n\t\t\tif (parse_feature_request(feature_list, "' + requested_capability +
         r'"))\n\t\t\t\t' + field + " = 1;"),
        (r"if \(" + guard + r"\)(\s*" + fn + r"\(" + re.escape(args) + r"\);)",
         "if (" + field + ")\n\t\t\treport_v2(" + args + ");\n\t\telse if (" + guard + r")\1"),
    ]
    for pattern, replacement in substitutions:
        result, n = re.subn(pattern, replacement, result)
        if n != 1:
            raise ValueError(("ambiguous capability insertion", pattern, n))
    return result.replace(old_function, old_function + "\n\n" + writer)


def build_senders(parent, work, site, requested_capability):
    file_name, fn = site.split(" / ")
    file = parent / file_name
    original = file.read_text()
    old = c_function(original, f"static void {fn}(")
    writer, _ = report_writer(original, (parent / "remote.h").read_text())
    unconditional = writer.replace("static void report_v2(", f"static void {fn}(", 1)
    variants = {"unconditional": original.replace(old, unconditional),
                "negotiated": negotiate(original, old, writer, requested_capability)}
    binaries = {}
    # Keep the original object and image (including its debug UUID). Force
    # both rebuilds even on make versions with one-second timestamps.
    executable = parent / "git"
    obj = file.with_suffix(".o")
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        saved = Path(tmp)
        executable.rename(saved / "git")
        try:
            obj.rename(saved / "receive-pack.o")
            try:
                for label, source in variants.items():
                    obj.unlink(missing_ok=True)
                    executable.unlink(missing_ok=True)
                    file.write_text(source)
                    subprocess.run(["make", "-s", "-j8", *DEBUG_BUILD, "git"], cwd=parent, check=True, stdout=2)
                    target = work / label / "git"
                    target.parent.mkdir()
                    shutil.copy2(executable, target)
                    binaries[label] = target
            finally:
                file.write_text(original)
                (saved / "receive-pack.o").replace(obj)
        finally:
            (saved / "git").replace(executable)
    return binaries
