#!/usr/bin/env bash
# Builds the patched ShareEnderChest mod into local-mods/.
# Needs a JDK (25 or later) and git. See patches/README.md.
set -euo pipefail

# The full hash matters: git checks that the downloaded files match it.
readonly COMMIT=7a177b17e8338210221a9dde3d6015d16ee8fb51
readonly SOURCE=https://github.com/aitecraft/shareenderchest.git

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
output=$(cd -- "${here}/../.." && pwd)/local-mods
work=$(mktemp -d)
trap 'rm -rf -- "${work}"' EXIT

cd -- "${work}"
git init --quiet
git fetch --quiet --depth 1 "${SOURCE}" "${COMMIT}"
git checkout --quiet --detach "${COMMIT}"
git apply --whitespace=nowarn "${here}/minecraft-26.4.patch"
sh ./gradlew --no-daemon --quiet build

mkdir -p -- "${output}"
rm -f -- "${output}"/shareenderchest-*.jar
find build/libs -name '*.jar' ! -name '*-sources.jar' -exec cp -- {} "${output}/" \;
ls -l -- "${output}"
