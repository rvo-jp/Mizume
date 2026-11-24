"""Search small guards against actual outcomes of changing a typed local in bat."""
from itertools import combinations


def atoms(fields, rows):
    """Enumerate data-derived cutoffs and key-to-key comparisons in the same observer."""
    result = {}
    for j, ((method, key), expr) in enumerate(fields.items()):
        values = [r["values"][j] for r in rows]
        for cutoff in sorted({v for v in values if v is not None}):
            name = f"{method}({key}) >= {cutoff}"
            result[name] = (f"({expr}) >= Some({cutoff})", (j, ">=", cutoff))
        for k, ((other, arg), rhs) in enumerate(fields.items()):
            if other != method or key == arg:
                continue
            name = f"{method}({key}) > {method}({arg})"
            result[name] = (f"({expr}) > ({rhs})", (j, ">", k))
    return result


def active(atom, values):
    i, op, rhs = atom
    # Mirrors Rust Option<u64>'s ordering (None below any Some).
    a = -1 if values[i] is None else values[i]
    if op == ">=":
        return a >= rhs
    return a > (-1 if values[rhs] is None else values[rhs])


def search(fields, observations, obligations, actions):
    """Keep every shortest guard. Different observed actions remain distinct candidates."""
    rows = [observations[i] for i, _, _ in obligations]
    predicates = atoms(fields, rows)
    masks = {}
    for name, (_, atom) in predicates.items():
        masks[name] = sum(1 << n for n, r in enumerate(rows) if active(atom, r["values"]))
    fits = []
    for action in actions:
        must, forbid = 0, 0
        for n, (i, mask, want) in enumerate(obligations):
            row = observations[i]["out"]
            if row[action] & mask != want:
                forbid |= 1 << n
            if row["original"] & mask != want:
                must |= 1 << n
        if not must:
            return predicates, [("original", "all", ())]
        if must & forbid:
            continue
        single = [(action, "all", (name,)) for name, truth in masks.items()
                  if truth & must == must and not truth & forbid]
        if single:
            fits.extend(single)
            continue
        # Search both binary Boolean connectives at the same expression size.
        for op in ("all", "any"):
            allowed = [n for n, m in masks.items()
                       if (m & must == must if op == "all" else not m & forbid and m & must)]
            for a, b in combinations(allowed, 2):
                truth = masks[a] & masks[b] if op == "all" else masks[a] | masks[b]
                if truth & must == must and not truth & forbid:
                    fits.append((action, op, (a, b)))
    length = min((len(names) for _, _, names in fits), default=0)
    return predicates, [f for f in fits if len(f[2]) == length]


def grade(fits, predicates, rows, reference):
    counts, classes = [], {}
    for action, op, names in fits:
        select = all if op == "all" else any
        outputs = "".join(str(r["out"][action] if select(active(predicates[n][1], r["values"]) for n in names)
                              else r["out"]["original"]) for r in rows)
        correct = sum(x == y for x, y in zip(outputs, reference, strict=True))
        counts.append(correct)
        classes.setdefault(outputs, (action, op, names))
    if not fits:
        return dict(candidates=0)
    first_difference = next((i for i in range(len(reference)) if len({out[i] for out in classes}) > 1), None)
    return dict(candidates=len(fits), outputs=len(classes), matches_all=sum(n == len(reference) for n in counts),
                worst=min(counts), best=max(counts), first_difference=first_difference)


def witnesses(rows, obligations, fields, calls):
    # Giving the selector the outcomes of all interventions makes a reported
    # collision stronger. Collecting these outcomes is affordable only in replay.
    seen = {}
    read = [j for j, (method, key) in enumerate(fields) if (method.split("/")[0], key) in calls]
    collision = unreachable = None
    for case, mask, want in obligations:
        row = rows[case]
        choices = {action for action, result in row["out"].items() if result & mask == want}
        if not choices:
            unreachable = dict(case=case, mask=mask, expected=want, actual=row["out"])
            break
        sig = (tuple(row["values"][j] for j in read), tuple(sorted(row["out"].items())))
        for other, allowed in seen.get(sig, []):
            if allowed.isdisjoint(choices) and collision is None:
                new = sorted({method for (method, _), a, b in zip(fields, rows[other]["values"], row["values"], strict=True)
                              if a != b})
                collision = dict(cases=[other, case], separating_observers=new)
        seen.setdefault(sig, []).append((case, choices))
    return dict(unreachable=unreachable, old_numeric_collision=collision)
