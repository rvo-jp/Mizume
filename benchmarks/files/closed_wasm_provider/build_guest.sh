#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
zlib=$(CDPATH= cd -- "$1" && pwd)
work=$2
mkdir "$work"
work=$(CDPATH= cd -- "$work" && pwd)
target=wasm32-unknown-unknown

for name in inflate inffast inftrees zutil adler32 crc32; do
    clang --target="$target" -std=c17 -O2 -ffreestanding -fno-builtin -DZ_SOLO \
        -I "$zlib" -c "$zlib/$name.c" -o "$work/$name.o"
done
for name in "$source_dir/guest.c" "$source_dir/../pmtiles_directory/inflate_directory.c" \
    "$source_dir/../pmtiles_directory/select_directory.c"; do
    filename=${name##*/}
    clang --target="$target" -std=c17 -O2 -Wall -Wextra -Werror -ffreestanding -fno-builtin \
        -DZ_SOLO -I "$source_dir/freestanding" -I "$zlib" -c "$name" -o "$work/${filename%.c}.o"
done
wasm-ld-19 --no-entry --strip-all --initial-memory=655360 --max-memory=655360 \
    --export-memory --export=input_address --export=output_address --export=output_length \
    --export=decode --export=header --export=locate "$work"/*.o -o "$work/codec.wasm"
