#!/usr/bin/env python3
"""Check that a plain Minecraft client, without any mods, can join the server.

    check-plain-client.py <data directory> [--set KEY=VALUE ...]

Players must not need any mod or datapack. A server mod breaks this when it adds an entry
to a registry that Fabric API compares while a player joins, for example a block or a game
rule. The server log shows nothing unusual then, so test it before each upgrade.

Starts a throwaway server from a copy of a stopped server's data directory, joins like a
plain client, stays for a few seconds, and prints the reason if the server refuses. The
exit code is 0 only if the client got into the world.

It tests the mods inside the data directory and warns if they differ from mods.txt and
local-mods. It does not read the contents of the registries, as a real client does.

The packet numbers come from the server's own data generator, so they always fit the
version. Needs Docker and Python 3.12 or later.
"""

import argparse
import io
import json
import re
import socket
import struct
import sys
import time
import uuid
import zlib
from pathlib import Path
from urllib.parse import unquote

from throwaway_server import REPOSITORY, Server, run, throwaway_server

COMPRESSION = 2  # flag in the login packets that switch connection options on
PACK_ACCEPTED, PACK_DOWNLOADED, PACK_LOADED = 3, 4, 0
PATIENCE = 60  # seconds that joining may take


def varint(value: int) -> bytes:
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def read_varint(stream: io.BufferedIOBase) -> int:
    value = shift = 0
    while True:
        byte = stream.read(1)
        if not byte:
            raise ConnectionError("the server closed the connection")
        value |= (byte[0] & 0x7F) << shift
        if byte[0] < 0x80:
            return value
        shift += 7


def text(value: str) -> bytes:
    return varint(len(value.encode())) + value.encode()


def readable(data: bytes) -> str:
    """Show the words of a chat component without decoding its format."""
    words = re.findall(r"[^\x00-\x1f\ufffd]{4,}", data.decode("utf-8", "replace"))
    return " | ".join(words)


class PlainClient:
    def __init__(self, port: int, packets: dict) -> None:
        self.socket = socket.create_connection(("127.0.0.1", port), 30)
        self.stream = self.socket.makefile("rb")
        self.packets, self.phase = packets, "handshake"
        self.threshold = 0
        self.compress_in = self.compress_out = False

    def send(self, name: str, body: bytes = b"") -> None:
        number = self.packets[self.phase]["serverbound"][f"minecraft:{name}"]
        data = varint(number["protocol_id"]) + body
        if self.compress_out:
            large = len(data) >= self.threshold
            data = varint(len(data)) + zlib.compress(data) if large else b"\0" + data
        self.socket.sendall(varint(len(data)) + data)

    def receive(self) -> tuple[str, bytes]:
        stream = io.BytesIO(self.stream.read(read_varint(self.stream)))
        if self.compress_in and read_varint(stream):
            stream = io.BytesIO(zlib.decompress(stream.read()))
        number = read_varint(stream)
        for name, packet in self.packets[self.phase]["clientbound"].items():
            if packet["protocol_id"] == number:
                return name.removeprefix("minecraft:"), stream.read()
        raise ValueError(f"unknown packet {number} in the {self.phase} phase")

    def apply_options(self, flags: int, reply: str) -> None:
        """The reply still uses the old options, everything after it the new ones."""
        self.compress_in |= bool(flags & COMPRESSION)
        self.send(reply)
        self.compress_out |= bool(flags & COMPRESSION)

    def join(self, protocol: int, stay: float) -> str | None:
        """Join and return None, or the reason why that was not possible."""
        address = text("localhost") + struct.pack(">H", 25565)
        self.send("intention", varint(protocol) + address + varint(2))
        self.phase = "login"
        self.send("hello", text("PlainClient") + uuid.uuid4().bytes)
        give_up_at, leave_at = time.monotonic() + PATIENCE, None
        while leave_at is None or time.monotonic() < leave_at:
            name, body = self.receive()
            if leave_at is None and time.monotonic() > give_up_at:
                return f"{self.phase} phase: no progress. Does the server have enough memory?"
            match self.phase, name:
                case _, "disconnect" | "login_disconnect":
                    return f"{self.phase} phase: {readable(body)}"
                case "login", "setup_compression":
                    self.threshold = read_varint(io.BytesIO(body))
                case "login", "apply_options":
                    self.apply_options(body[0], "options_applied")
                case "login", "custom_query":  # a plain client knows no mod's questions
                    self.send(
                        "custom_query_answer",
                        varint(read_varint(io.BytesIO(body))) + b"\0",
                    )
                case "login", "login_finished":
                    self.apply_options(body[-1], "login_acknowledged")
                    self.phase = "configuration"
                    brand = text("minecraft:brand") + text("vanilla")
                    self.send("custom_payload", brand)
                case "login", "key":
                    return "the server wants a Microsoft account, use offline mode"
                case _, "keep_alive":
                    self.send("keep_alive", body)
                case _, "ping":
                    self.send("pong", body)
                case "configuration", "select_known_packs":
                    self.send("select_known_packs", varint(0))
                case "configuration", "code_of_conduct":
                    self.send("accept_code_of_conduct")
                case "configuration", "resource_pack_push":
                    for state in PACK_ACCEPTED, PACK_DOWNLOADED, PACK_LOADED:
                        self.send("resource_pack", body[:16] + varint(state))
                case "configuration", "finish_configuration":
                    self.send("finish_configuration")
                    self.phase = "play"
                case "play", "login":
                    leave_at = time.monotonic() + stay
        return None


def packet_numbers(server: Server) -> tuple[int, dict]:
    """Let the vanilla server jar describe its own protocol."""
    script = """
        jar="/data/.fabric/server/$VERSION-server.jar"; cd "$(mktemp -d)"
        java -DbundlerMainClass=net.minecraft.data.Main -jar "$jar" --reports >log 2>&1 || cat log
        unzip -p "$jar" version.json; echo; echo ===; cat generated/reports/packets.json
    """
    output = run("docker", "exec", server.name, "bash", "-c", script)
    version, _, packets = output.partition("===")
    protocol = re.search(r'"protocol_version":\s*(\d+)', version)
    if not protocol:
        raise SystemExit(f"could not read the protocol:\n{output[-2000:]}")
    return int(protocol[1]), json.loads(packets)


def warn_about_other_mods(data: Path) -> None:
    """The result says nothing about mods that are not in the data directory yet."""
    links = (REPOSITORY / "mods.txt").read_text().splitlines()
    wanted = {unquote(link.rsplit("/", 1)[1]) for link in links if link[:4] == "http"}
    wanted |= {jar.name for jar in (REPOSITORY / "local-mods").glob("*.jar")}
    present = {jar.name for jar in (data / "mods").glob("*.jar")}
    for title, names in (
        ("NOT TESTED, only in this repository", wanted - present),
        ("tested, but not in this repository", present - wanted),
    ):
        for name in sorted(names):
            print(f"WARNING: {title}: {name}", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("data", type=Path, help="data directory of a stopped server")
    parser.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--stay", type=float, default=10, help="seconds in the world")
    arguments = parser.parse_args()

    warn_about_other_mods(arguments.data)
    changes = dict(item.split("=", 1) for item in arguments.set)
    with throwaway_server(arguments.data, changes) as server:
        server.wait_until_ready()
        server.command("whitelist off")
        protocol, packets = packet_numbers(server)
        client = PlainClient(server.port(), packets)
        try:
            problem = client.join(protocol, arguments.stay)
        except (OSError, ValueError) as error:
            problem = f"{client.phase} phase: {error}"
        joined = "PlainClient joined the game" in server.log()
    if problem or not joined:
        sys.exit(f"REFUSED: {problem or 'the server log shows no join'}")
    print("OK: a plain Minecraft client can join")


if __name__ == "__main__":
    main()
