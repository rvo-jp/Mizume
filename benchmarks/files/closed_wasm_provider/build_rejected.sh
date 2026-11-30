#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
work=$1
mkdir "$work"

for test in WITH_IMPORT WITH_LOOP INVALID_LENGTH INVALID_ADDRESS; do
    clang --target=wasm32-unknown-unknown -std=c17 -O2 -ffreestanding -fno-builtin \
        -D"$test" -c "$source_dir/rejected_guest.c" -o "$work/rejected.o"
    wasm-ld-19 --no-entry --strip-all --allow-undefined --initial-memory=655360 \
        --max-memory=655360 --export-memory --export=input_address --export=output_address \
        --export=output_length --export=decode "$work/rejected.o" -o "$work/$test.wasm"
done

for test in INVALID_WINDOW INVALID_SECTIONS; do
    clang --target=wasm32-unknown-unknown -std=c17 -O2 -ffreestanding -fno-builtin \
        -D"$test" -c "$source_dir/rejected_guest.c" -o "$work/rejected.o"
    wasm-ld-19 --no-entry --strip-all --initial-memory=655360 --max-memory=655360 \
        --export-memory --export=input_address --export=output_address --export=output_length \
        --export=header --export=locate "$work/rejected.o" -o "$work/$test.wasm"
done

python3 - "$work/start.wasm" <<'PY'
from pathlib import Path
import sys

Path(sys.argv[1]).write_bytes(bytes.fromhex(
    "0061736d 01000000"    # Wasm header
    "010401600000"        # One type () -> ()
    "03020100"            # One function of that type
    "080100"              # That function is the start entry
    "0a040102000b"        # Empty body
))
PY
