#!/usr/bin/env bash
# Builds the patched ShareEnderChest mod into local-mods/.
# Needs a JDK (25 or later), curl and git. See patches/README.md.
set -euo pipefail

readonly COMMIT=7a177b1
readonly SOURCE="https://api.github.com/repos/aitecraft/shareenderchest/tarball/${COMMIT}"

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
output=$(cd -- "${here}/../.." && pwd)/local-mods
work=$(mktemp -d)
trap 'rm -rf -- "${work}"' EXIT

curl --fail --silent --show-error --location "${SOURCE}" |
  tar --extract --gzip --strip-components=1 --directory "${work}"
cd -- "${work}"
git init --quiet # keeps `git apply` from using a repository around the work folder
git apply --whitespace=nowarn "${here}/minecraft-26.4.patch"
sh ./gradlew --no-daemon --quiet build

mkdir -p -- "${output}"
rm -f -- "${output}"/shareenderchest-*.jar
find build/libs -name '*.jar' ! -name '*-sources.jar' -exec cp -- {} "${output}/" \;
ls -l -- "${output}"
