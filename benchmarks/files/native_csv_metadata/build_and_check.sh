#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repository=$(CDPATH= cd -- "$source_dir/../../.." && pwd)
compiler=$1
work=$2
mkdir -p "$work"
work=$(CDPATH= cd -- "$work" && pwd)
mkdir "$work/standard" "$work/direct" "$work/capture"

case "$(uname -s)" in
    Darwin) suffix=dylib ;;
    Linux) suffix=so ;;
    *) echo 'Expected macOS or GNU/Linux.' >&2; exit 64 ;;
esac

cp "$repository/stdlib/text.spg.json" "$source_dir/columns.component.json" "$work/standard/"
export MIZUME_CAPTURE_LLVM="$work/direct/program.ll"
export MIZUME_CAPTURE_CLANG=$(command -v clang)
cat >"$work/capture/clang" <<'EOF'
#!/bin/sh
for argument in "$@"; do
    if [ "${argument##*/}" = program.ll ] && [ -f "$argument" ]; then
        cp "$argument" "$MIZUME_CAPTURE_LLVM"
    fi
done
exec "$MIZUME_CAPTURE_CLANG" "$@"
EOF
chmod +x "$work/capture/clang"

(
    cd "$work/standard"
    "$compiler" call columns.spg.json deliver \
        '{"revision":0,"edits":[{"op":"assemble_component","component":"columns.component.json"}],"artifact":"dylib","output":"libmizume_csv.'"$suffix"'","receipt":"summary"}' >delivery.json
    "$compiler" call columns.spg.json build '{"artifact":"c_header","output":"mizume_csv.h"}' >header.json
    PATH="$work/capture:$PATH" "$compiler" call columns.spg.json build \
        '{"artifact":"object","output":"columns.o"}' >object.json
)

clang++ -std=c++17 -O2 -Wall -Wextra -Werror -Wpedantic -I "$work/standard" \
    "$source_dir/test_field_client.cpp" "$work/standard/libmizume_csv.$suffix" \
    -Wl,-rpath,"$work/standard" -o "$work/standard/checked-client"
"$work/standard/checked-client"

cd "$work/direct"
python3 "$source_dir/project_record_abi.py" "$work/standard/columns.spg.json" program.ll "$source_dir/project_fields.c" .
clang -x ir -O2 -Wno-override-module -fPIC -c columns.ll -o columns.o
clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -fPIC -c adapter.c -o adapter.o
if [ "$suffix" = dylib ]; then
    clang -dynamiclib columns.o adapter.o -Wl,-install_name,@rpath/libcolumns.dylib \
        -Wl,-exported_symbol,_mizume_csv_columns -Wl,-exported_symbol,_mizume_csv_columns_record \
        -o libcolumns.dylib
else
    clang -shared columns.o adapter.o -Wl,-soname,libcolumns.so -o libcolumns.so
fi

clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -I "$work/standard" \
    "$source_dir/project_fields.c" "libcolumns.$suffix" -Wl,-rpath,"$work/direct" -o project-buffer
clang -std=c17 -O2 -Wall -Wextra -Werror -Wpedantic -I . \
    project_record_fields.c "libcolumns.$suffix" -Wl,-rpath,"$work/direct" -o project-record
clang++ -std=c++17 -O2 -Wall -Wextra -Werror -Wpedantic -I . \
    "$source_dir/test_record_client.cpp" "libcolumns.$suffix" -Wl,-rpath,"$work/direct" -o checked-client
./checked-client
