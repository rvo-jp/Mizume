#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
graph=$1
ir=$2
out=$3
shift 3
python3 "$source_dir/project_record_abi.py" "$graph" "$ir" "$source_dir/project_fields.c" "$out" "$@"
cd "$out"

clang -x ir -O2 -Wno-override-module -fPIC -c columns.ll -o columns.o
clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -fPIC -c adapter.c -o adapter.o
case "$(uname -s)" in
    Darwin)
        clang -dynamiclib columns.o adapter.o -Wl,-install_name,@rpath/libcolumns.dylib \
            -Wl,-exported_symbol,_mizume_csv_columns -Wl,-exported_symbol,_mizume_csv_columns_record \
            -o libcolumns.dylib
        ;;
    Linux)
        clang -shared columns.o adapter.o -Wl,-soname,libcolumns.so -o libcolumns.so
        ;;
    *) echo 'Expected macOS or GNU/Linux.' >&2; exit 64 ;;
esac
