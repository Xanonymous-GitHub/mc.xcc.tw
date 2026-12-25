#!/usr/bin/env python3
"""Find Minecraft classes, methods and fields that mods use but the server lacks.

A mod built for an older version can load without errors and still crash the server
later, because Java only resolves a method when the line that calls it first runs.
This reads the bytecode of every mod (nested jars included) and resolves each
reference to net.minecraft and com.mojang against the server jar.

  check-mod-links.py --server <server.jar> --client <client.jar> <mods-dir-or-jar>...

<server.jar> is the unpacked server (META-INF/versions/<v>/server-<v>.jar inside
Mojang's download, or versions/<v>/ in the server's data folder). Works for 26.1 and
later, where Mojang ships readable names.

A reference counts as broken when neither the server jar nor the client jar has it.
References that only the client jar has are client code, which a dedicated server never
runs, so they are just counted. Methods that a mod's own interface declares are skipped,
because Fabric mods add those to Minecraft classes at run time. A finding is a lead, not
proof: optional compatibility code may be guarded by a version check.
Exits with 1 when something is broken. Standard library only.
"""

import argparse
import collections
import io
import struct
import sys
import zipfile
from pathlib import Path

CHECKED = ("net/minecraft/", "com/mojang/")
INTERFACE = 0x0200
# Declared by java.lang.Object and java.lang.Enum, which are in neither jar.
OBJECT_METHODS = frozenset(
    [
        "getClass",
        "hashCode",
        "equals",
        "toString",
        "notify",
        "notifyAll",
        "wait",
        "clone",
        "name",
        "ordinal",
        "compareTo",
        "getDeclaringClass",
    ]
)
ENTRY_SIZE = {
    3: 4,
    4: 4,
    7: 2,
    8: 2,
    9: 4,
    10: 4,
    11: 4,
    12: 4,
    15: 3,
    16: 2,
    17: 4,
    18: 4,
    19: 2,
    20: 2,
}


class ClassFile:
    """The parts of a class file that matter for linking."""

    def __init__(self, data):
        self.data, self.pool, pos = data, {}, 10
        count = struct.unpack_from(">H", data, 8)[0]
        index = 1
        while index < count:
            tag = data[pos]
            pos += 1
            if tag == 1:
                length = struct.unpack_from(">H", data, pos)[0]
                self.pool[index] = (
                    tag,
                    data[pos + 2 : pos + 2 + length].decode("utf-8", "replace"),
                )
                pos += 2 + length
            elif tag in (5, 6):  # long and double take two slots
                pos += 8
                index += 1
            else:
                size = ENTRY_SIZE[tag]
                if tag in (7, 9, 10, 11, 12):
                    self.pool[index] = (
                        tag,
                        *struct.unpack_from(">" + "H" * (size // 2), data, pos),
                    )
                pos += size
            index += 1
        self.access, this, parent, interfaces = struct.unpack_from(">HHHH", data, pos)
        pos += 8
        self.name = self.class_name(this)
        self.parents = [self.class_name(parent)] if parent else []
        self.parents += [
            self.class_name(i) for i in struct.unpack_from(f">{interfaces}H", data, pos)
        ]
        pos += 2 * interfaces
        self.members = set()
        for _ in range(2):
            pos = self.read_members(pos)

    def text(self, index):
        return self.pool[index][1]

    def class_name(self, index):
        return self.text(self.pool[index][1])

    def read_members(self, pos):
        count = struct.unpack_from(">H", self.data, pos)[0]
        pos += 2
        for _ in range(count):
            _, name, descriptor, attributes = struct.unpack_from(
                ">HHHH", self.data, pos
            )
            self.members.add((self.text(name), self.text(descriptor)))
            pos += 8
            for _ in range(attributes):
                pos += 6 + struct.unpack_from(">I", self.data, pos + 2)[0]
        return pos

    def references(self):
        """Yield (owner, name, descriptor) for members and (owner, None, None) for classes."""
        for entry in self.pool.values():
            if entry[0] in (9, 10, 11):
                pair = self.pool[entry[2]]
                yield self.class_name(entry[1]), self.text(pair[1]), self.text(pair[2])
            elif entry[0] == 7:
                yield self.text(entry[1]), None, None


def classes(source, label=""):
    """Yield (label, ClassFile) for a jar, a directory of jars, and nested jars."""
    if isinstance(source, Path) and source.is_dir():
        for jar in sorted(source.rglob("*.jar")):
            yield from classes(jar)
        return
    label = label or source.name
    with zipfile.ZipFile(source) as jar:
        for name in jar.namelist():
            if name.endswith(".class") and not name.startswith("META-INF/"):
                yield label, ClassFile(jar.read(name))
            elif name.endswith(".jar"):
                nested = io.BytesIO(jar.read(name))
                yield from classes(nested, f"{label} > {name.rsplit('/', 1)[-1]}")


def resolve(known, owner, member):
    """Return True (found), False (missing) or None (a parent is not available)."""
    unknown, queue, seen = False, [owner], set()
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        found = known.get(name)
        if not found:
            unknown |= name not in (
                "java/lang/Object",
                "java/lang/Record",
                "java/lang/Enum",
            )
            continue
        if member in found.members:
            return True
        queue += found.parents
    if member[0] in OBJECT_METHODS:
        return True
    return None if unknown else False


def load(jars):
    return {found.name: found for jar in jars for _, found in classes(jar)}


def is_missing(known, owner, name, descriptor):
    if owner not in known:
        return True
    return name is not None and resolve(known, owner, (name, descriptor)) is False


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument(
        "--library", type=Path, action="append", default=[], help="jar or folder"
    )
    parser.add_argument("mods", type=Path, nargs="+")
    args = parser.parse_args()

    mods = [entry for source in args.mods for entry in classes(source)]
    shared = {found.name: found for _, found in mods} | load(args.library)
    server = shared | load([args.server])
    client = shared | load([args.client])
    injected = {
        member
        for _, found in mods
        if found.access & INTERFACE
        for member in found.members
    }

    broken, client_only = collections.defaultdict(set), 0
    for label, found in mods:
        for owner, name, descriptor in found.references():
            owner = owner.lstrip("[").removeprefix("L").removesuffix(";")
            if not owner.startswith(CHECKED) or (name, descriptor) in injected:
                continue
            if not is_missing(server, owner, name, descriptor):
                continue
            if is_missing(client, owner, name, descriptor):
                broken[label].add(
                    (f"{owner}.{name}{descriptor}" if name else owner, found.name)
                )
            else:
                client_only += 1

    print(f"{client_only} client-only references ignored")
    print(f"{sum(map(len, broken.values()))} broken references in {len(broken)} jars")
    for label, items in sorted(broken.items()):
        print(f"\n{label}")
        for reference, user in sorted(items):
            print(f"  {reference}\n    used by {user}")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
