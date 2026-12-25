"""Start a throwaway server from a copy of a stopped server's data directory.

It uses the settings of the `mc` service in docker-compose.yml, runs without LuckPerms, and
accepts players without a Microsoft account. The original data stays untouched. Needs Docker.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
# Settings that need files or services this copy does not have.
SKIPPED = re.compile(r"RESOURCE_PACK|ICON|OPS|MODS|DATAPACKS|CONSOLE|GUI")


def run(*command: str | Path, check: bool = True, stdin: str | None = None) -> str:
    result = subprocess.run(
        command, capture_output=True, text=True, check=False, input=stdin
    )
    if check and result.returncode:
        raise SystemExit(
            f"{' '.join(map(str, command))}\n{result.stderr or result.stdout}"
        )
    return result.stdout + result.stderr


def compose_settings() -> tuple[str, dict[str, str]]:
    compose = REPOSITORY / "docker-compose.yml"
    os.environ["RCON_PASSWORD"] = "throwaway"
    config = json.loads(
        run("docker", "compose", "-f", compose, "config", "--format", "json")
    )
    service = config["services"]["mc"]
    settings = {
        k: v for k, v in service["environment"].items() if not SKIPPED.search(k)
    }
    return service["image"], settings


def copy_data(source: Path, target: Path) -> None:
    clone = ["-cR"] if platform.system() == "Darwin" else ["-R", "--reflink=auto"]
    run("cp", *clone, source, target)
    shutil.rmtree(target / "logs", ignore_errors=True)
    for jar in (target / "mods").glob("*.jar"):
        if "luckperms" in jar.name.lower():
            jar.unlink()


class Server:
    def __init__(
        self, name: str, image: str, data: Path, settings: dict, limits: list
    ) -> None:
        self.name, self.data = name, data
        variables = [
            part for key, value in settings.items() for part in ("-e", f"{key}={value}")
        ]
        mount = ["-v", f"{data}:/data"]
        publish = ["-p", "127.0.0.1::25565"]
        run(
            "docker",
            "run",
            "-d",
            "--name",
            name,
            *publish,
            *limits,
            *variables,
            *mount,
            image,
        )

    def wait_until_ready(self, timeout: int = 240) -> float:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            log = run("docker", "logs", self.name)
            if match := re.search(r"Done \(([\d.]+)s\)", log):
                return float(match[1])
            if (
                run("docker", "inspect", "-f", "{{.State.Running}}", self.name).strip()
                != "true"
            ):
                break
            time.sleep(2)
        raise SystemExit(f"the server did not start:\n{log[-3000:]}")

    def command(self, *commands: str) -> str:
        lines = "\n".join(commands) + "\n"
        output = run(
            "docker", "exec", "-i", self.name, "rcon-cli", check=False, stdin=lines
        )
        return re.sub(r"\x1b\[[0-9;]*m", "", output)

    def memory(self) -> str:
        usage = run(
            "docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", self.name
        )
        return usage.split("/")[0].strip()

    def pauses(self) -> list[float]:
        log = "".join(file.read_text() for file in self.data.glob("gc.log*"))
        return [
            float(ms)
            for ms in re.findall(
                r"Pause (?!.*start).*?([\d.]+)ms\s*$", log, re.MULTILINE
            )
        ]

    def port(self) -> int:
        return int(run("docker", "port", self.name, "25565/tcp").rsplit(":", 1)[1])

    def log(self) -> str:
        return re.sub(r"\x1b\[[0-9;]*m", "", run("docker", "logs", self.name))


@contextmanager
def throwaway_server(
    source: Path,
    changes: dict[str, str] | None = None,
    removed: Iterable[str] = (),
    limits: list[str] | None = None,
    prepare: Callable[[Path], None] = lambda data: None,
) -> Iterator[Server]:
    """Copy `source`, call `prepare` with the copy, and start a server from it."""
    # Copying a symlink would copy only the link, and the server would use the original.
    source = source.resolve()
    image, settings = compose_settings()
    settings |= changes or {}
    for key in removed:
        settings.pop(key, None)
    settings["ONLINE_MODE"] = "false"
    # Flags for another CPU type must not stop the server from starting here.
    settings["JVM_XX_OPTS"] = (
        "-XX:+IgnoreUnrecognizedVMOptions " + settings.get("JVM_XX_OPTS", "")
    ).strip()
    settings["JVM_OPTS"] = settings.get("JVM_OPTS", "") + " -Xlog:gc:file=/data/gc.log"
    # The copy sits next to the original, because a cheap clone needs the same file system.
    work = Path(tempfile.mkdtemp(prefix="throwaway-", dir=source.parent))
    name = f"mc-{work.name}"
    try:
        copy_data(source, work / "data")
        prepare(work / "data")
        yield Server(name, image, work / "data", settings, limits or [])
    finally:
        run("docker", "rm", "-f", name, check=False)
        shutil.rmtree(work, ignore_errors=True)
