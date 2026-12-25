#!/usr/bin/env python3
"""Port datapacks that have no official build for the current Minecraft version.

Targets Minecraft 26.4.x (data pack format 129.0). Uses only the standard library.

  port-datapacks.py ftmc <original.zip> <output.zip>
      Rewrites the FTMC packs (made for 1.21): game rule names, block entity ids,
      block state fields, and text components stored as JSON strings. It also makes
      Bullet Cart move its carts without teleports (see PUSH below).

  port-datapacks.py mod-fixes <official-incendium-26.3-mod.jar> <output.zip>
      Writes a small override pack for mods whose official jar has broken data.
      The jars stay untouched. It holds three fixes, each removable on its own:
        incendium        density functions 26.4 cannot read (drop once Incendium
                         has its own 26.4 build)
        incendium        plants that 5.5.4 removed, but that castles in worlds from
                         older versions still refer to (keep for this world)
        vanilla_refresh  a block tag that 1.4.33 refers to but does not ship, used
                         only by an archived function that nothing calls
"""

import json
import re
import sys
import zipfile

PACK_FORMAT = [129, 0]
GAMERULES = {
    "commandBlockOutput": "command_block_output",
    "logAdminCommands": "log_admin_commands",
}
CLICK_FIELD = {
    "run_command": "command",
    "suggest_command": "command",
    "open_url": "url",
    "change_page": "page",
}
# Bullet Cart pushes a cart with up to ten teleports per tick. Each one also teleports the
# rider, and the game ignores a rider's movement until the client confirms the newest one.
# The active area then falls behind, and the cart slows down or stops. Changing the
# position directly has no such effect. 1 km/h is 125/9 thousandths of a block per tick.
PUSH_PATH = "data/ftmc/function/bcartv2/engine/push.mcfunction"
PUSH = """\
# Move the cart by its ftbcspeed (km/h) along one axis, without a teleport.
# Arguments: axis (0 = x, 2 = z), sign (+ or -)
scoreboard players operation @s ftbc_reg_0 = @s ftbcspeed
scoreboard players set @s ftbc_reg_const 125
scoreboard players operation @s ftbc_reg_0 *= @s ftbc_reg_const
scoreboard players set @s ftbc_reg_const 9
scoreboard players operation @s ftbc_reg_0 /= @s ftbc_reg_const
$execute store result score @s ftbc_reg_1 run data get entity @s Pos[$(axis)] 1000
$scoreboard players operation @s ftbc_reg_1 $(sign)= @s ftbc_reg_0
$execute store result entity @s Pos[$(axis)] double 0.001 run scoreboard players get @s ftbc_reg_1
"""
PUSH_DIRECTIONS = {
    "east": (0, "+"),
    "west": (0, "-"),
    "south": (2, "+"),
    "north": (2, "-"),
}
# The plants only have to exist: without them, the game drops the castle piece.
REMOVED_INCENDIUM_PLANTS = {
    "crimson_vegetation": "minecraft:crimson_forest_vegetation",
    "twisting_vines": "minecraft:twisting_vines",
    "warped_vegetation": "minecraft:warped_forest_vegetation",
}


class Raw(str):
    """An unquoted SNBT token (number, boolean, bare word), kept exactly as written."""


class Parser:
    """Reads the SNBT subset used in commands, and item component lists."""

    def __init__(self, text, pos=0):
        self.text, self.pos = text, pos

    def ws(self):
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def peek(self):
        self.ws()
        return self.text[self.pos]

    def expect(self, char):
        if self.peek() != char:
            raise ValueError(
                f"expected {char!r} at {self.pos}: {self.text[self.pos : self.pos + 40]!r}"
            )
        self.pos += 1

    def string(self):
        quote, out = self.text[self.pos], []
        self.pos += 1
        while self.text[self.pos] != quote:
            if self.text[self.pos] == "\\":
                self.pos += 1
                char = self.text[self.pos]
                out.append({"n": "\n", "t": "\t"}.get(char, char))
            else:
                out.append(self.text[self.pos])
            self.pos += 1
        self.pos += 1
        return "".join(out)

    def token(self):
        self.ws()
        match = re.compile(r"[^\s,:=\[\]{}\"']+").match(self.text, self.pos)
        if not match:
            raise ValueError(f"expected a token at {self.pos}")
        self.pos = match.end()
        return Raw(match[0])

    def pairs(self, opening, separator, closing):
        self.expect(opening)
        out = {}
        while self.peek() != closing:
            key = self.string() if self.peek() in "\"'" else self.key()
            self.expect(separator)
            out[str(key)] = self.value()
            if self.peek() == ",":
                self.pos += 1
        self.pos += 1
        return out

    def key(self):
        self.ws()
        # Component names contain ':' (minecraft:lore=...), compound keys do not.
        match = re.compile(r"[\w.+-]+(?::[\w./+-]+(?==))?").match(self.text, self.pos)
        if not match:
            raise ValueError(f"expected a key at {self.pos}")
        self.pos = match.end()
        return match[0]

    def value(self):
        char = self.peek()
        if char == "{":
            return self.pairs("{", ":", "}")
        if char == "[":
            self.pos += 1
            out = []
            while self.peek() != "]":
                out.append(self.value())
                if self.peek() == ",":
                    self.pos += 1
            self.pos += 1
            return out
        return self.string() if char in "\"'" else self.token()


def snbt(value):
    if isinstance(value, Raw):
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    if isinstance(value, list):
        return "[" + ",".join(map(snbt, value)) + "]"
    return "{" + ",".join(f"{key}:{snbt(item)}" for key, item in value.items()) + "}"


def modern_text(node):
    """Rename the click and hover event fields that changed in 1.21.5."""
    if isinstance(node, list):
        return [modern_text(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, item in node.items():
        if key == "clickEvent":
            field = CLICK_FIELD[item["action"]]
            out["click_event"] = {"action": item["action"], field: item["value"]}
        elif key == "hoverEvent":
            if item["action"] != "show_text":
                raise ValueError(f"unhandled hover action {item['action']}")
            content = item.get("contents", item.get("value"))
            out["hover_event"] = {"action": "show_text", "value": modern_text(content)}
        else:
            out[key] = modern_text(item)
    return out


def text_component(value):
    """Turn a JSON string into the component it describes."""
    if not isinstance(value, str) or isinstance(value, Raw):
        return value
    try:
        return modern_text(json.loads(value, strict=False))
    except json.JSONDecodeError:
        return value


def modern_components(components):
    for key, value in components.items():
        name = key.removeprefix("minecraft:")
        if name == "custom_name":
            components[key] = text_component(value)
        elif name == "lore":
            components[key] = [text_component(line) for line in value]
        elif name == "written_book_content":
            for page in value["pages"]:
                page["raw"] = text_component(page["raw"])
        elif name == "block_entity_data":
            value["id"] = re.sub(
                r"\w+_sign$",
                "sign",
                re.sub(r"\w+_command_block$", "command_block", value["id"]),
            )
            for side in ("front_text", "back_text"):
                if side in value:
                    value[side]["messages"] = [
                        text_component(line) for line in value[side]["messages"]
                    ]
    return components


def modern_entity(entity):
    if "CustomName" in entity:
        entity["CustomName"] = text_component(entity["CustomName"])
    if "DisplayState" in entity:
        state = entity["DisplayState"]
        renamed = {"id": "minecraft:" + state["Name"].removeprefix("minecraft:")}
        if "Properties" in state:
            renamed["properties"] = state["Properties"]
        entity["DisplayState"] = renamed
        entity.pop("CustomDisplayTile", None)  # implied by DisplayState since 1.21.5
    return entity


def port_line(line):
    if line.lstrip().startswith("#"):
        return line
    line = re.sub(
        r"\bgamerule (\w+)", lambda m: f"gamerule {GAMERULES.get(m[1], m[1])}", line
    )

    give = re.search(r"\bgive \S+ [\w:]+(?=\[)", line)
    if give:
        parser = Parser(line, give.end())
        components = modern_components(parser.pairs("[", "=", "]"))
        body = ",".join(f"{key}={snbt(value)}" for key, value in components.items())
        return line[: give.end()] + f"[{body}]" + line[parser.pos :]

    summon = re.search(r"\bsummon [\w:]+ \S+ \S+ \S+ (?=\{)", line)
    if summon:
        parser = Parser(line, summon.end())
        return (
            line[: summon.end()]
            + snbt(modern_entity(parser.value()))
            + line[parser.pos :]
        )

    message = re.search(
        r"\b(?:tellraw \S+|title \S+ (?:title|subtitle|actionbar)) (?=[\[{])", line
    )
    if message and ("clickEvent" in line or "hoverEvent" in line):
        parser = Parser(line, message.end())
        return (
            line[: message.end()]
            + snbt(modern_text(parser.value()))
            + line[parser.pos :]
        )

    if "clickEvent" in line or "hoverEvent" in line:
        raise ValueError(f"unported text event: {line[:160]}")
    return line


def push_without_teleport(text, axis, sign):
    """Replace the ten teleports of a Bullet Cart direction with one call of PUSH."""
    teleport = re.compile(
        r"execute as @s\[tag=ftbc_speed_bit_\d\] at @s run teleport .*"
    )
    lines = text.splitlines()
    found = [i for i, line in enumerate(lines) if teleport.fullmatch(line)]
    if len(found) != 10 or found[-1] - found[0] != 9:
        raise ValueError(f"expected ten teleports in a row, found {len(found)}")
    call = f'function ftmc:bcartv2/engine/push {{axis:{axis},sign:"{sign}"}}'
    lines[found[0] : found[-1] + 1] = [
        f"execute if entity @s[scores={{ftbcspeed=1..}}] run {call}"
    ]
    return "\n".join(lines)


def write_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in sorted(files.items()):
            # A fixed timestamp keeps the output identical between runs.
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(info, data)


def pack_meta(description):
    meta = {
        "pack": {
            "description": description,
            "min_format": PACK_FORMAT,
            "max_format": PACK_FORMAT,
        }
    }
    return json.dumps(meta, ensure_ascii=False, indent=2).encode()


def port_ftmc(source, target):
    files, changed = {}, 0
    with zipfile.ZipFile(source) as pack:
        for name in pack.namelist():
            if name.endswith("/"):
                continue
            data = pack.read(name)
            if name == "pack.mcmeta":
                data = pack_meta(
                    json.loads(data)["pack"]["description"] + " (ported to 26.4)"
                )
            elif name.endswith(".mcfunction"):
                before = data.decode("utf-8")
                after = "\n".join(port_line(line) for line in before.splitlines())
                direction = re.fullmatch(r".*/bcartv2/engine/(\w+)\.mcfunction", name)
                if direction and direction[1] in PUSH_DIRECTIONS:
                    after = push_without_teleport(after, *PUSH_DIRECTIONS[direction[1]])
                    files[PUSH_PATH] = PUSH.encode()
                changed += after != "\n".join(before.splitlines())
                data = after.encode("utf-8")
            files[name] = data
    write_zip(target, files)
    print(f"{target}: {len(files)} files, {changed} functions changed")


def upscale(node):
    """26.4 replaced interpolated{cell_size_xz,cell_size_y} with upscale{x,y,z}."""
    if isinstance(node, list):
        return [upscale(item) for item in node]
    if not isinstance(node, dict):
        return node
    node = {key: upscale(item) for key, item in node.items()}
    if str(node.get("type", "")).removeprefix("minecraft:") == "interpolated":

        def axis(size):
            return {"cell_size": size, "mode": "interpolate_linear"}

        width, height = node.pop("cell_size_xz"), node.pop("cell_size_y")
        node.update(
            type="minecraft:upscale", x=axis(width), y=axis(height), z=axis(width)
        )
    return node


def port_mod_fixes(source, target):
    files = {
        "pack.mcmeta": pack_meta(
            "Fixes for Incendium 5.5.4 and Vanilla Refresh 1.4.33 on 26.4"
        ),
        "data/vanilla_refresh/tags/block/path/speed_x1.15.json": b'{"values": []}',
    }
    for plant, feature in REMOVED_INCENDIUM_PLANTS.items():
        name = f"data/incendium/worldgen/placed_feature/feature_pool/{plant}.json"
        files[name] = json.dumps({"feature": feature, "placement": []}).encode()
    with zipfile.ZipFile(source) as jar:
        for name in jar.namelist():
            if (
                name.startswith("data/")
                and name.endswith(".json")
                and b"interpolated" in jar.read(name)
            ):
                files[name] = json.dumps(
                    upscale(json.loads(jar.read(name))), indent=2
                ).encode()
    write_zip(target, files)
    print(
        f"{target}: {len(files) - 1} overrides: "
        + ", ".join(n for n in files if n != "pack.mcmeta")
    )


if __name__ == "__main__":
    commands = {"ftmc": port_ftmc, "mod-fixes": port_mod_fixes}
    if len(sys.argv) != 4 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    commands[sys.argv[1]](sys.argv[2], sys.argv[3])
