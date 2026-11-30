#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repository=$(CDPATH= cd -- "$source_dir/../../.." && pwd)
compiler=$1
zlib=$(CDPATH= cd -- "$2" && pwd)
work=$3
mkdir "$work"
work=$(CDPATH= cd -- "$work" && pwd)
mkdir "$work/archives"

clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -fPIC -I "$zlib" \
    -c "$source_dir/inflate_directory.c" -o "$work/decode.o"
clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -fPIC \
    -c "$source_dir/select_directory.c" -o "$work/select.o"
libtool -static -D -o "$work/archive.a" "$work/decode.o" "$work/select.o" "$zlib/libz.a"
sha=$(shasum -a 256 "$work/archive.a" | cut -d' ' -f1)
cp "$work/archive.a" "$work/archives/$sha.a"
cp "$repository/stdlib/numeric.spg.json" "$work/"
python3 "$source_dir/component.py" "$sha" "$repository/apps/line-slice/slice.component.json" \
    "$work/decode.component.json"
python3 "$source_dir/tile_component.py" "$sha" "$repository/apps/line-slice/slice.component.json" \
    "$work/tile.component.json"

cd "$work"
export MIZUME_NATIVE_ARCHIVES="$work/archives"
"$compiler" call decode.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"decode.component.json"}],"output":"expand-directory","receipt":"summary"}' \
    > delivery.json
"$compiler" call decode.spg.json build '{"artifact":"c_import_header","output":"decode.h"}' > header.json
clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -I "$zlib" -include decode.h \
    -fsyntax-only "$source_dir/inflate_directory.c"
"$compiler" call tile.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"tile.component.json"}],"output":"select-pmtiles","receipt":"summary"}' \
    > tile-delivery.json
"$compiler" call tile.spg.json build '{"artifact":"c_import_header","output":"tile.h"}' > tile-header.json
clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -include tile.h \
    -fsyntax-only "$source_dir/select_directory.c"
