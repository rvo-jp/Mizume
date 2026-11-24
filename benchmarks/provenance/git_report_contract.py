"""Replay negotiated Git push reports in local repositories using exact upstream builds."""
import argparse
from itertools import product
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from git_report_codec import c_function, report_writer
from native_source import extract

PARENT = "195d6eaea3b886fe13f422ce6675009ea1351224"
FEATURE = "63518a574a3a4b8c6f152b29cb1b6d1f66f6e6c7"
FOLLOW = "6cd33dceed60949e2dbc32e3f0f5e67c4c882e1e"
BUILD = ["NO_GETTEXT=1", "NO_TCLTK=1", "NO_CURL=1", "NO_OPENSSL=1", "NO_PERL=1",
         "NO_PYTHON=1", "NO_EXPAT=1", "NO_FINK=1", "NO_DARWIN_PORTS=1",
         "NO_APPLE_COMMON_CRYPTO=1", "BLK_SHA1=1", "CFLAGS=-O1"]
REQUEST = "refs/for/main/topic"
TARGETS = ("refs/changes/23/123/1", "refs/changes/24/124/2", "refs/changes/25/125/1")


def script(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def git(build, cwd, env, *args):
    cmd = [build / "git", "--exec-path=" + str(build), *args]
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)


def succeed(result):
    if result.returncode:
        raise RuntimeError(f"{result.args}: {result.stderr}")
    return result.stdout


def setup(build, work, env, *, observe_hooks=True):
    upstream = work / "upstream.git"
    client = work / "client"
    succeed(git(build, work, env, "init", "--template=", "--bare", str(upstream)))
    succeed(git(build, work, env, "init", "--template=", str(client)))
    (upstream / "hooks").mkdir(exist_ok=True)
    for label in ("A", "B"):
        succeed(git(build, client, env, "commit", "--allow-empty", "-m", label))
    b = succeed(git(build, client, env, "rev-parse", "HEAD")).strip()
    a = succeed(git(build, client, env, "rev-parse", "HEAD^")).strip()
    succeed(git(build, client, env, "config", "core.abbrev", "7"))
    succeed(git(build, client, env, "push", "../upstream.git", "HEAD:refs/heads/seed"))
    succeed(git(build, upstream, env, "config", "receive.procReceiveRefs", "refs/for"))
    if observe_hooks:
        script(upstream / "hooks/pre-receive", "cat >pre.rows")
        script(upstream / "hooks/post-receive", "cat >post.rows")
    return a, b


def trial(build, server, work, env, a, b, targets, bits, *, same_request=False):
    upstream = work / "upstream.git"
    old_oid, new_oid = (a, b) if same_request else (b, a)
    phrases = []
    for name, forced in zip(targets, bits, strict=True):
        phrases.extend(["ok " + REQUEST, "option refname " + name, "option old-oid " + old_oid, "option new-oid " + new_oid])
        if forced:
            phrases.append("option forced-update")
    helper = [str(server / "t/helper/test-tool"), "proc-receive"]
    for phrase in phrases:
        helper.extend(["-r", phrase])
    script(upstream / "hooks/proc-receive", "exec " + shlex.join(helper))
    receiver = work / "receive"
    script(receiver, "export GIT_EXEC_PATH=" + shlex.quote(str(server)) +
           "\nexec " + shlex.join([str(server / "git"), "receive-pack"]) + ' "$@"')
    post = upstream / "post.rows"
    pre = upstream / "pre.rows"
    pre.unlink(missing_ok=True)
    post.unlink(missing_ok=True)
    push = git(build, work / "client", env, "push", "--porcelain", "--receive-pack=" + str(receiver),
               "../upstream.git", "HEAD:" + REQUEST)
    output = succeed(push)
    lines = output.splitlines()
    if len(lines) < 3 or lines[0] != "To ../upstream.git" or lines[-1] != "Done" or push.stderr:
        raise ValueError((output, push.stderr))
    rows = post.read_text().splitlines()
    requested_old = a if same_request else "0" * 40
    if pre.read_text().splitlines() != [f"{requested_old} {b} {REQUEST}"]:
        raise ValueError("unexpected pre-receive tuple")
    if rows != [f"{old_oid} {new_oid} {n}" for n in targets]:
        raise ValueError(("unexpected post-receive tuple", rows))
    actual_refs = succeed(git(server, upstream, env, "show-ref")).splitlines()
    expected_refs = ([a + " " + REQUEST] if same_request else []) + [b + " refs/heads/seed"]
    if actual_refs != expected_refs:
        raise ValueError(("unexpected durable refs", actual_refs))
    return tuple(lines[1:-1]), tuple(rows), tuple(actual_refs)


def matrix(builds, work, env):
    a, b = setup(builds["parent"], work, env)
    cases = {}
    observed_posts = {}
    ref_sets = set()
    for size in range(1, len(TARGETS) + 1):
        observed_posts[size] = set()
        targets = TARGETS[:size]
        for bits in product((0, 1), repeat=size):
            grouped = {}
            for client, server in (("parent", "parent"), ("parent", "feature"), ("feature", "parent"),
                                   ("feature", "feature"), ("follow", "follow")):
                rows, post, stored = trial(builds[client], builds[server], work, env, a, b, targets, bits)
                observed_posts[size].add(post)
                ref_sets.add(stored)
                rows = tuple(r.replace(b[:7], "<B>").replace(a[:7], "<A>") for r in rows)
                grouped[client + "/" + server] = rows
            cases["".join(map(str, bits))] = grouped
    # Both prior observations and grade are from running clients. A group with
    # multiple outputs cannot be decided from the older observations alone.
    groups = {}
    witnesses = {}
    for size in range(1, len(TARGETS) + 1):
        rows = [(bits, g) for bits, g in cases.items() if len(bits) == size]
        groups[size] = {p: len({g[p] for _, g in rows}) for p in rows[0][1]}
        for bits, g in rows:
            expected = tuple(("+" if flag == "1" else " ") + "\tHEAD:" + name + "\t" +
                             ("<B>...<A> (forced update)" if flag == "1" else "<B>..<A>")
                             for flag, name in zip(bits, TARGETS))
            legacy = ("*\tHEAD:" + REQUEST + "\t[new reference]",)
            for endpoints, actual in g.items():
                if actual != (legacy if "parent" in endpoints else expected):
                    raise ValueError((endpoints, bits, actual))
            if size == 2 and bits in ("00", "01"):
                witnesses[bits] = g
    # An existing target can keep the entire requested tuple but gain a
    # forced-update annotation. Reuse the same commits and native hook.
    succeed(git(builds["parent"], work / "upstream.git", env, "update-ref", REQUEST, a))
    same = {}
    for client in ("parent", "feature"):
        same[client] = []
        for bit in (0, 1):
            lines, _, _ = trial(builds[client], builds["feature"], work, env, a, b,
                                   (REQUEST,), (bit,), same_request=True)
            if (work / "upstream.git/post.rows").read_bytes() != (work / "upstream.git/pre.rows").read_bytes():
                raise ValueError("pre- and post-receive differ")
            same[client].append([line.replace(a[:7], "<A>").replace(b[:7], "<B>") for line in lines])
    ordinary = [" \tHEAD:" + REQUEST + "\t<A>..<B>"]
    forced = ["+\tHEAD:" + REQUEST + "\t<A>...<B> (forced update)"]
    if same != {"parent": [ordinary, ordinary], "feature": [ordinary, forced]}:
        raise ValueError(("unexpected forced annotation result", same))
    return dict(pushes=sum(len(g) for g in cases.values()), distinct_client_outputs=groups, witnesses=witnesses,
                same_request_and_result=same,
                distinct_post_receive={n: len(v) for n, v in observed_posts.items()}, stored_ref_sets=len(ref_sets))


def old_expectations(path):
    """Old t5411 normalizes tabs to four spaces before comparing porcelain output."""
    blocks = re.findall(r"cat >expect <<-EOF[^\n]*\n(.*?)\n\tEOF", path.read_text(), re.S)
    for block in blocks:
        if "\tTo <URL/" not in block:
            continue
        before, lines = block.split("\tTo <URL/")
        post = re.findall(r"^\tremote: post-receive< \S+ \S+ (\S+)$", before, re.M)
        destinations = []
        for line in lines.splitlines()[1:]:
            if line == "\tDone":
                continue
            row = re.fullmatch(r"\t(.) +[^: ]*:(\S+) +(.+)", line)
            if not row or row[1] not in " *+-!=":
                raise ValueError(line)
            if row[1] in " *+-":
                destinations.append(row[2])
        yield before, post, destinations, lines


def hook_rows(transcript, role):
    return re.findall(r"^\tremote: " + role + r"-receive< (\S+) (\S+) (\S+)$", transcript, re.M)


def prior_projection(parent, feature):
    counts = dict(blocks=0, kept_client_destinations=0, from_post_receive=0,
                  kept_complete_client_output=0, same_server_transcript=0,
                  from_pre_receive=0, sorted_post_receive=0, unique_post_receive=0)
    impact = dict(detected=0, missed=0, false_alarm=0, unchanged=0)
    for file in sorted((parent / "t/t5411").glob("*porcelain.sh")):
        updated = feature / "t/t5411" / file.name
        for old, new in zip(old_expectations(file), old_expectations(updated), strict=True):
            before = hook_rows(old[0], "pre")
            requested = {row[2]: row for row in before}
            if len(requested) != len(before):
                raise ValueError("ambiguous requested ref in old transcript")
            submitted = [requested[name] for name in old[2]]
            differs = submitted != hook_rows(old[0], "post")
            changed = old[3] != new[3]
            if differs:
                impact["detected" if changed else "false_alarm"] += 1
            else:
                impact["missed" if changed else "unchanged"] += 1
            counts["blocks"] += 1
            counts["same_server_transcript"] += old[0] == new[0]
            counts["kept_client_destinations"] += old[2] == new[2]
            counts["from_pre_receive"] += [row[2] for row in before] == new[2]
            counts["from_post_receive"] += old[1] == new[2]
            counts["sorted_post_receive"] += sorted(old[1]) == new[2]
            counts["unique_post_receive"] += list(dict.fromkeys(old[1])) == new[2]
            counts["kept_complete_client_output"] += old[3] == new[3]
    counts["impact_from_old_tuples"] = impact
    return counts


def renderer(source):
    return source[source.index("static void print_ref_status("):source.index("static int measure_abbrev(")]


def compile_git(build, target="all"):
    return subprocess.run(["make", "-s", "-j8", *BUILD, target], cwd=build, capture_output=True, text=True)


def trailing_argument_migration(source, destination):
    # Restricted to the pinned formatter's simple parameter declarations.
    def params(text):
        signature = re.search(r"static void print_ref_status\(([^()]*)\)", text)[1]
        return [re.search(r"(\w+)\s*$", decl)[1] for decl in signature.split(",")]

    initial, final = params(source), params(destination)
    positions = [i for i in range(len(initial)) if initial[:i] + initial[i+1:] == final]
    if len(positions) != 1:
        raise ValueError("expected exactly one removed parameter")
    pos = positions[0]
    removed = initial[pos]
    tail = r",\s*".join(map(re.escape, initial[pos+1:]))
    # Only migrate this formatter, and only if the trailing actuals are still
    # the original parameter names. Other expressions need separate analysis.
    call = re.compile(r"(\bprint_ref_status\([^;]*?,\s*)" + re.escape(removed) +
                      r",\s*(" + tail + r"\);)")
    return removed, call


def client_view(builds, work, env):
    parent, feature, follow = (builds[k] for k in ("parent", "feature", "follow"))
    feature_file, follow_file = feature / "transport.c", follow / "transport.c"
    original, later = feature_file.read_text(), follow_file.read_text()
    old = renderer((parent / "transport.c").read_text())
    view = old.replace("static int print_one_push_status(", "static int print_requested_ref(")
    view += Path(__file__).with_name("git_report_view.c").read_text() + "\n"
    adapted = original.replace(renderer(original), view)
    receiver = feature / "builtin/receive-pack.c"
    original_receiver = receiver.read_text()
    writer, fields = report_writer((parent / "builtin/receive-pack.c").read_text(), (parent / "remote.h").read_text())
    result = {"generated_writer_fields": fields}
    try:
        receiver.write_text(original_receiver.replace(c_function(original_receiver, "static void report_v2("), writer))
        feature_file.write_text(adapted)
        succeed(compile_git(feature))
        result["feature_suite"] = suite(feature, env)
        # Grade the view on native outputs in addition to the normalized upstream suite.
        local = work / "view-trials"
        local.mkdir()
        a, b = setup(parent, local, env)
        checked = 0
        for size in range(1, len(TARGETS) + 1):
            for bits in product((0, 1), repeat=size):
                actual = trial(feature, feature, local, env, a, b, TARGETS[:size], bits)
                reference = trial(follow, follow, local, env, a, b, TARGETS[:size], bits)
                if actual != reference:
                    raise ValueError((bits, actual, reference))
                checked += 1
        result["native_output_pairs"] = checked
        base = work / "base.c"
        base.write_text(original)
        merge = subprocess.run(["git", "merge-file", "-p", feature_file, base, follow_file],
                               capture_output=True, text=True)
        merged = succeed(merge)
        result["text_conflicts"] = merge.returncode
        follow_file.write_text(merged)
        failed = compile_git(follow, "transport.o")
        removed, call = trailing_argument_migration(original, old)
        diagnostic = f"undeclared identifier '{removed}'"
        if not failed.returncode or diagnostic not in failed.stderr:
            raise ValueError(failed.stderr)
        result["merged_compile_error"] = diagnostic
        # Apply the same removal seen in the old successful renderer migration
        # to remaining calls inside print_requested_ref after merging.
        start = merged.index("static int print_requested_ref(")
        end = merged.index("static int print_one_push_status(", start)
        region = merged[start:end]
        if call.search(view):
            raise ValueError("old calls also match migration")
        region, count = call.subn(r"\1\2", region)
        if not count:
            raise ValueError("no applicable migration")
        follow_file.write_text(merged[:start] + region + merged[end:])
        succeed(compile_git(follow))
        result["propagated_calls"] = count
        result["follow_suite"] = suite(follow, env)
        result["follow_lease_suite"] = suite(follow, env, "t5533-push-cas.sh")
    finally:
        receiver.write_text(original_receiver)
        feature_file.write_text(original)
        follow_file.write_text(later)
        # These are dedicated temporary builds. Restore binaries for any later comparisons.
        for tree in (feature, follow):
            succeed(compile_git(tree))
    return result


def suite(build, env, name="t5411-proc-receive-hook.sh"):
    result = subprocess.run(["sh", "./" + name], cwd=build / "t",
                            env=dict(env, GIT_TEST_HTTPD="false"), text=True, capture_output=True)
    output = succeed(result)
    count = re.search(r"^# passed all (\d+) test\(s\)$", output, re.M)
    if not count or re.search(r"^not ok\b", output, re.M):
        raise ValueError(output[-4000:])
    return int(count[1])


def study(builds, work):
    work = work.resolve()
    home = work / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home), LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
               GIT_AUTHOR_DATE="2001-01-01T00:00:00Z", GIT_COMMITTER_DATE="2001-01-01T00:00:00Z")
    result = matrix(builds, work, env)
    result["local_t5411"] = {name: suite(tree, env) for name, tree in builds.items()}
    result["transferred_targets"] = prior_projection(builds["parent"], builds["feature"])
    result["view"] = client_view(builds, work, env)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, help="directory with the three commit tarballs")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        builds = {}
        for name, rev in (("parent", PARENT), ("feature", FEATURE), ("follow", FOLLOW)):
            build = root / ("git-" + rev)
            extract(args.archives, rev, build, "git")
            subprocess.run(["make", "-s", "-j8", *BUILD, "all"], cwd=build, check=True, stdout=2)
            builds[name] = build
        print(json.dumps(study(builds, root), indent=2, sort_keys=True))
