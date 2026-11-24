"""Find where distinctions in successful Git push reports disappear from native packet traces."""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from git_packet_sites import build_senders, build_observer, events, locations
from git_report_contract import BUILD, FEATURE, PARENT, git, script, setup, succeed
from native_source import extract


def fixtures(parent):
    """Use reply scripts present before the feature, retaining original packet order."""
    replies = set()
    for file in (parent / "t/t5411").glob("*porcelain.sh"):
        for block in re.findall(r'test-tool proc-receive[^\n]*\\\n((?:\s*-r "[^"\n]*"(?: \\)?\n)+)', file.read_text()):
            packets = tuple(re.findall(r'-r "([^"]*)"', block))
            names = {p[3:] for p in packets if p.startswith("ok ")}
            if (len(names) == 1 and packets[0].startswith("ok ") and
                    all(p.startswith(("ok ", "option ")) and p != "option fall-through" for p in packets)):
                replies.add(packets)
    # Keep the most frequent successful request fixed across inputs. Other refs
    # or command-local fall-through require a different repository setup.
    counts = Counter(r[0] for r in replies)
    first, = [x for x, n in counts.items() if n == max(counts.values())]
    return sorted(r for r in replies if r[0] == first)


def contrasts(seeds):
    pairs = defaultdict(set)
    for seed in seeds:
        starts = [i for i, row in enumerate(seed) if row.startswith("ok ")]
        groups = [seed[a:b] for a, b in zip(starts, starts[1:] + [len(seed)], strict=True)]
        for i, row in enumerate(seed):
            if row.startswith("option "):
                pairs[tuple(sorted((seed, seed[:i] + seed[i+1:])))].add("omit " + row.split()[1])
        if len(groups) > 1:
            for i in range(len(groups)):
                rest = sum(groups[:i] + groups[i+1:], ())
                pairs[tuple(sorted((seed, rest)))].add("omit report")
            reverse = sum(reversed(groups), ())
            if reverse != seed:
                pairs[tuple(sorted((seed, reverse)))].add("reverse reports")
    return pairs


def channels(trace):
    # Concatenate sideband payloads per band because transport chunking varies.
    # Preserve packet boundaries for other roles. Git's own trace elides LF.
    records = defaultdict(list)
    chunks = defaultdict(list)
    for line in trace.splitlines():
        match = re.fullmatch(r"packet:\s+(\S+)([<>]) (.*)", line)
        if not match:
            raise ValueError(line)
        role, direction, body = match.groups()
        stream = role + direction
        if role == "sideband" and body.startswith(("\\1", "\\2", "\\3")):
            chunks[stream + "/" + body[1]].append(body[2:])
        else:
            records[stream].append(body)
    for stream, parts in chunks.items():
        records[stream] = ["".join(parts)]
    return {s: tuple(rows) for s, rows in records.items()}


def configure_report(server, work, reply, a, b, verbose, server_executable=None):
    args = [str(server / "t/helper/test-tool"), "proc-receive"]
    if verbose:
        args.append("-v")
    for packet in reply:
        packet = packet.replace("$ZERO_OID", "0"*40).replace("$A", a).replace("$B", b)
        if "$" in packet:
            raise ValueError(packet)
        args.extend(["-r", packet])
    script(work / "upstream.git/hooks/proc-receive", "exec " + shlex.join(args))
    receiver = work / "receive"
    script(receiver, "export GIT_EXEC_PATH=" + shlex.quote(str(server)) + "\nexec " +
           shlex.join([str(server_executable or server / "git"), "receive-pack"]) + ' "$@"')
    return receiver


def push_report(client, server, work, env, reply, a, b, verbose, trace_path, server_executable=None):
    request = reply[0][3:]
    receiver = configure_report(server, work, reply, a, b, verbose, server_executable)
    trace_path.unlink(missing_ok=True)
    push = git(client, work / "client", dict(env, GIT_TRACE_PACKET=str(trace_path), GIT_TRACE_BARE="1"),
               "push", "--porcelain", "--receive-pack=" + str(receiver), "../upstream.git", "HEAD:" + request)
    return push


def execute(client, server, work, env, reply, a, b, verbose, trace_path):
    push = push_report(client, server, work, env, reply, a, b, verbose, trace_path)
    output = succeed(push)
    lines = output.splitlines()
    if lines[0] != "To ../upstream.git" or lines[-1] != "Done" or not all("\t" in x for x in lines[1:-1]):
        raise ValueError(output)
    data = channels(trace_path.read_text())
    data["stdout"] = tuple(lines[1:-1])
    data["stderr"] = tuple(push.stderr.splitlines())
    return data


def changed(left, right):
    return {s for s in left.keys() | right.keys() if left.get(s) != right.get(s)}


def loss_sites(streams, differences):
    # Look at each role with both directions observed. No role names are inputs.
    roles = {s[:-1] for s in streams if s.endswith("<") and s[:-1] + ">" in streams}
    return sorted(role for role in roles if role + "<" in differences and role + ">" not in differences)


def helper_peers(versions, work, env, a, b, seeds, reference):
    helper = work / "git-remote-localprobe"
    helper.write_bytes(Path(__file__).with_name("git_report_helper.sh").read_bytes())
    helper.chmod(0o755)
    counts, collisions, failures = {}, [], Counter()
    for bridge_name, bridge in versions.items():
        for server_name, server in versions.items():
            pair = bridge_name + "/" + server_name
            counts[pair] = {}
            packets = defaultdict(list)
            for name, client in versions.items():
                grades = Counter()
                for i, seed in enumerate(seeds):
                    receiver = configure_report(server, work, seed, a, b, False)
                    trace = work / "trace"
                    trace.unlink(missing_ok=True)
                    settings = dict(env, PATH=str(work) + os.pathsep + env["PATH"],
                                    COCTRA_BRIDGE=str(bridge), COCTRA_RECEIVER=str(receiver),
                                    GIT_TRACE_PACKET=str(trace), GIT_TRACE_BARE="1",
                                    GIT_TRANSPORT_HELPER_DEBUG="1")
                    run = git(client, work / "client", settings, "push", "--porcelain",
                              "localprobe::" + str(work / "upstream.git"), "HEAD:" + seed[0][3:])
                    rows = tuple(run.stdout.splitlines()[1:-1])
                    status = (run.returncode, rows)
                    packets[i].append((channels(trace.read_text()), status))
                    if run.returncode:
                        error = next((v for v in run.stderr.splitlines() if v.startswith("fatal:")), "")
                        # Confirm the consumer had actually received the rejected line.
                        msg = re.fullmatch(r"fatal: expected ok/error, helper said '(option .+)'", error)
                        if not msg or "Debug: Remote helper: <- " + msg[1] not in run.stderr.splitlines():
                            raise ValueError(run.stderr[-1200:])
                        failures[msg[1].split()[1]] += 1
                        grades["failed"] += 1
                    else:
                        if not run.stdout.splitlines()[-1:] == ["Done"]:
                            raise ValueError(run.stdout)
                        grades["accepted"] += 1
                        grades["matched_new"] += rows == reference[seed]["stdout"]
                counts[pair][name] = grades
            for i, ((p1, s1), (p2, s2)) in packets.items():
                if p1 == p2 and s1 != s2:
                    collisions.append(dict(bridge_server=pair, seed=i))
    return dict(counts=counts, identical_packets_different_client=collisions, first_rejected_options=failures)


def probe(parent, feature, work, env):
    seeds = fixtures(parent)
    pairs = contrasts(seeds)
    versions = {"old": parent, "new": feature}
    a, b = setup(parent, work, env, observe_hooks=False)
    succeed(git(parent, work / "client", env, "checkout", "--detach", a))
    inputs = sorted({reply for pair in pairs for reply in pair})
    index = {reply: i for i, reply in enumerate(inputs)}
    runs = {}
    def series(c, s, verbose):
        return [execute(c, s, work, env, r, a, b, verbose, work / "trace") for r in inputs]

    runs["old/old", False] = old = series(parent, parent, False)
    runs["old/old", True] = series(parent, parent, True)
    indices = [(index[left], index[right]) for left, right in pairs]
    roles = {role for i, j in indices
             for role in loss_sites(old[i].keys() | old[j].keys(), changed(old[i], old[j]))}
    source_sites = {}
    for role in sorted(roles):
        captured = []
        for i, reply in enumerate(inputs):
            trace = work / "trace"
            push = push_report(parent, parent, work, dict(env, COCTRA_PACKET_ROLE=role),
                               reply, a, b, False, trace)
            if tuple(succeed(push).splitlines()[1:-1]) != old[i]["stdout"] or push.stderr:
                raise ValueError("stack probe changed the client observation")
            captured.append(events(trace))
        relevant = [(i,j) for i,j in indices if role in
                    loss_sites(old[i].keys() | old[j].keys(), changed(old[i], old[j]))]
        source_sites[role] = locations(parent, captured, relevant)
    # Only now introduce the feature binaries to grade the old-only localization.
    for endpoints in ("old/new", "new/old", "new/new"):
        c, s = (versions[x] for x in endpoints.split("/"))
        runs[endpoints, False] = series(c,s,False)
    outcomes = []
    for (left, right), edits in sorted(pairs.items()):
        i, j = index[left], index[right]
        old = runs["old/old", False]
        streams = old[i].keys() | old[j].keys()
        diffs = changed(old[i], old[j])
        loud = runs["old/old", True]
        noisy = changed(loud[i], loud[j])
        grades = [peers for peers in ("old/old", "old/new", "new/old", "new/new")
                  if runs[peers, False][i]["stdout"] != runs[peers, False][j]["stdout"]]
        outcomes.append(dict(pair=[i,j], edit=sorted(edits), old_differences=sorted(diffs),
                             old_loss_candidates=loss_sites(streams, diffs),
                             verbose_extra=sorted(noisy - diffs), verbose_missing=sorted(diffs - noisy),
                             changed_cli=grades))
    site, = {row["next_write"] for hits in source_sites.values() for row in hits}
    cap = "report-status-v2"  # public wire name supplied by the change request
    binaries = build_senders(parent, work, site, cap)
    compatibility = {}
    for mode, experimental in binaries.items():
        compatibility[mode] = {}
        for name, client in versions.items():
            failed, matches, diagnostics = [], [], Counter()
            selected = 0
            for i, reply in enumerate(inputs):
                trace = work / "trace"
                push = push_report(client, parent, work, env, reply, a, b, False, trace, experimental)
                packet_log = channels(trace.read_text())
                sent = any(cap in row.split(r"\0", 1)[-1].split() for row in packet_log["push>"])
                selected += sent
                if mode == "unconditional" and cap in trace.read_text():
                    raise ValueError("unintended capability change")
                if push.returncode:
                    failed.append(i)
                    error = next((line for line in push.stderr.splitlines() if line.startswith(("error:", "fatal:"))), "other")
                    diagnostics[error.replace(a, "<A>").replace(b, "<B>")] += 1
                else:
                    cli = tuple(push.stdout.splitlines()[1:-1])
                    if cli == runs["new/new", False][i]["stdout"]:
                        matches.append(i)
                    if mode == "negotiated" and cli != runs[name + "/" + name, False][i]["stdout"]:
                        raise ValueError(("incorrect negotiated display", name, i))
            if mode == "negotiated" and (failed or selected != (len(inputs) if name == "new" else 0)):
                raise ValueError(("negotiation failed", name, failed, selected))
            compatibility[mode][name] = dict(rejected=failed, matched_new_display=matches,
                                             selected=selected, first_errors=dict(diagnostics))
    bridges = helper_peers(versions, work, env, a, b, seeds, dict(zip(inputs, runs["new/new", False], strict=True)))
    stored = succeed(git(parent, work / "upstream.git", env, "show-ref")).strip()
    if stored != b + " refs/heads/seed":
        raise ValueError("unexpected persistent update")
    return dict(inputs=[list(r) for r in inputs], seed_indices=[index[r] for r in seeds],
                comparisons=outcomes, comparison_pushes=len(inputs)*len(runs), source_sites=source_sites,
                stack_pushes=len(inputs)*len(roles), generated_senders=compatibility, helper_peers=bridges)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for rev in (PARENT, FEATURE):
            build = root / rev
            extract(args.archives, rev, build, "git")
            if rev == PARENT:
                build_observer(build)
            else:
                subprocess.run(["make", "-s", "-j8", *BUILD, "all"], cwd=build, check=True, stdout=2)
        home = root / "home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(home), LC_ALL="C", XDG_CONFIG_HOME=str(home), GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_NAME="Probe", GIT_AUTHOR_EMAIL="probe@example.invalid",
                   GIT_COMMITTER_NAME="Probe", GIT_COMMITTER_EMAIL="probe@example.invalid",
                   GIT_AUTHOR_DATE="2001-01-01T00:00:00Z", GIT_COMMITTER_DATE="2001-01-01T00:00:00Z")
        print(json.dumps(probe(root/PARENT, root/FEATURE, root, env), indent=2, sort_keys=True))
