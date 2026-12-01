"""Independent source-archive comparison and small, order-sensitive controls."""
from dataclasses import dataclass
from gzip import compress
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tarfile import DIRTYPE, REGTYPE, SYMTYPE, USTAR_FORMAT, TarInfo, open as tar_open


@dataclass(frozen=True)
class Attachment:
    manifest: Path
    name: str
    gzip: Path
    manifest_sha256: str
    payload_sha256: str

    def argv(self):
        return [self.manifest,self.manifest_sha256,self.name,self.gzip]


def hash_bytes(data):
    return sha256(data).hexdigest()


def fixture(folder, basename, entries):
    folder.mkdir(parents=True,exist_ok=True)
    archive=BytesIO()
    with tar_open(fileobj=archive,mode="w",format=USTAR_FORMAT) as output:
        root=TarInfo(basename)
        root.type=DIRTYPE
        output.addfile(root)
        for path,mode,kind,data in entries:
            member=TarInfo(basename+"/"+path)
            member.mode=mode
            member.type=kind
            if kind==SYMTYPE:
                member.linkname=data.decode("ascii")
            elif kind==REGTYPE:
                member.size=len(data)
            output.addfile(member,BytesIO(data) if kind==REGTYPE else None)
    payload=compress(archive.getvalue(),mtime=0)
    name=basename+".tar.gz"
    destination=folder/name
    destination.write_bytes(payload)
    digest=hash_bytes(payload)
    checksum=f"{digest}  {name}\n".encode()
    manifest=folder/"SHA256SUMS"
    manifest.write_bytes(checksum)
    return Attachment(manifest,name,destination,hash_bytes(checksum),digest)


def ordinary(path, name):
    prefix=name.removesuffix(".tar.gz")
    paths=set()
    entries={}
    with tar_open(path,mode="r:gz") as source:
        for member in source:
            full=member.name.rstrip("/") if member.isdir() else member.name
            if full in paths:
                raise ValueError("duplicate archive path: " + full)
            paths.add(full)
            if full==prefix and member.isdir():
                continue
            if not full.startswith(prefix+"/"):
                raise ValueError("archive path lies outside the stated prefix: " + full)
            if member.isfile():
                with source.extractfile(member) as content:
                    entries[full[len(prefix)+1:]]=(member.mode,hash_bytes(content.read()))
    return entries


def compare(old,new):
    left,right=ordinary(old.gzip,old.name),ordinary(new.gzip,new.name)
    rows=[]
    for key in sorted(left.keys()|right.keys()):
        if key not in left:
            rows.append(("A",key))
        elif key not in right:
            rows.append(("D",key))
        else:
            old_mode,old_digest=left[key]
            new_mode,new_digest=right[key]
            changes=[kind for kind,different in (("content",old_digest!=new_digest),("mode",old_mode!=new_mode)) if different]
            if changes:
                rows.append(("M","+".join(changes),key))
    return rows


def controlled_pair(directory):
    old=fixture(directory/"old","old",[
        ("kept",0o644,REGTYPE,b"same"),
        ("vanished",0o644,REGTYPE,b"lost"),
        ("a path with a space",0o664,REGTYPE,b"old"),
        ("permissions",0o644,REGTYPE,b"same"),
        ("to-dir",0o644,REGTYPE,b"x"),
        ("to-file",0o775,DIRTYPE,b""),
        ("content",0o644,REGTYPE,b"before"),
    ])
    new=fixture(directory/"new","new",[
        ("to-file",0o644,REGTYPE,b"file now"),
        ("to-dir",0o775,DIRTYPE,b""),
        ("permissions",0o755,REGTYPE,b"same"),
        ("kept",0o644,REGTYPE,b"same"),
        ("added",0o644,REGTYPE,b"new"),
        ("a path with a space",0o755,REGTYPE,b"new contents"),
        ("content",0o644,REGTYPE,b"after"),
    ])
    assert compare(old,new)==[
        ("M","content+mode","a path with a space"),("A","added"),("M","content","content"),
        ("M","mode","permissions"),("D","to-dir"),("A","to-file"),("D","vanished"),
    ]
    duplicate=fixture(directory/"duplicate","duplicate",[
        ("same",0o644,REGTYPE,b"x"),("same",0o775,DIRTYPE,b""),
    ])
    return old,new,duplicate
