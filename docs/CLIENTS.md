# Per-client configuration

All clients use the same host-side stdio server `host/origin_mcp_server.py`
(the API token is read automatically from `<repo>/.api_token`).

| Client | File / command | Status |
|---|---|---|
| ZCode | `~/.zcode/cli/config.json` → `mcp.servers["origin-plot"]` | configured |
| Claude Code | `claude mcp add origin-plot -s user -- <python> <server>` | configured |
| Codex | `~/.codex/config.toml` → `[mcp_servers.origin-plot]` | configured |
| OpenCode | `~/.config/opencode/opencode.jsonc` → `mcp.origin-plot` | configured |
| DeepSeek Harness | `cordis.patch.yml`, `failOnStartupError: false` | recipe in repo history |
| Any SKILL.md agent | install `skill/origin-plot` | ready |

Exact snippets: see the README "Connect your MCP client" section.

## Operations quick reference

```bash
./.venv/bin/python host/origin_vm.py doctor    # VM / NIC / port / token / Origin
prlctl set "Windows 11" --device-connect net0  # NIC re-attach after suspend
prlctl exec "<vm>" cmd /c "schtasks /run /tn OriginAPI"
./.venv/bin/python host/origin_vm.py deploy    # redeploy guest engine after edits
```
