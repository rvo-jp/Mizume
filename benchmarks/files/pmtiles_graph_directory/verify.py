"""Replay real tiles and confirm that late directory failures preserve publication."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
import runpy
from subprocess import run
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from benchmarks.files.pmtiles_graph_directory.construction import SOURCE, baseline, fixture
from benchmarks.support import call


def digest(file):
    with file.open("rb") as source:
        return file_digest(source,"sha256").hexdigest()


def encode_word(number):
    octets = []
    while number >= 128:
        octets.append((number % 128) + 128)
        number //= 128
    return bytes([*octets,number])


def corrupt_leaf(real, manifest, target):
    record=json.loads(manifest.read_text())
    fields = record["windows"]
    leaf = fields[1]
    assert leaf["offset"]==845782 and leaf["length"]==3328
    with real.open("rb") as source,target.open("xb") as output:
        assert real.stat().st_size==record["logical_archive_bytes"]
        output.truncate(real.stat().st_size)
        for window in fields:
            start,length=window["offset"],window["length"]
            source.seek(start)
            block=bytearray(source.read(length))
            assert len(block)==length and sha256(block).hexdigest()==window["sha256"]
            if window==leaf:
                block[-8] ^= 1
            output.seek(start)
            output.write(block)


def verify(compiler, selector, png, pmtiles, large, boston, manifest, c_selector=None):
    with TemporaryDirectory(prefix="pmtiles-spg-") as temp:
        work=Path(temp)
        replay=work/"prior_replay.py"
        replay.write_bytes(baseline(f"{SOURCE}/check_tiles.py"))
        tools=runpy.run_path(str(replay))
        observe,publish=tools["observe"],tools["publish"]
        main=observe(SimpleNamespace(selector=selector,png=png,pmtiles=pmtiles,large=large,boston=boston))

        expected=run([pmtiles,"tile",boston,"9","154","189"],capture_output=True,check=True,timeout=10).stdout
        assert sha256(expected).hexdigest()==main["success"]["boston_root"]["sha256"]
        broken=work/"late-root.pmtiles"
        # ID 4 remains legitimate. The second positive-length window starts
        # past the section, after storing a valid first-window candidate.
        offsets=[1,len(expected)+2]
        directory=b"".join(map(encode_word,[2,4,4,1,1,len(expected),1,*offsets]))
        broken.write_bytes(fixture(directory,tile=expected))
        target=work/"selected.png"
        old=b"approved previous output"
        target.write_bytes(old)
        late=publish(selector,png,broken,4,target)
        assert late==[65,None] and target.read_bytes()==old
        old_c=None
        if c_selector is not None:
            old_c=publish(c_selector,png,broken,4,target)
            assert old_c==[0,0] and target.read_bytes()==expected

        bad_leaf=work/"damaged-leaf.pmtiles"
        corrupt_leaf(large,manifest,bad_leaf)
        target.write_bytes(old)
        crc=publish(selector,png,bad_leaf,349524,target)
        assert crc==[65,None] and target.read_bytes()==old

        graph=selector.parent/"tile.spg.json"
        saved=graph.read_bytes()
        snapshot=json.loads(saved)
        entry=snapshot["entry"]
        destination=snapshot["nodes"][str(entry)]["params"][1]
        edit=dict(op="insert",node=dict(kind="requirement",statement="Defer the file output until success.",
                                       retained=True,targets=[entry],publish_output_on_success=destination))
        reply, refusal=call(compiler,graph,"apply",dict(revision=snapshot["revision"],edits=[edit]))
        assert reply["isError"] and graph.read_bytes()==saved,refusal
        codes=[d["code"] for d in refusal["diagnostics"]]
        assert codes==["output_commit_unknown_effect"],refusal

    return dict(selector_sha256=digest(selector),validator_sha256=digest(png),official_sha256=digest(pmtiles),
                previous_c_selector=old_c,late_unselected_out_of_bounds=late,late_leaf_crc=crc,
                file_effect_guard=codes,**main)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    for name in ("compiler","selector","png","pmtiles","large","boston","manifest"):
        p.add_argument(name,type=lambda path:Path(path).resolve())
    p.add_argument("--c-selector",type=lambda path:Path(path).resolve())
    print(json.dumps(verify(**vars(p.parse_args())),indent=2))
