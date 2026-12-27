# SETUP manual

See the main [README](../README.md) for architecture and quick start. This file
covers day-2 operations on the guest.

## Components

| Component | Location | Runtime |
|---|---|---|
| `guest/origin_api.py` | guest `C:\OriginProbe\` (override: `ORIGIN_WORK_DIR`) | interactive session, port 8765 |
| `host/origin_mcp_server.py` | host repo checkout (`host/`) | one stdio process per client |
| token | host `.api_token` ↔ guest `<work_dir>\api_token` | must match |

## Daily operation

```powershell
# guest: start/verify the bridge (logon task)
schtasks /run /tn OriginAPI

# host: health
curl -s -H "Authorization: Bearer $(cat .api_token)" http://10.211.55.3:8765/health

# host: full diagnostic
./.venv/bin/python host/origin_vm.py doctor
```

Bridge log is written next to the bootstrap folder when launched with a redirect;
`dialogs_recent` in `/health` shows what the watchdog dismissed.

## Updating the guest engine

```bash
./.venv/bin/python host/origin_vm.py deploy
```

## Configuration (env vars)

| Env | Side | Default | Meaning |
|---|---|---|---|
| `ORIGIN_VM_URL` | host | `http://10.211.55.3:8765` | bridge endpoint (DHCP may change the IP) |
| `ORIGIN_API_TOKEN` | both | `.api_token` / `<work_dir>\api_token` file | shared secret |
| `ORIGIN_EXE` | guest | newest detected build | pin a specific Origin |
| `ORIGIN_INSTALL_ROOT` | guest | `C:\Program Files\OriginLab` | where to scan for Origin |
| `ORIGIN_WORK_DIR` | guest | `C:\OriginProbe` | engine + token location |
| `ORIGIN_EXPORT_DIR` | guest | `C:\OriginExport` | default export dir |
| `ORIGIN_PROJECT_DIR` | guest | `C:\OriginProjects` | where opened projects are staged |
| `ORIGIN_HOST_USER` | guest | `dfan` | host user for path mapping (`/Users/<user>` ↔ `\\Mac\Home`) |
| `ORIGIN_VM_URL` / `ORIGIN_VM_NAME` | host helper | see `origin_vm.py` | VM helpers |

## Known operational notes

- The VM network adapter can disconnect after long suspends:
  `prlctl set "<vm>" --device-connect net0`.
- `project_open` restarts Origin with the file as argv (double-launch to defeat
  session restore); unsaved work in the running instance is lost.
- Idle auto-pause of the VM suspends the bridge: `prlctl set "<vm>" --pause-idle off`.
