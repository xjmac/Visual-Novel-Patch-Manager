# Changelog

## Unreleased

- Optional LunaTranslator support: Settings can download the official x64 GitHub release on request, verify size and sha256, and install it under `~/.local/share/vnpm/lunatranslator/`. A game-page button launches through `~/.local/share/vnpm/bin/luna-launch`, and a confirm-gated per-game toggle can write a Steam launch option (with a timestamped config backup). LunaTranslator is GPLv3, not bundled, and not a VNPM dependency. Update keeps `userconfig`. Tests mock the network.
- The Decky Loader plugin moved to the standalone local project `decky-vnpm`. This repository keeps `vnpm --daemon` and documents the socket contract in `docs/IPC.md`.
- pyright checks the window and the cards. mypy still checks `patch_execution`, `backup_manager`, `ipc_service`, and `patch_repository`.
- The daemon accepts at most 64 waiting jobs. A further long call fails with `job queue is full` and is not stored. The job already running does not take one of those slots.
- `~/.cache/vnpatchmanager` is mode `0700`. If the daemon cannot set the socket to mode `0600`, it logs the failure and keeps listening.
- `uv.lock` pins the runtime dependencies and the dev extra. `./start.sh` and `./install.sh` still install the runtime ranges without uv. CI rejects a stale lock and installs the locked dev set.
- mypy checks `patch_execution`, `backup_manager`, `ipc_service`, and `patch_repository`. A patch with no source directory fails before the game tree is cloned. A missing patch app id uses the game record's app id.
- `7z` listings stop after 5 minutes and extracts after 15. An archive or unpacked tree over 100,000 files or 32 GiB is refused. The next apply removes a leftover `.vnpm-stage-*` directory beside that install. Backup creation logs its progress and the final file count.
- `.patch_applied.json` records the patch source path, the action list, and a sha256 of each source file. An older tracking file still marks the install patched. A matching file size and `ReadMe-Install Instruction.txt` do not.
- `config.json` is replaced through a temporary file. A crash mid-save leaves the previous settings. The file stays mode `0600`.
- Proton patch actions refuse a missing or relative Steam library path before the installer starts. The prefix is `<library>/steamapps/compatdata/<app id>`. A successful apply records `proton_action_ran` in `.patch_applied.json`.
- Docs now cover the full `.backup` copy inside the install, content directories named `save` or `saves`, Proton writes outside the install, leftover `.vnpm-stage-*` directories, `vnpm.log`, `config.json` mode `0600`, and `~/.local/share/vnpm/bin`.
