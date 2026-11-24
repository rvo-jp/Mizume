"""Relocate an accepted local edit using unique old lines and peer call-site migrations."""
from difflib import SequenceMatcher
import re


CALL = re.compile(r'\b(\w+)\.(\w+)\((\w+(?:, \w+)*)\)')


def call_changes(diff):
    evidence = {}
    # git diff -U0 uses the one-line form when both hunk lengths are one.
    pair = r"^@@ -\d+(?:,1)? \+\d+(?:,1)? @@[^\n]*\n-([^\n]*)\n\+([^\n]*)$"
    for before, after in re.findall(pair, diff, re.M):
        for a in CALL.finditer(before):
            for b in CALL.finditer(after):
                if before[:a.start()] != after[:b.start()] or before[a.end():] != after[b.end():] or a[1] != b[1]:
                    continue
                old, new = a[3].split(", "), b[3].split(", ")
                for i, arg in enumerate(new):
                    if arg in ("true","false") and new[:i]+new[i+1:] == old:
                        evidence.setdefault((a[2], len(old)), set()).add((b[2], i, arg))
    return {k: next(iter(v)) for k,v in evidence.items() if len(v) == 1}


def relocate(previous, local, incoming, evidence):
    old, edited, new = (s.splitlines(keepends=True) for s in (previous, local, incoming))
    result = new.copy()
    used = []
    occupied = set()
    edits = []
    for tag,a,b,x,y in SequenceMatcher(None, old, edited, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if a == b:
            raise ValueError("insertion without replaced lines")
        original = [line.strip() for line in old[a:b]]
        hits = [i for i in range(len(new)-len(original)+1)
                if [s.strip() for s in new[i:i+len(original)]] == original]
        if len(hits) != 1:
            raise ValueError("old lines no longer unique and intact")
        start, = hits
        end = start+len(original)
        if occupied.intersection(range(start,end)):
            raise ValueError("relocated edits overlap")
        occupied.update(range(start,end))
        delta = (len(new[start])-len(new[start].lstrip())) - (len(old[a])-len(old[a].lstrip()))
        def translate(match):
            args = match[3].split(", ")
            change = evidence.get((match[2],len(args)))
            if not change:
                return match[0]
            name, slot, literal = change
            args.insert(slot, literal)
            used.append(dict(before=match[0], after=f'{match[1]}.{name}({", ".join(args)})'))
            return used[-1]["after"]
        replacement = []
        for line in edited[x:y]:
            indent = len(line)-len(line.lstrip())+delta
            if indent < 0:
                raise ValueError("negative relocated indentation")
            replacement.append(" "*indent+CALL.sub(translate, line.lstrip()))
        edits.append((start,end,replacement))
    for start,end,replacement in sorted(edits, reverse=True):
        result[start:end] = replacement
    return "".join(result), used
