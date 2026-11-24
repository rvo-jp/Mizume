"""Compare request-only lexical retrieval with upstream edit locations in two discovery projects."""
import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import tarfile

CODE = {".rs", ".h", ".cc", ".hpp", ".cpp", ".c"}
SOURCE = CODE | {".md", ".rst"}
WORDS = re.compile(r"(?:--)?[A-Za-z][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)*")


def tokens(s):
    for term in WORDS.findall(s):
        yield term.lower()
        for part in re.split(r"[-_]+|(?<=[a-z])(?=[A-Z])", term):
            if len(part) > 1 and part != term:
                yield part.lower()


def sources(archive, revision):
    files = {}
    with tarfile.open(archive, "r:gz") as tar:
        for entry in tar:
            top, _, name = entry.name.partition("/")
            if not top.endswith("-" + revision):
                raise ValueError("unexpected archive root")
            if entry.isfile() and Path(name).suffix in SOURCE:
                files[name] = tar.extractfile(entry).read().decode(errors="replace").splitlines()
    return files


@dataclass(frozen=True)
class Passage:
    path: str
    start: int
    end: int
    size: int


def ranking(files, request):
    query = set(tokens(request))
    docs, df = [], Counter()
    for path, lines in sorted(files.items()):
        for start in range(0, len(lines), 12):
            end = min(start+16, len(lines))
            body = "\n".join(lines[start:end])
            payload = f"{path}:{start+1}-{end}\n{body}\n"
            words = list(tokens(path + "\n" + body))
            freq = Counter(w for w in words if w in query)
            docs.append((Passage(path, start+1, end, len(payload.encode())), len(words), freq))
            df.update(freq.keys())
    count = len(docs)
    mean_len = sum(length for _, length, _ in docs) / count
    idf = {w: math.log(1 + (count-n+0.5)/(n+0.5)) for w,n in df.items()}
    ranks = []
    for loc, length, freq in docs:
        denom = 1.2*(0.25+0.75*length/mean_len)
        score = sum(idf[w]*n*2.2/(n+denom) for w,n in freq.items())
        if score:
            ranks.append((-score, loc))
    return [loc for _,loc in sorted(ranks, key=lambda r:(r[0],r[1].path,r[1].start))]


def select(ranks, budget):
    chosen = []
    for loc in ranks:
        if loc.size <= budget and all(c.path != loc.path or c.end < loc.start or loc.end < c.start for c in chosen):
            chosen.append(loc)
            budget -= loc.size
    return chosen


def targets(patch, files):
    """Match every preimage context/deletion against the base. Score each source hunk once."""
    raw = []
    path = None
    lines = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            path = lines = None
        elif lines is None and line.startswith("--- "):
            old = line[4:]
            path = old[2:] if old.startswith("a/") and Path(old).suffix in CODE else None
        elif path is not None and line.startswith("@@ "):
            start = int(re.match(r"@@ -(\d+)", line)[1])
            lines = []
            raw.append((path, start, lines))
        elif lines is not None and line[:1] in {" ", "-", "+"}:
            lines.append(line)
    hunks = []
    offsets = 0
    for path, start, lines in raw:
        source = files[path]
        old_lines = [line[1:] for line in lines if line[0] != "+"]
        if not old_lines:
            raise ValueError("cannot map an insertion without context")
        if source[start-1:start-1+len(old_lines)] != old_lines:
            matches = [i+1 for i,line in enumerate(source) if line == old_lines[0]
                       and source[i:i+len(old_lines)] == old_lines]
            if len(matches) != 1:
                raise ValueError(f"ambiguous or absent preimage {path}:{start}")
            start, = matches
            offsets += 1
        pos = start
        anchors = set()
        for line in lines:
            if line[0] == "+":
                anchors.update(i for i in (pos-1,pos) if 1 <= i <= len(source))
            else:
                if line[0] == "-":
                    anchors.add(pos)
                pos += 1
        hunks.append((path, anchors))
    if not hunks or any(not anchors for _,anchors in hunks):
        raise ValueError("inspect unmapped edits")
    return hunks, offsets


def report(root):
    result = []
    for name in ("bat","fmt"):
        dataset = json.loads((root / f"{name}-tasks.json").read_bytes())
        if dataset["partial"] or len(dataset["rows"]) != dataset["num_rows_total"]:
            raise ValueError("incomplete project")
        for row in dataset["rows"]:
            task = row["row"]
            revision = task["base_commit"]
            files = sources(root / (revision+".tar.gz"), revision)
            request = task["problem_statement"]
            product = {name:lines for name,lines in files.items()
                       if name.startswith(("src/", "include/")) and Path(name).suffix in CODE}
            full = ranking(files, request)
            # Restrict to the shipped code and give the issue title a separate vote:
            # full bug-report templates and quoted manuals often retrieve themselves.
            fused = Counter()
            for query in (request, request.splitlines()[0]):
                for i, loc in enumerate(ranking(product, query), 1):
                    fused[loc] += 1 / (60 + i)
            scoped = sorted(fused, key=lambda c: (-fused[c], c.path, c.start))
            hunks, offsets = targets(task["patch"], files)
            budgets = {}
            for mode, ranks in (("all",full), ("product",scoped)):
                budgets[mode] = {}
                for budget in (1024,4096):
                    passages = select(ranks, budget)
                    hit = [any(c.path == path and any(c.start <= i <= c.end for i in anchors) for c in passages)
                           for path,anchors in hunks]
                    budgets[mode][budget] = dict(hits=sum(hit), bytes=sum(c.size for c in passages),
                                                 passages=[[c.path,c.start,c.end] for c in passages])
            result.append(dict(id=task["instance_id"], base=revision,
                               request_sha256=hashlib.sha256(request.encode()).hexdigest(),
                               patch_sha256=hashlib.sha256(task["patch"].encode()).hexdigest(),
                               hunks=len(hunks), relocated=offsets, budgets=budgets))
    return sorted(result, key=lambda r:r["id"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(report(cli.parse_args().root), indent=2, sort_keys=True))
