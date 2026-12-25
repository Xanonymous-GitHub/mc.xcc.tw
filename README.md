# XCCTW minecraft server Configuration

## Introduction

This is the configuration for XCCTW minecraft server, which has hosted on `minecraft://mc.xcc.tw` now.

If you want to play, please open your minecraft client and connect to `mc.xcc.tw`.

In this configuration, we use `docker-compose` to manage the server, and use `docker-compose-volume-check.yml` to check the volume.

## How to use

`docker-compose.yml` holds the whole server setup. Create the password that the backup
container uses to talk to the server, then start everything:

```bash
cp .env.example .env # then set RCON_PASSWORD in it, for example to the output of: openssl rand -hex 24
docker compose up -d
```

Most settings come from the `itzg/minecraft-server` image, see
[its documentation](https://docker-minecraft-server.readthedocs.io/).

## Mods and datapacks

| What | Where |
|---|---|
| Mods with a download link | `mods.txt` |
| Mods that we had to patch | `local-mods/` |
| Datapacks | `datapacks/`, with their sources in `datapacks/url.txt` |
| Resource pack | A GitHub release of this repository, named after the Minecraft version |

We use official releases wherever possible. [patches/README.md](patches/README.md) lists every
exception, and the steps for the next Minecraft upgrade.

To remove a mod or datapack, delete it here and run `docker compose up -d --force-recreate mc`.
The image then removes it from the server too.

## Tools

| Tool | Purpose |
|---|---|
| `tools/check-mod-links.py` | Find mods that call Minecraft methods the new version no longer has |
| `tools/world-snapshot.py` | Check that an upgrade did not lose players, items or chunks |
| `tools/check-plain-client.py` | Check that a Minecraft client without any mods can join |
| `tools/remove-game-rules.py` | Clean a mod's game rules out of the world before you remove the mod |
| `tools/benchmark.py` | Measure chunk loading for several fast players |
| `tools/port-datapacks.py` | Rebuild the datapacks that have no official version |

## Backups

Although we have already added `itzg/mc-backup` to backup the server, but we still need to backup the server manually.

You can use `copy-backup-example.sh` to copy the latest backup to your local computer.

```bash
./copy-backup.sh # alter the example script to your own.
```

### Back up the server immediately from the volume

The backup container makes a backup every 48 hours, but if you want to backup the server immediately, you can use the following command to do it.

```bash
rm -rf ~/volume-tmp-transfer
docker run --rm -v mcxcctw_mc:/data -v ~/volume-tmp-transfer:/backup alpine ash -c "cd /data ; cp -av . /backup/"
```

Then, restore the backup by the following command.

```bash
docker run --rm -v mcxcctw_mc:/data -v ~/volume-tmp-transfer:/backup alpine ash -c "cd /backup ; cp -av . /data/"
rm -rf ~/volume-tmp-transfer
```

### Set up git-lfs for backups

![](https://miro.medium.com/v2/resize:fit:4800/format:webp/1*wWLUp_ZrxBppQ-fPmrwyLQ.jpeg)

Instead of GitHub, GitLab provides unlimited bandwidth for git-lfs, and a 10GB free storage for each repository. So we can use GitLab to backup the server, if the world size is less than 10GB.

We may consider using git-lfs to backup the server, but we need to setup the git-lfs first.

Assume we have a `minecraft-backup-pool` lfs repository, and we want to backup the server to it.

First, init the repository.

```bash
cd ~/minecraft-backup-pool
git init
```

Then, go to GitLab and create a new repository.
And create a new access token in `Settings > Access Tokens`.
The token should have at least two permissions:

- `read_repository`
- `write_repository`
  And choose the `Developer` role for the token.

After token created, go to your Minecraft's machine and add the remote repository.
(In the `minecraft-backup-pool`)

```bash
git remote add origin https://{USERNAME}:{TOKEN}@gitlab.com/{USERNAME}/{REPONAME}.git
```

Then, setup the git-lfs.

```bash
git lfs install
```

done.

After these steps, you can use git lfs to track the backup files.

But if you want to directly track all files in the pool folder, you can use the following command.

```bash
# assume you are in the pool folder.
git lfs track "*.tgz"
```

And please note that before you start to push lfs files to a remote repository, you have to enable the `Include Git LFS objects in archives` option in the repository's settings.

### Automation

You can check the `post-backup.sh`, `docker-compose.yml` to see how I use `git-lfs` to backup the server, which runs all steps I described above automatically.

Things you may need to care about:

- Put your token-url in a secret place. In my case, I put it in the docker secret.
- Consider rewrite all git history to ensure the previous LFS files won't existed in the `.git` folder. (I use `git filter-repo` to do this). This will help us to reduce the repository's size, and also help us to avoid the LFS files to stay on the remote repository. Using `git filter-repo` will remove the git remote configuration, so we need to add it again.

## Editing files on the server

Some settings live in the world itself, for example `world/carpet.conf`. To edit such files, stop the
server and open a shell in a container that has the volume mounted:

```bash
docker compose stop mc
docker compose -f docker-compose-volume-check.yml up -d
docker compose -f docker-compose-volume-check.yml exec mc bash
```

This container takes the place of the server container. Start the server again with:

```bash
docker compose up -d
```
