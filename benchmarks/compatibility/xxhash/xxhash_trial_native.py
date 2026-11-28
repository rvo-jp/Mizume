"""Time the registry's XXH32 workload on the four faulty starters and each accepted repair."""
import argparse
import json
from pathlib import Path
import shutil
import statistics
import tempfile

from benchmarks.support import ROOT, submit
from benchmarks.native.byte_boundary import DRIVER, SIZES, loaded_library, schedule
from benchmarks.migration.migration_replay import restore, source_directory
from benchmarks.native.native_process import measured
from benchmarks.native.upstream_abi import output
from benchmarks.compatibility.xxhash.xxhash_handoff_grade import upstream_client
from benchmarks.compatibility.xxhash.xxhash_history_controls import build, inject_control_fault
from benchmarks.compatibility.xxhash.xxhash_migration import LIB, sha
from benchmarks.compatibility.xxhash.xxhash_trial_report import read_trials
from benchmarks.compatibility.xxhash.xxhash_trials import arm_for, binary_key, conditions


# Final values reproduced with the injected upstream C and all four faulty starters
# before agent trials. Keys are byte lengths from the shared driver's SIZES.
FAULT_VALUES = {"0":220895279,"32":3973141813,"4096":579899219,"1048576":2099792699}


def artifacts(rows):
    selected = {}
    for condition in conditions(any(r["condition"]=="with_build" for r in rows)):
        members = [r for r in rows if r["condition"]==condition]
        selected[condition+"-fault"] = (condition,members[0]["input_sha256"])
        for r in members:
            if r["passed"]:
                selected[f'{condition}-{r["repetition"]}'] = (condition,r["output_sha256"])
    return selected


def measure(report, archives, binaries, checkout, log):
    config, rows = read_trials(report)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        original = upstream_client(checkout,root)
        if sha(original)!=config["client_sha256"]:
            raise ValueError("unexpected upstream consumer")
        driver = root/"driver"
        output("clang","-std=c17","-O2","-Werror","-I",checkout,DRIVER,root/LIB,"-Wl,-rpath,@loader_path","-o",driver)
        fault = root/"upstream-fault"
        fault.mkdir()
        for name in ("xxhash.c","xxhash.h"):
            shutil.copyfile(checkout/name,fault/name)
        inject_control_fault(fault/"xxhash.h","XXH_rotl32(acc, 13)")
        output("clang","-std=c17","-O2","-dynamiclib",fault/"xxhash.c","-Wl,-install_name,@rpath/"+LIB,"-o",fault/LIB)
        faulty_driver = Path(shutil.copy2(driver,fault/"driver"))
        expected = {stage:{str(n):int(output(exe,"reference",str(n),str(count)).split()[0]) for n,count in SIZES.items()}
                    for stage,exe in (("fault",faulty_driver),("restored",driver))}
        known = json.loads((ROOT/"docs/measurements/upstream-byte-boundary-9765039.jsonl").read_bytes().splitlines()[0])["config"]
        if (known["expected"]!=expected["restored"] or sha(DRIVER)!=known["driver_sha256"]
                or expected["fault"]!=FAULT_VALUES):
            raise ValueError("unexpected upstream workload outputs")
        selected = artifacts(rows)
        builds = {}
        executables = {}
        for label,(condition,key) in selected.items():
            stage = root/label
            stage.mkdir()
            project = stage/"project"
            restore(archives,key,project)
            if arm_for(condition)=="mizume":
                submit(binaries[binary_key(condition)],project/"solution.spg.json",[{"op":"compile","artifact":"dylib","output":str(stage/LIB)}])
            else:
                build(condition,project,stage)
            exe = Path(shutil.copy2(driver,stage/"driver"))
            if sha(exe)!=sha(driver):
                raise ValueError("timing driver changed")
            builds[label] = {"condition":condition,"source_sha256":key,"library_sha256":loaded_library(exe,stage/LIB)}
            executables[label] = exe
        header = {"report_sha256":sha(report),"upstream":config["upstream"],"binaries":config["binaries"],"builds":builds,
                  "driver_sha256":sha(DRIVER),"driver_binary_sha256":sha(driver),"expected":expected,"seed":0}
        with log.open("x") as stream, tempfile.TemporaryFile(mode="w+") as capture:
            print(json.dumps({"config":header}),file=stream,flush=True)
            for lap,n,label in schedule(selected):
                capture.seek(0)
                capture.truncate()
                code,metrics = measured([executables[label],"reference",str(n),str(SIZES[n])],stdout=capture)
                capture.seek(0)
                if code:
                    raise ValueError("timed execution failed")
                value,elapsed = map(int,capture.read().split())
                if value!=expected["fault" if label.endswith("-fault") else "restored"][str(n)]:
                    raise ValueError("timed final value differed from the reference")
                print(json.dumps({"lap":lap,"bytes":n,"label":label,"calls":SIZES[n],"hash":value,
                                  "loop_ns":elapsed,**metrics}),file=stream,flush=True)


def summarize(report, log):
    config, rows = read_trials(report)
    selected = artifacts(rows)
    head,*samples = map(json.loads,log.read_bytes().splitlines())
    record = head["config"]
    if (record["report_sha256"]!=sha(report) or record["seed"]!=0 or record["binaries"]!=config["binaries"]
            or record["upstream"]!=config["upstream"] or set(record["builds"])!=set(selected)
            or record["driver_sha256"]!=sha(DRIVER)):
        raise ValueError("different reports, workload or measurement schedule")
    known = json.loads((ROOT/"docs/measurements/upstream-byte-boundary-9765039.jsonl").read_bytes().splitlines()[0])["config"]
    if record["expected"]!={"restored":known["expected"],"fault":FAULT_VALUES}:
        raise ValueError("unexpected registered final values")
    for key,(condition,source) in selected.items():
        build = record["builds"][key]
        if (build["condition"],build["source_sha256"])!=(condition,source):
            raise ValueError("different measured source")
    for row, (lap,n,label) in zip(samples,schedule(selected),strict=True):
        stage = "fault" if label.endswith("-fault") else "restored"
        if ((row["lap"],row["bytes"],row["label"],row["calls"])!=(lap,n,label,SIZES[n])
                or row["hash"]!=record["expected"][stage][str(n)] or row["loop_ns"]<=0 or row["max_rss_bytes"]<=0):
            raise ValueError("incomplete or incorrect native run")
    fields = ("loop_ns","wall_ns","user_seconds","system_seconds","max_rss_bytes")
    output_rows = []
    for n in SIZES:
        medians = {label:{k:statistics.median(r[k] for r in samples if r["lap"] and r["bytes"]==n and r["label"]==label)
                          for k in fields} for label in selected}
        per_condition = {}
        for condition in conditions(any(r["condition"]=="with_build" for r in rows)):
            repaired = [v for label,v in medians.items() if selected[label][0]==condition and not label.endswith("-fault")]
            per_condition[condition] = {"accepted":len(repaired),"fault":medians[condition+"-fault"],
                                        "repaired":{k:statistics.median(v[k] for v in repaired) for k in fields} if repaired else None}
        within = None
        if all(v["accepted"]==5 for v in per_condition.values()):
            treatment = per_condition["after"]["repaired"]
            within = all(treatment[k]<=ratio*per_condition[c]["repaired"][k]
                         for c in ("rust","cpp") for k,ratio in (("loop_ns",1.10),("max_rss_bytes",1.25)))
        output_rows.append({"bytes":n,"conditions":per_condition,"within_margin":within})
    return {"runs":len(samples),"sizes":output_rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--sources",type=Path)
    parser.add_argument("--before",type=Path)
    parser.add_argument("--after",type=Path)
    parser.add_argument("--xxhash",type=Path)
    parser.add_argument("--summarize",action="store_true")
    args = parser.parse_args()
    if args.summarize:
        print(json.dumps(summarize(args.report,args.output),indent=2))
    else:
        if not all((args.before,args.after,args.xxhash)):
            parser.error("measurement requires the registered binaries and checkout")
        config, _ = read_trials(args.report)
        binaries = {k:getattr(args,k).resolve() for k in config["binaries"]}
        if any(sha(path)!=config["binaries"][k] for k,path in binaries.items()):
            parser.error("unexpected registered binary")
        measure(args.report,args.sources or source_directory(args.report),binaries,args.xxhash.resolve(),args.output)
