# Notes for AI agents

This repository is the configuration of a Fabric Minecraft server that real people play
on. Docker Compose runs it with the `itzg/minecraft-server` image.

- **Unofficial changes:** read [patches/README.md](patches/README.md) before you change
  mods, datapacks or the Minecraft version. It lists every local patch, and the steps for
  the next upgrade.
- **Players need no mods:** a plain Minecraft client must be able to join. Run
  `tools/check-plain-client.py` after every change to mods, datapacks or the version. The
  server log does not show this problem.
- **Official first:** use official releases. Patch only what is broken, and write down
  when the patch can go.
- **World data comes first:** test on a copy of a backup, never on the live world. Before
  you stop the server, check that nobody is online. Stop it with
  `docker compose stop mc`, never with `docker kill`.
- **Diagnosing the live server:** use the skill in
  `.opencode/skills/minecraft-server-diagnostics/`. Never point `jcmd`, `jstack` or
  `jstat` at PID 1: it is not Java, and the server goes down.
- **Updating mods:** use the skill in `.opencode/skills/minecraft-mod-updater/`.
- **Performance settings:** change one setting at a time and measure it with
  `tools/benchmark.py`. The host has 3 CPU cores and 23.5 GB of memory. What we measured
  in December 2026:
  - CPU is the limit. Four players at 40 blocks/s always had terrain in time, six did not.
  - Long lists of JVM flags (the old one, Aikar's, MeowIce's) are no better than the
    defaults plus three flags. ZGC is worse with 3 cores.
  - Converting the world in advance with `--forceUpgrade` does not make flying smoother.
- **Formatting:** `uvx ruff format` and `uvx ruff check` for Python.
- **Past incidents:** `incident-reports/` on the maintainer's machine. This repository is
  public, so ask before you commit anything from there.
