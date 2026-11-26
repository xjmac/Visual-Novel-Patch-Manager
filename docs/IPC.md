# VNPM IPC contract

`vnpm --daemon` (also `--service`) serves JSON-RPC 2.0 on a UNIX socket for the
Quick Access plugin and other headless clients. The desktop window calls
`VNPMService` in-process and is not a socket client.

The Quick Access plugin lives in the standalone local project `decky-vnpm`. It
is not published as a GitHub repository. This document is the wire contract that
plugin speaks.

## Socket

- Path: `~/.cache/vnpatchmanager/vnpm.sock`
- On Steam Deck, when Decky sets `DECKY_USER_HOME`, the plugin uses
  `$DECKY_USER_HOME/.cache/vnpatchmanager/vnpm.sock`
- Directory mode `0700`
- Socket mode `0600`. If chmod fails, the server logs the failure and keeps
  listening.

## Framing

One JSON-RPC 2.0 request line, one response line. `VNPMClient.call` uses a 30
second socket timeout. Long work returns a job ticket immediately; clients poll
`get_job` and do not call `wait_job`.

## Immediate methods

### `get_status`

No params. Result:

```json
{
  "status": "running",
  "app_name": "VN Patch Manager",
  "version": "0.2.0",
  "mode": "local",
  "local_path": "/home/deck/patches",
  "steam_root": "/home/deck/.local/share/Steam"
}
```

`status` is `"running"` for a live daemon. `mode` and `local_path` come from
`~/.config/vnpatchmanager/config.json`.

### `get_job`

Params: `{ "job_id": "<id>" }`. Result:

```json
{
  "job_id": "<id>",
  "method": "apply_patch",
  "status": "queued",
  "result": null,
  "error": null,
  "logs": []
}
```

`status` is one of `queued`, `running`, `succeeded`, `failed`, or `missing`.
Unknown or empty ids return `{ "job_id": ..., "status": "missing" }`.

A service dict with `success: false` is still job status `succeeded`. Only an
escaped exception is `failed`.

### `list_jobs`

No params. Returns the public job records, newest first.

### `stop`

No params. Shuts the server down. Queued work is left behind. The job already
inside the engine is not cancelled. Result: `{ "status": "stopping" }`.

## Job methods

These enqueue work and return `{ "job_id", "method", "status": "queued" }`
without waiting:

| Method | Params |
|---|---|
| `scan_games` | none |
| `apply_patch` | `{ "app_id": "<steam app id>" }` |
| `restore_backup` | `{ "app_id": "<steam app id>" }` |
| `restore_via_steam` | `{ "app_id": "<steam app id>" }` |
| `fix_codecs` | `{ "app_id": "<steam app id>" }` |

IPC callers pass only `app_id` as a string. The desktop window may pass a
resolved game or patch record in-process; that is not on the wire.

Waiting jobs are capped at 64. A running job does not take a slot. The next
long call raises `job queue is full` and stores nothing. That message does not
contain `socket` or `connection`. Finished jobs are capped at 64.

## Start

```bash
vnpm --daemon
```

`--service` is the same flag. The installed launcher is
`~/.local/share/vnpm/bin/vnpm`.
