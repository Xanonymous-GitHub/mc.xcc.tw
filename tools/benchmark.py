#!/usr/bin/env python3
"""Measure how well the server loads chunks for several fast players.

    benchmark.py <data directory> [--set KEY=VALUE ...] [--unset KEY ...]

Starts a throwaway server from a copy of a stopped server's data directory, with the
settings of the `mc` service in docker-compose.yml. `--set` and `--unset` change one
setting, so that two runs show its effect. Carpet's fake players then fly in straight
lines over terrain that exists, over the same terrain again, and over terrain that has
to be generated. An unmeasured flight elsewhere comes first, because Java needs time to
compile the code it uses most. The second visit mostly comes from memory.

Two runs with equal settings differ by up to 15 percentage points. Repeat a comparison
before you trust a small difference.

Results per phase:
  ready N    how often the terrain N blocks ahead of a player was loaded in time. A
             Carpet script reads this, because commands such as `execute if block`
             make the server wait for the chunk and so spoil the measurement
  tick rate  100 % is 20 ticks per second
  tick time  worst values that `/tick query` reported while the players moved

The original data stays untouched. Needs Docker and Python 3.12 or later.
"""

import argparse
import json
import re
import time
from collections import defaultdict
from pathlib import Path

from throwaway_server import Server, throwaway_server

AHEAD = (32, 64, 80)
SPACING = 40  # chunks between two players, so that they share no terrain
HEIGHT = 200


def write_script(world: Path, speed: float) -> None:
    path = world / "scripts/benchmark.sc"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"""\
// Moves the fake players and counts how often the terrain ahead of them is loaded.
__config() -> {{'scope' -> 'global', 'stay_loaded' -> true}};
global_moving = false;
global_count = {{}};

start() -> (global_count = {{'ticks' -> 0}}; global_moving = true; null);
stop() -> (global_moving = false; encode_json(global_count));

__on_tick() -> if(global_moving,
    for(player('*'),
        flyer = _;
        [x, y, z] = pos(flyer);
        global_count:'ticks' += 1;
        for({list(AHEAD)},
            if(generation_status([x + _, y, z]) == 'full', global_count:str(_) += 1)
        );
        modify(flyer, 'pos', [x + {speed}, {HEIGHT}, z])
    )
);
""")


def explored_lanes(world: Path, players: int) -> list[tuple[int, int]]:
    """Find long rows of existing chunks and return a start chunk (x, z) for each player."""
    rows = defaultdict(set)
    for file in (world / "dimensions/minecraft/overworld/region").glob("r.*.mca"):
        region_x, region_z = (int(part) for part in file.name.split(".")[1:3])
        with file.open("rb") as region:
            header = region.read(4096)
        for index in range(len(header) // 4):
            if header[index * 4 : index * 4 + 3] != b"\0\0\0":
                rows[region_z * 32 + index // 32].add(region_x * 32 + index % 32)
    runs = []
    for z, columns in rows.items():
        start = previous = None
        for x in [*sorted(columns), None]:
            if previous is None or x != previous + 1:
                if previous is not None:
                    runs.append((previous - start + 1, z, start))
                start = x
            previous = x
    lanes = []
    for _, z, x in sorted(runs, reverse=True):
        if all(abs(z - other) >= SPACING for _, other in lanes):
            lanes.append((x + 8, z))
        if len(lanes) == players:
            return lanes
    raise SystemExit(f"found only {len(lanes)} separate rows of existing terrain")


def fly(server: Server, lanes: list[tuple[int, int]], seconds: int) -> dict[str, str]:
    for index, (x, z) in enumerate(lanes):
        place = f"{x * 16} {HEIGHT} {z * 16}"
        server.command(
            f"player fly{index} spawn at {place} facing -90 0 in minecraft:overworld in creative"
        )
        server.command(f"tp fly{index} {place} -90 0")
    time.sleep(8)
    pauses = len(server.pauses())
    server.command("script in benchmark run start()")
    started, worst = time.monotonic(), {"average": 0.0, "P95": 0.0, "P99": 0.0}
    while time.monotonic() < started + seconds:
        time.sleep(5)  # `/tick query` covers the last 100 ticks
        report = server.command("tick query").replace(
            "Average time per tick", "average"
        )
        for name, highest in worst.items():
            if match := re.search(rf"{name}: ([\d.]+)ms", report):
                worst[name] = max(highest, float(match[1]))
    result = server.command("script in benchmark run stop()")
    elapsed = time.monotonic() - started
    count = json.loads(re.search(r"\{.*?\}", result)[0])
    pauses = server.pauses()[pauses:]
    ticks = max(count["ticks"], 1)
    return {
        **{f"ready {n}": f"{100 * count.get(str(n), 0) / ticks:.0f} %" for n in AHEAD},
        "tick rate": f"{100 * ticks / len(lanes) / 20 / elapsed:.0f} %",
        "tick time": " / ".join(
            f"{name} {value:.0f} ms" for name, value in worst.items()
        ),
        "GC pauses": f"{len(pauses)}, total {sum(pauses):.0f} ms, max {max(pauses, default=0):.0f} ms",
        "memory": server.memory(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("data", type=Path, help="data directory of a stopped server")
    parser.add_argument("--label", default="benchmark")
    parser.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--unset", action="append", default=[], metavar="KEY")
    parser.add_argument("--players", type=int, default=4)
    parser.add_argument("--speed", type=float, default=2.0, help="blocks per tick")
    parser.add_argument("--seconds", type=int, default=35, help="length of each phase")
    parser.add_argument("--cpus", default="3")
    parser.add_argument("--memory", default="23g", help="memory limit of the container")
    arguments = parser.parse_args()

    lanes = explored_lanes(arguments.data / "world", 2 * arguments.players)
    explored, warm_up = lanes[: arguments.players], lanes[arguments.players :]
    phases = {
        "existing terrain": explored,
        "existing terrain, second visit": explored,
        "new terrain": [(12000, 12000 + n * SPACING) for n in range(arguments.players)],
    }
    with throwaway_server(
        arguments.data,
        dict(item.split("=", 1) for item in arguments.set),
        arguments.unset,
        ["--cpus", arguments.cpus, "--memory", arguments.memory],
        lambda data: write_script(data / "world", arguments.speed),
    ) as server:
        seconds = server.wait_until_ready()
        print(f"## {arguments.label}: ready after {seconds:.1f} s", flush=True)
        fly(server, warm_up, arguments.seconds)
        for phase, lanes in phases.items():
            print(f"{phase}:", flush=True)
            for key, value in fly(server, lanes, arguments.seconds).items():
                print(f"  {key:10} {value}", flush=True)


if __name__ == "__main__":
    main()
