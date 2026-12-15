#!/bin/sh
# Usage: make-launchers.sh NAME ROOT RELATIVE_BINARY
#
# Writes /usr/local/bin/bridge-NAME (override the directory with LAUNCHER_DIR),
# which starts an executable taken from an Alpine image tree (ROOT) with that
# tree's own musl loader and libraries. Runs while the image is built and
# fails the build when the executable, its loader or a shared library is
# missing, so a broken bridge is found at build time and not at first start.
set -eu

[ "$#" -eq 3 ] || { echo "usage: $0 NAME ROOT RELATIVE_BINARY" >&2; exit 2; }
name=$1
root=${2%/}
binary=$root/$3
dir=${LAUNCHER_DIR:-/usr/local/bin}
launcher=$dir/bridge-$name

case $name in *[!a-z0-9]*|'') echo "make-launchers: invalid bridge name" >&2; exit 2;; esac
[ -f "$binary" ] && [ -x "$binary" ] || { echo "make-launchers: $binary is missing or not executable" >&2; exit 1; }

interp=$(readelf -lW "$binary" | sed -n 's/.*Requesting program interpreter: \([^]]*\)].*/\1/p')
if [ -z "$interp" ]; then
    # Statically linked executable: nothing to select.
    printf '#!/bin/sh\nexec %s "$@"\n' "$binary" > "$launcher"
else
    case $interp in /*) ;; *) echo "make-launchers: unexpected interpreter $interp" >&2; exit 1;; esac
    case $interp in *..*) echo "make-launchers: unexpected interpreter $interp" >&2; exit 1;; esac
    loader=$root$interp
    [ -x "$loader" ] || { echo "make-launchers: bundled loader $loader is missing" >&2; exit 1; }
    libs=$root/lib:$root/usr/lib:$root/usr/local/lib
    # Resolve every shared library now. Only a clear "cannot find library"
    # report fails the build; loaders without --list support are tolerated.
    report=$("$loader" --library-path "$libs" --list "$binary" 2>&1 || true)
    if printf '%s\n' "$report" | grep -qiE 'error loading shared library|error while loading shared libraries|not found'; then
        printf '%s\n' "$report" >&2
        echo "make-launchers: $binary has unresolved shared libraries" >&2
        exit 1
    fi
    printf '#!/bin/sh\nexec %s --library-path %s %s "$@"\n' "$loader" "$libs" "$binary" > "$launcher"
fi
chmod 755 "$launcher"
echo "make-launchers: $launcher -> $binary"
