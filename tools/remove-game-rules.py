#!/usr/bin/env python3
"""Remove the game rules of a mod from a world, before the mod itself is removed.

    remove-game-rules.py <world> <namespace>        for example: remove-game-rules.py world axiom

Minecraft 26.4 rejects the whole `game_rules.dat` if it names a rule that no mod provides
any more, and then resets every rule to its default, `keep_inventory` included. Stop the
server first. The old file stays next to the new one as `game_rules.dat.before-<namespace>`.
Works for rules that are on or off, the only kind that mods here have used.
"""

import gzip
import os
import re
import shutil
import stat
import sys
from pathlib import Path

BYTE_TAG = (
    1  # NBT: type, two bytes with the length of the name, name, one byte of content
)


def without_rules(data: bytes, namespace: str) -> tuple[bytes, dict[str, bool]]:
    prefix = f"{namespace}:".encode()
    kept, removed, position = bytearray(), {}, 0
    while position < len(data):
        start = position + 3
        end = start + int.from_bytes(data[position + 1 : start])
        name = data[start:end]
        if (
            data[position] == BYTE_TAG
            and name.startswith(prefix)
            and re.fullmatch(rb"[a-z0-9_:./-]+", name)
        ):
            removed[name.decode()] = bool(data[end])
            position = end + 1
        else:
            kept.append(data[position])
            position += 1
    if prefix in kept:
        raise SystemExit(
            f"some rules of {namespace} are not on/off rules, nothing done"
        )
    return bytes(kept), removed


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    path, namespace = Path(sys.argv[1]) / "data/minecraft/game_rules.dat", sys.argv[2]
    owner = path.lstat()
    if not stat.S_ISREG(owner.st_mode):
        raise SystemExit(f"{path} is not a regular file, nothing done")
    if os.geteuid() == 0:  # act as the owner, who can only change their own files
        if owner.st_uid == 0:
            raise SystemExit(f"{path} belongs to root, nothing done")
        os.setgroups([])
        os.setgid(owner.st_gid)
        os.setuid(owner.st_uid)
    kept, removed = without_rules(gzip.decompress(path.read_bytes()), namespace)
    if not removed:
        print(f"no rules of {namespace} found")
        return
    shutil.copy2(path, path.with_name(f"{path.name}.before-{namespace}"))
    new = path.with_name(f"{path.name}.new")
    with new.open("wb") as file:
        file.write(gzip.compress(kept))
        file.flush()
        os.fsync(file.fileno())
    new.chmod(owner.st_mode & 0o777)
    new.replace(path)
    for rule, value in removed.items():
        print(f"removed {rule} = {str(value).lower()}")


if __name__ == "__main__":
    main()
