"""Compare SDL header lifetime metadata and fixed downstream ImGui edits."""

from argparse import ArgumentParser
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

SDL = {
    "before": "3bc81a81f5cc56bf58f02bb78c16d450b6f881d6",
    "event_temporary": "5ce0aacaa406869ef83fb9e0ae5c7702ab8b3c44",
    "manual_temporary": "5e513ecc7fed56794f567407b1a7cbe56bc995a3",
    "rollback": "4f55271571fbaf63fc8c1c0924512628fb6ed970",
    "stable_3_2_0": "535d80badefc83c5c527ec5748f2a20d6a9310fe",
}
IMGUI = {
    "clipboard_temporary": "c2d21ab04f26a9846fc303dae710a57446bbe4d3",
    "gamepads_temporary": "eb72b5a8eeefd41e845dadbb4758e6f341f3f4a9",
    "gamepads_ownership": "6a7319543c4b0bfdf3b6b06ce8a14d762aba985e",
    "clipboard_ownership": "5c9fb8f0648ed8b7be9c8f571157eefbf7ba1c88",
}
FOCUS = {"SDL_GetClipboardText": "SDL_clipboard.h", "SDL_GetGamepads": "SDL_gamepad.h"}
BACKEND = "backends/imgui_impl_sdl3.cpp"
DECLARATION = re.compile(
    r"^extern\s+(SDL_DECLSPEC(?:_TEMP|_FREE)?)\s+([^;]+?)\s+SDLCALL\s+"
    r"(SDL_\w+)\(([^;]*)\);", re.MULTILINE,
)


def run(*args, cwd=None, data=None):
    return subprocess.run(args, cwd=cwd, input=data, stdout=subprocess.PIPE,
                          check=True, timeout=40).stdout


def signatures(headers, symbols):
    signatures = {}
    for symbol, header in symbols.items():
        ast = json.loads(run(
            "clang", "-std=c17", "-Werror", "-I", headers,
            "-x", "c", "-fsyntax-only", "-Xclang", "-ast-dump=json",
            "-Xclang", "-ast-dump-filter", "-Xclang", symbol, "-",
            data=f"#include <SDL3/{header}>\n".encode(),
        ))
        if ast["kind"] != "FunctionDecl" or ast["name"] != symbol:
            raise ValueError(("unexpected declaration", symbol))
        signatures[symbol] = ast["type"]["qualType"]
    return signatures


def observe_sdl(repo, workspace):
    history = {}
    annotated = {}
    for stage, revision in SDL.items():
        target = workspace / stage
        target.mkdir()
        run("tar", "-xf", "-", "-C", target,
            data=run("git", "archive", revision, "include", cwd=repo))
        declarations = {}
        for path in sorted((target / "include/SDL3").glob("*.h")):
            source = path.read_text()
            for annotation, result, symbol, inputs in DECLARATION.findall(source):
                declarations[symbol] = (annotation, re.sub(r"\s+", "", result + "(" + inputs + ")"))
        annotated[stage] = declarations
        history[stage] = {
            "clang_types": signatures(target / "include", FOCUS),
            "explicit_thread_cleanup": "SDL_FreeTemporaryMemory" in declarations,
            "temporary_annotations": sorted(
                name for name, (macro, _) in declarations.items() if macro == "SDL_DECLSPEC_TEMP"
            ),
            "caller_free_annotations": sorted(
                name for name, (macro, _) in declarations.items() if macro == "SDL_DECLSPEC_FREE"
            ),
        }
    temporary = history["manual_temporary"]["temporary_annotations"]
    automatic = annotated["event_temporary"]
    explicit = annotated["manual_temporary"]
    rollback = annotated["rollback"]
    return {
        "stages": history,
        "manual_temporary_with_same_signature_tokens": [
            name for name in temporary if name in automatic and automatic[name][1] == explicit[name][1]
        ],
        "manual_temporary_that_become_caller_owned": [
            name for name in temporary if name in rollback and rollback[name][0] == "SDL_DECLSPEC_FREE"
        ],
    }


def observe_imgui(repo):
    result = {}
    for stage, revision in IMGUI.items():
        diff = run("git", "diff", "--unified=0", f"{revision}^", revision, "--", BACKEND,
                   cwd=repo).decode().splitlines()
        scope = {}
        for label, sign in (("added", "+"), ("removed", "-")):
            lines = [line[1:] for line in diff
                     if line.startswith(sign) and not line.startswith(sign * 3)
                     and not line[1:].lstrip().startswith("//")]
            scope[label] = {
                name: sum(bool(re.search(rf"\b{name}\s*\(", line)) for line in lines)
                for name in (*FOCUS, "SDL_strdup", "SDL_free")
            }
        result[stage] = scope
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sdl_checkout", type=Path)
    parser.add_argument("imgui_checkout", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sdl-lifetimes-") as temporary:
        observed = observe_sdl(args.sdl_checkout.resolve(), Path(temporary))
    print(json.dumps({
        "source": {"sdl": SDL, "imgui": IMGUI},
        "clang": run("clang", "--version").decode().splitlines()[0],
        "sdl": observed,
        "imgui": observe_imgui(args.imgui_checkout.resolve()),
    }, indent=2))


if __name__ == "__main__":
    main()
