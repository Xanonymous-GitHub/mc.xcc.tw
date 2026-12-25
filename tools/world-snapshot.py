#!/usr/bin/env python3
"""Check that a Minecraft upgrade did not lose world data.

Summarise a stopped world before and after an upgrade, then compare the two:

    world-snapshot.py take <world> <before.json>
    world-snapshot.py take <world> <after.json> --like <before.json>
    world-snapshot.py compare <before.json> <after.json>

A snapshot holds every player file, the shared ender chest, the game rules and a
sample of region files: the largest ones of each dimension plus a fixed random
choice. `--like` reads the same region files again. `compare` exits with 1 when it
finds a difference. A server that ran in between causes a few harmless ones, such
as mobs that moved to another chunk.

Needs Python 3.12 or later and no other packages.
"""

import argparse
import gzip
import json
import random
import struct
import sys
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

DIMENSIONS = ("overworld", "the_nether", "the_end")
SAMPLED_FILES = {"region": 5, "entities": 4}
SECTOR = 4096
NUMBERS = {1: "b", 2: "h", 3: "i", 4: "q", 5: "f", 6: "d"}


class NbtReader:
    """Read binary NBT into plain Python values. Byte and long arrays become their length."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.position = 0

    def read(self) -> Any:
        kind = self._number("b")
        self._string()
        return self._value(kind)

    def _number(self, code: str) -> Any:
        value = struct.unpack_from(f">{code}", self.data, self.position)[0]
        self.position += struct.calcsize(code)
        return value

    def _string(self) -> str:
        size = self._number("H")
        start = self.position
        self.position += size
        return self.data[start : self.position].decode("utf-8", "replace")

    def _array(self, width: int) -> int:
        size = self._number("i")
        self.position += size * width
        return size

    def _value(self, kind: int) -> Any:
        match kind:
            case 1 | 2 | 3 | 4 | 5 | 6:
                return self._number(NUMBERS[kind])
            case 7:
                return self._array(1)
            case 8:
                return self._string()
            case 9:
                kind = self._number("b")
                return [unwrap(self._value(kind)) for _ in range(self._number("i"))]
            case 10:
                compound = {}
                while kind := self._number("b"):
                    name = self._string()
                    compound[name] = self._value(kind)
                return compound
            case 11:
                return [self._number("i") for _ in range(self._number("i"))]
            case 12:
                return self._array(8)
        raise ValueError(f"unknown NBT type {kind}")


def unwrap(value: Any) -> Any:
    """Undo the `{"": value}` wrapper that NBT uses in lists of mixed types."""
    return value[""] if isinstance(value, dict) and value.keys() == {""} else value


def read_gzip(path: Path) -> Any:
    return NbtReader(gzip.decompress(path.read_bytes())).read()


def count_items(value: Any, counts: Counter[str]) -> Counter[str]:
    """Count item stacks at any depth, with their enchantments and custom names."""
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and "count" in value:
            counts[value["id"]] += value["count"]
            components = value.get("components") or {}
            counts["(custom name)"] += "minecraft:custom_name" in components
            for key in ("minecraft:enchantments", "minecraft:stored_enchantments"):
                for name, level in components.get(key, {}).items():
                    counts[f"{name} {level}"] += 1
        for child in value.values():
            count_items(child, counts)
    elif isinstance(value, list):
        for child in value:
            count_items(child, counts)
    return counts


def items_in(value: Any) -> dict[str, int]:
    return dict(sorted((+count_items(value, Counter())).items()))


def block_name(state: Any) -> str:
    # 26.3 changed {Name, Properties} to {id, properties}, or the name alone.
    return state if isinstance(state, str) else state.get("Name") or state["id"]


def ids(entries: list[dict]) -> dict[str, int]:
    return dict(sorted(Counter(entry["id"] for entry in entries).items()))


def summarise_chunk(chunk: dict, kind: str) -> dict:
    if kind == "entities":
        entities = chunk.get("Entities", [])
        # A dropped `id` keeps an entity with a `count` field from looking like an item.
        contents = [{k: v for k, v in e.items() if k != "id"} for e in entities]
        return {"entities": ids(entities), "items": items_in(contents)}
    sections = chunk.get("sections", [])
    containers = chunk.get("block_entities", [])
    # 26.4 parks the biomes of an old chunk in `noise_biomes` until the chunk is loaded
    # completely. Until then `biomes` holds a placeholder.
    unfinished = chunk.get("retrogen")
    parked = unfinished or str(chunk.get("status")).endswith("noise_biomes")
    biomes = "noise_biomes" if parked else "biomes"
    return {
        "status": unfinished["target_status"]
        if unfinished
        else chunk.get("status") or chunk.get("Status"),
        "blocks": sorted(
            {
                block_name(b)
                for s in sections
                for b in s.get("block_states", {}).get("palette", [])
            }
        ),
        "biomes": sorted(
            {b for s in sections for b in s.get(biomes, {}).get("palette", [])}
        ),
        "block entities": ids(containers),
        "items": items_in(containers),
    }


def summarise_region(path: Path, kind: str) -> dict[str, dict]:
    data = path.read_bytes()
    chunks = {}
    for index in range(1024 if len(data) >= 2 * SECTOR else 0):
        start = int.from_bytes(data[index * 4 : index * 4 + 3]) * SECTOR
        if not start:
            continue
        size, compression = struct.unpack_from(">IB", data, start)
        payload = data[start + 5 : start + 4 + size]
        try:
            match compression:
                case 1:
                    payload = gzip.decompress(payload)
                case 2:
                    payload = zlib.decompress(payload)
                case 3:
                    pass
                case _:
                    raise ValueError(f"unsupported compression {compression}")
            chunks[str(index)] = summarise_chunk(NbtReader(payload).read(), kind)
        except (ValueError, KeyError, struct.error, zlib.error, OSError) as error:
            chunks[str(index)] = {"unreadable": repr(error)}
    return chunks


def choose_regions(world: Path) -> list[str]:
    chooser = random.Random(7)
    chosen = []
    for dimension in DIMENSIONS:
        for kind, amount in SAMPLED_FILES.items():
            folder = world / "dimensions/minecraft" / dimension / kind
            files = sorted(
                folder.glob("*.mca"), key=lambda f: (-f.stat().st_size, f.name)
            )
            largest, others = files[:amount], files[amount:]
            chosen += largest + chooser.sample(others, min(amount, len(others)))
    return [str(path.relative_to(world)) for path in chosen]


def summarise_player(path: Path) -> dict:
    data = read_gzip(path)
    keys = ("XpLevel", "XpTotal", "Health", "Dimension", "Pos")
    return {"items": items_in(data), **{key: data.get(key) for key in keys}}


def take(world: Path, output: Path, like: Path | None) -> int:
    regions = (
        list(json.loads(like.read_text())["regions"]) if like else choose_regions(world)
    )
    regions = [name for name in regions if (world / name).exists()]
    paths = [world / name for name in regions]
    with ProcessPoolExecutor() as pool:
        chunks = pool.map(summarise_region, paths, [path.parent.name for path in paths])
        snapshot = {
            "players": {
                path.stem: summarise_player(path)
                for path in sorted((world / "players/data").glob("*.dat"))
            },
            "shared chest": items_in(read_gzip(world / "shareenderchest.sav"))
            if (world / "shareenderchest.sav").exists()
            else {},
            "game rules": read_gzip(world / "data/minecraft/game_rules.dat")["data"],
            "regions": dict(zip(regions, chunks, strict=True)),
        }
    output.write_text(json.dumps(snapshot))
    summaries = [
        chunk for region in snapshot["regions"].values() for chunk in region.values()
    ]
    unreadable = sum("unreadable" in chunk for chunk in summaries)
    print(
        f"{len(snapshot['players'])} players, {len(summaries)} chunks, {unreadable} unreadable"
    )
    return 1 if unreadable else 0


def differences(before: Any, after: Any, path: tuple[str, ...] = ()) -> list[tuple]:
    if isinstance(before, dict) and isinstance(after, dict):
        return [
            found
            for key in sorted(before.keys() | after.keys())
            for found in differences(before.get(key), after.get(key), (*path, key))
        ]
    return [] if before == after else [(path, before, after)]


def compare(before: Path, after: Path, limit: int) -> int:
    old, new = (json.loads(path.read_text()) for path in (before, after))
    exit_code = 0
    for part in old:
        found = differences(old[part], new[part])
        print(
            f"{part}: {len(old[part])} before, {len(new[part])} after, {len(found)} differences"
        )
        for path, was, now in found[:limit]:
            print(f"  {' > '.join(path)}: {str(was)[:150]} -> {str(now)[:150]}")
        exit_code |= bool(found)
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    taking = commands.add_parser("take", help="summarise a stopped world")
    taking.add_argument("world", type=Path)
    taking.add_argument("output", type=Path)
    taking.add_argument(
        "--like", type=Path, help="read the region files of this snapshot"
    )
    comparing = commands.add_parser("compare", help="list the differences")
    comparing.add_argument("before", type=Path)
    comparing.add_argument("after", type=Path)
    comparing.add_argument(
        "--limit", type=int, default=20, help="differences to print per part"
    )
    arguments = parser.parse_args()
    if arguments.command == "take":
        return take(arguments.world, arguments.output, arguments.like)
    return compare(arguments.before, arguments.after, arguments.limit)


if __name__ == "__main__":
    sys.exit(main())
