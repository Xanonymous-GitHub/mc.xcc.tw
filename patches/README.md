# Unofficial changes

We use official releases wherever one works. This file lists every exception, why it
exists, how to rebuild it and when to drop it. Written for the upgrade from Minecraft
26.2 to 26.4.1 in December 2026.

| Change | Files | Drop it when |
|---|---|---|
| ShareEnderChest 2.0.5, patched | `local-mods/shareenderchest-*.jar`, `patches/shareenderchest/` | An official build for 26.4 or later exists. Read [Before you drop the patch](#before-you-drop-the-patch) first. |
| Fixes for data inside official mods | `datapacks/mod-fixes_mc-26-4.zip` | See [mod-fixes](#mod-fixes). Each fix has its own condition. |
| Three FTMC datapacks, ported from 1.21 | `datapacks/FTMC * for 26.4.zip` | The author releases a version for 26.4 or later. For Bullet Cart, read [Trains that slow down](#trains-that-slow-down) first. |
| Mods without a declared 26.4.1 build | `# pinned:` lines in `mods.txt` | The mod updater reports an official build. |

To look for official builds:

```bash
bun .opencode/skills/minecraft-mod-updater/scripts/update-mods.mjs --check 26.4.1
```

`PINNED <mod>: official ... build available` means that a patch can probably go.

## ShareEnderChest

The official 2.0.5 is made for 26.3. On 26.4 it crashes the server right after start with
`NoSuchMethodError: TagValueInput.create`, because Minecraft changed a parameter type. A
recompile fixes that. The patch also changes three things that protect the items:

- **Items get upgraded.** The official mod saves no data version, so Minecraft cannot
  convert old items. The patch saves the version and runs Minecraft's converters.
- **A failed load does not destroy the file.** The official mod starts with an empty chest
  after any load error, and the next autosave overwrites the real file. The patch first
  moves the file to `shareenderchest.sav.unreadable-<time>`. It does the same when only
  some of the stacks load.
- **A failed save does not destroy the file.** The official mod empties the file before it
  writes, so a full disk loses all items. The patch writes a temporary file and then
  replaces the old one. This could explain why the chest was found empty in October 2026,
  but that is not proven.

Rebuild it with `patches/shareenderchest/build.sh`. The script downloads the pinned
upstream commit, applies `minecraft-26.4.patch` and writes the jar to `local-mods/`. The
result is identical every time. For a new Minecraft version, change the versions in the
patch (`gradle.properties`, `fabric.mod.json`).

Two upstream design choices are unchanged: the shared chest opens without a check that
the player holds an ender chest, and every player shares one inventory.

### Before you drop the patch

Compare the official source with the three points above. If an official build still lacks
them, consider a pull request upstream. The patch keeps the official file format and only
adds a `DataVersion` field.

## mod-fixes

A datapack in the world loads after the data inside mods, so it can replace single files
while the official jar stays untouched. Build it from the official Incendium jar:

```bash
tools/port-datapacks.py mod-fixes Incendium_26.3_v5.5.4+26.3.jar datapacks/mod-fixes_mc-26-4.zip
```

| Fix | Without it | Drop it when |
|---|---|---|
| 5 Incendium density functions, `interpolated` changed to `upscale` | The server does not start | Incendium has a build for 26.4 |
| 3 Incendium plants (`feature_pool/crimson_vegetation`, `twisting_vines`, `warped_vegetation`) | Castles from before the upgrade lose saved pieces, with `Exception loading structure piece` in the log. Incendium 5.5.4 removed the plants, our world still refers to them | Never, as long as we keep this world |
| Empty block tag `vanilla_refresh:path/speed_x1.15` | One error at each start. Only an unused function refers to the tag | Vanilla Refresh ships the tag or removes the function |

## FTMC datapacks

Bullet Cart, Railway Builder and Speedometer have no release after 1.21. On 26.2 two of
their load functions were broken, and one broken function disables **all** load functions
of all datapacks. The port changes the format: game rule names, block entity ids, block
states and text components. Bullet Cart also gets one fix, described below.

```bash
tools/port-datapacks.py ftmc "<original for 1.21>.zip" "datapacks/<name> for 26.4.zip"
```

The originals are in the git history of `datapacks/`.

### Trains that slow down

The original Bullet Cart moves a cart with up to ten teleports per tick, and Minecraft
teleports the rider along. The server ignores the rider's movement until the client confirms
the newest teleport. On a moving train the next one usually comes first. The active area
around the rider then falls behind, the cart leaves it, and the train slows down or stops
until the rider joins again. Minecraft 26.2 has the same rule.

The port writes the position of the cart directly (`push.mcfunction`), which does not
teleport the rider. The speed stays the same. Measured on a copy of our world with a client
that answers after 60 ms, at 90 km/h for one minute:

| | Original | Fixed |
|---|---|---|
| Speed, compared with the target | 80 % | 100 % |
| Ticks in which the cart was active | 36 % | 100 % |
| Largest distance between cart and active area | 13 chunks | 1 chunk |

Before you use an official release, search its `engine` functions for `teleport @s`. If they
still run on every tick, the problem comes back.

## Mods that lock players out

Players must be able to join without any mod. While a player joins, Fabric API compares
some registries, such as blocks, items and, since 26.4, **game rules**. It refuses a player
whose client lacks an entry that a server mod added.

- **Axiom is removed for this reason.** It adds four game rules, so from 26.4 on only
  players with Axiom could join. On 26.2 Fabric API did not compare game rules yet. Axiom
  can come back when its rules are gone or optional, or when Fabric API stops comparing
  them. `tools/check-plain-client.py` tells. It does not read the contents of the registries,
  so join once with a real client without mods too.
- **Clean the world before you remove such a mod.** Its rules stay in `game_rules.dat`.
  Minecraft then rejects the whole file and resets every rule, `keep_inventory` included.
  Stop the server and clean the world first:

  ```bash
  docker run --rm --network none -v mcxcctw_mc:/data -v ./tools:/tools:ro python:3-alpine \
    python3 /tools/remove-game-rules.py /data/world <namespace>
  ```

## Next upgrade, step by step

1. Update `mods.txt` with the mod updater, then `VERSION` in `docker-compose.yml`.
2. `tools/check-mod-links.py` lists Minecraft methods that a mod uses and the new version
   lacks. Java reports these only when the code runs, sometimes hours after the start.
3. Unpack a backup, copy it, and start the copy with the new version. Read the whole log.
4. Compare the copy before and after with `tools/world-snapshot.py`.
5. Let a plain client join the copy with `tools/check-plain-client.py`. It tests the mods in
   the copy, so do step 3 first.
6. Compare the speed with `tools/benchmark.py`.
7. Take a fresh backup, stop the server, then switch. A world never goes back to an older
   version, so the backup is the only way back.

### What 26.4 changes in an existing world

These are normal. Do not repair them.

- Old chunks get the status `noise_biomes` and a `retrogen` entry. Their real biomes sit
  in `noise_biomes`, and `biomes` shows `plains` until the chunk is loaded completely.
- Biome borders move by a few blocks. The game used to smooth them on the fly and now
  saves the result.
- `[Warning] Failed to decode value` appears once for each old item, mob or chest with a
  value that 26.4 no longer knows: the sound `intentionally_empty` on Mine Treasure items,
  the memory `is_tempted`, and negative `drop_chances`. The game drops that value and keeps
  the rest.
- `Missing data pack file/...` appears at the first start after a datapack was renamed.
