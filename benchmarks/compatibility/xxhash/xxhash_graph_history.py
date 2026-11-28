"""Read the changed expressions or look up nodes in an XXH32 trial snapshot."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("view", choices=("diff","reference","current"), default="diff", nargs="?")
    parser.add_argument("ids", nargs="*", type=int)
    args = parser.parse_args()
    root = Path(__file__).parent
    before, after = (json.loads((root/name).read_bytes())["nodes"]
                     for name in ("passing.spg.json","solution.spg.json"))
    if args.view == "diff":
        if args.ids:
            parser.error("choose reference or current for an ID lookup")
        print(json.dumps({"added":sorted(map(int,after.keys()-before.keys())),
                          "removed":sorted(map(int,before.keys()-after.keys())),
                          "updated":[{"id":int(i),"before":before[i],"after":after[i]}
                                     for i in sorted(after.keys() & before.keys(),key=int) if before[i]!=after[i]]}))
    else:
        if not args.ids:
            parser.error("supply node IDs")
        nodes = before if args.view=="reference" else after
        print(json.dumps({i:nodes.get(str(i)) for i in args.ids}))


if __name__ == "__main__":
    main()
