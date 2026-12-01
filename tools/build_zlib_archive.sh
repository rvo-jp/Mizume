#!/bin/sh
set -eu

if [ "$#" -ne 3 ]; then
    printf '%s\n' "Usage: $0 ADAPTER_C ZLIB_GIT_DIRECTORY DESTINATION" >&2
    exit 2
fi

source_revision=da607da739fa6047df13e66a2af6b8bec7c2a498
adapter=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
zlib_source=$(cd "$2" && pwd)
mkdir -p "$3"
destination=$(cd "$3" && pwd)
tools=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

cc=clang
architecture=
position_independent=
case "$(uname -s)/$(uname -m)" in
    Darwin/arm64) ;;
    Darwin/x86_64) architecture="-arch x86_64"; cc="clang $architecture" ;;
    Linux/aarch64|Linux/x86_64) position_independent=-fPIC ;;
    *)
        printf '%s\n' "No approved archive build for this target." >&2
        exit 2
        ;;
esac

git -C "$zlib_source" archive --format=tar --output="$work/zlib.tar" "$source_revision"
cd "$work"
tar -xf zlib.tar
CC="$cc" CFLAGS="-std=gnu17 -O2 ${position_independent:+-fPIC }-Dfdopen=fdopen -Wno-deprecated-non-prototype" \
    ./configure --static >&2
make -j2 libz.a >&2
# The optional architecture contains two separate clang arguments.
# shellcheck disable=SC2086
clang $architecture $position_independent -std=c17 -O2 -Wall -Wextra -Werror \
    -I . -c "$adapter" -o adapter.o

case "$(uname -s)" in
    Darwin)
        libtool -static -D -o verified-gzip.a adapter.o libz.a
        python3 "$tools/normalize_darwin_archive.py" verified-gzip.a
        ;;
    Linux) printf '%s\n' 'CREATE verified-gzip.a' 'ADDMOD adapter.o' 'ADDLIB libz.a' 'SAVE' 'END' | ar -M ;;
esac

if [ "$(uname -s)" = Darwin ]; then
    digest=$(shasum -a 256 verified-gzip.a)
else
    digest=$(sha256sum verified-gzip.a)
fi
digest=${digest%% *}
cp verified-gzip.a "$destination/$digest.a"
cp LICENSE "$destination/zlib-LICENSE"
printf '%s\n' "$digest"
