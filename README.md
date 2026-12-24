# origin-vm-mcp

**Let AI agents drive Origin (2021+/2026 tested) inside a Windows VM — from macOS or Linux — to produce publication-quality scientific figures, with editable `.opju` projects as deliverables.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Origin](https://img.shields.io/badge/Origin-2021%2B%20(2026%20tested)-blue)](https://www.originlab.com/)
![Python](https://img.shields.io/badge/Python-3.10%2B%20%7C%203.12%20guest-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/host-macOS%20%7C%20Linux-black?logo=apple&logoColor=white)
![Guest](https://img.shields.io/badge/guest-Windows%2011%20%2B%20Parallels-0078D4?logo=parallels&logoColor=white)
![Protocol](https://img.shields.io/badge/protocol-MCP-8A2BE2)
![Export](https://img.shields.io/badge/export-PNG%20600dpi%20%7C%20PDF%20%7C%20TIF-2EA043)
![Style](https://img.shields.io/badge/default%20style-NPG%20%2F%20Nature-E64B35)
![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)

**English** | [Chinese](README.zh-CN.md)

`origin-vm-mcp` is an [MCP](https://modelcontextprotocol.io) server that lets Claude Code, Codex, ZCode, OpenCode, DeepSeek Harness (or any MCP client) plot data with **OriginLab Origin** running in a Windows Parallels VM, while the agent works on macOS/Linux. Data goes in through shared folders, figures come back as **inline PNGs the agent can visually verify**, and every figure ships with an editable Origin project.

## Demo

![origin-vm-mcp demo GIF](docs/media/origin-vm-mcp-demo.gif)

*End-to-end run (GIF, autoplay, 1080p): one request in Claude Code drives Origin
inside the Parallels VM — data in, four E–V curves, 600 dpi export, editable
`.opju` saved back to the shared folder. Video:
[4K UHD](docs/media/origin-vm-mcp-demo-4k.mp4) ·*

---

Built for computational simulation peers of every flavor — not tied to one method or field: first-principles / MLIP workflows (parity, EOS, phonons, RDF/MSD, strain–stress, NEB, GCMC isotherms, PXRD, band/DOS), molecular dynamics and spectroscopy (waterfall-stacked spectra), chemical kinetics (error-bar curves, Arrhenius fits via `fit_linear`), statistical sampling (histogram/box), 2-D parameter scans (contour/heatmap via `heatmap`)… if the deliverable is a journal-grade figure, the tools are general — see [examples/](examples/) for a complete worked example.

---

## Why

Origin produces the kind of journal-grade, fully editable figures reviewers and collaborators expect — something matplotlib cannot replace when the deliverable is an `.opju` project. But Origin only runs on Windows, and the COM automation surface is notoriously fragile (session-bound, dialog-happy, async imports). This project packages all of that hard-won knowledge into:

- a **zero-dependency guest bridge** (stdlib HTTP + pywin32) that tames Origin inside the VM,
- a **host-side MCP server** (single Python file) that any MCP client can launch,
- and an **opinionated default style** (NPG / Nature palette, journal conventions) that the user can always override.

## Architecture

```
macOS / Linux host                              Windows VM / guest (10.211.55.x)
┌────────────────────────────┐   HTTP (token)  ┌────────────────────────────────┐
│ MCP client (Claude Code,   │ ───────────────▶│ guest/origin_api.py            │
│ Codex, ZCode, OpenCode…)   │                 │  · stdlib http.server, :8765   │
│        │ stdio             │ ◀───────────────│  · PID-scoped dialog watchdog  │
│ host/origin_mcp_server.py  │   JSON + PNG    │  · async import polling        │
│  (mcp SDK, any Python≥3.10)│                 │  ── COM ──▶ Origin 2021+/2026  │
└────────────────────────────┘                 └────────────────────────────────┘
        data & exports flow through the Parallels shared folder (\\Mac\Home ↔ /Users/…)
```

Design decisions and the Origin COM pathologies that forced them are captured inline in the Troubleshooting table and the **Validated LabTalk idioms** section below (rot-based COM, dialog watchdog, async `impasc`, dataset-name coloring, …).

## Requirements

| Component | Host (macOS/Linux) | Guest (Windows) |
|---|---|---|
| Origin | — | **2021 or newer** (tested on 2026 b10.3) |
| Python | ≥ 3.10 with `mcp>=1.2,<2`, `pillow`, `numpy`, `pymupdf` (figure QA, `requirements-figure-qa.txt`); Poppler (`pdftoppm`) for true-600-dpi PNG | 3.9–3.12 (ARM64 native works great on Windows-on-ARM) with `pywin32` |
| Virtualization | Parallels Desktop (any edition) | Parallels Tools installed, user logged into the desktop session |
| Network | guest reachable (default `http://10.211.55.3:8765`) | TCP port 8765 open from the host subnet |

> **Why a VM?** Origin's COM server only runs inside an interactive Windows desktop session and cannot be reached across OSes. A VM + in-guest HTTP bridge is the only robust way to drive it from macOS/Linux. The same bridge also works **without a VM** on a plain Windows machine (point the host at `http://localhost:8765`).

## Install with your AI agent (recommended)

The whole setup is scripted, so the fastest path is to **let your coding agent do it**.
Prerequisites (the "unorthodox but honest" checklist):

1. your MacBook is online,
2. [Parallels Desktop](https://www.parallels.com/) installed with a Windows 11 VM,
   Parallels Tools installed and a user logged into the desktop session,
3. **Origin 2021 or newer installed and licensed inside that VM**,
4. VM and host can reach the internet.

Install any of these coding agents first (all drive the flow below):

| Agent | GitHub |
|---|---|
| Claude Code | https://github.com/anthropics/claude-code |
| OpenAI Codex CLI | https://github.com/openai/codex |
| OpenCode | https://github.com/sst/opencode |
| Gemini CLI | https://github.com/google-gemini/gemini-cli |
| ZCode / DeepSeek Harness | CN-distributed MCP clients; any client that speaks stdio MCP works |

Then paste this prompt (fill in your VM name):

```text
Install origin-vm-mcp from https://github.com/agrh/origin-vm-mcp following its README:

1. Host side: clone the repo to ~/Codes/origin-vm-mcp, unzip
   origin-vm-mcp-src.zip (same folder) so guest/ and host/ are present, create a
   Python 3.10+ venv, pip install "mcp>=1.2,<2" pillow numpy -r requirements-figure-qa.txt,
   and generate a token at .api_token.
2. Guest side: my Parallels VM is named "<VM NAME>" (find it with prlctl list --all).
   Using `prlctl exec "<VM NAME>" cmd /c ...`, copy guest/install.ps1 and
   guest/origin_api.py from the shared folder into the VM and run install.ps1 in an
   elevated PowerShell with ORIGIN_API_TOKEN set to my token. The script finds the
   newest Origin, installs Python + pywin32 if needed, opens TCP 8765 for the
   Parallels subnet and registers the OriginAPI logon task.
3. Read back the guest IP and the token, then configure THIS client to launch
   host/origin_mcp_server.py via stdio with ORIGIN_VM_URL set to my guest IP.
4. Verify end to end with host/origin_vm.py doctor and a small test plot, and
   report any failure honestly.
```

A fully manual walkthrough follows, if you prefer to drive every step yourself.

## Quick start

### 1. Guest side (Windows VM) — one command

Clone the repo and unzip `origin-vm-mcp-src.zip` (contains `guest/`, `host/`,
`examples/`, …) into a folder that the VM can see, e.g. the Parallels shared
folder. Then in an **elevated PowerShell** inside that folder:

```powershell
Expand-Archive .\origin-vm-mcp-src.zip -DestinationPath .\src
cd .\src\guest
powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
```

The installer:
1. finds the newest installed Origin (2021+ required),
2. installs Python 3.12 if needed (native ARM64 on Windows-on-ARM, no emulation),
3. pip-installs `pywin32` + `pillow`,
4. generates and stores an API token (or accepts `ORIGIN_API_TOKEN` from the host),
5. opens TCP 8765 in Windows Firewall restricted to the Parallels subnet,
6. registers a **logon scheduled task** `OriginAPI` that runs the bridge headless (`pythonw`) inside the interactive session — required because Origin's COM server cannot cross session boundaries.

It prints the guest IP, port and token at the end. Re-running is safe (idempotent).

### 2. Host side (macOS/Linux)

```bash
git clone https://github.com/agrh/origin-vm-mcp.git
cd origin-vm-mcp
python3 -m venv .venv
.venv/bin/pip install "mcp>=1.2,<2" pillow numpy -r requirements-figure-qa.txt
brew install poppler    # pdftoppm: rasterises the vector PDF into true-600-dpi PNG
python3 -c 'import secrets;print(secrets.token_hex(16))' > .api_token
# put the SAME token into the guest (guest\install.ps1 or C:\OriginProbe\api_token)
```

Sanity check:

```bash
curl -s -H "Authorization: Bearer $(cat .api_token)" http://10.211.55.3:8765/health
# {"status": "ok", "origin_running": true, ...}
```

### 3. Connect your MCP client

**Claude Code**

```bash
claude mcp add origin-plot -s user -- \
  /path/to/origin-vm-mcp/.venv/bin/python \
  /path/to/origin-vm-mcp/host/origin_mcp_server.py
```

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.origin-plot]
command = "/path/to/origin-vm-mcp/.venv/bin/python"
args = ["/path/to/origin-vm-mcp/host/origin_mcp_server.py"]
startup_timeout_sec = 60
```

**ZCode** (`~/.zcode/cli/config.json`)

```json
{
  "mcp": {
    "servers": {
      "origin-plot": {
        "type": "stdio",
        "command": "/path/to/origin-vm-mcp/.venv/bin/python",
        "args": ["/path/to/origin-vm-mcp/host/origin_mcp_server.py"],
        "env": { "ORIGIN_VM_URL": "http://10.211.55.3:8765" },
        "timeoutMs": 60000
      }
    }
  }
}
```

**OpenCode** (`opencode.jsonc`)

```jsonc
{ "mcp": { "origin-plot": {
    "type": "local",
    "command": ["/path/to/origin-vm-mcp/.venv/bin/python",
                "/path/to/origin-vm-mcp/host/origin_mcp_server.py"] } } }
```

**DeepSeek Harness** — register the same stdio command in `cordis.patch.yml` with `failOnStartupError: false`, `toolCallTimeoutMs: 300000`.

The host server reads `ORIGIN_VM_URL` (default `http://10.211.55.3:8765`) and `ORIGIN_API_TOKEN` (or the `.api_token` file next to the repo).

## Tools exposed to the agent

| Tool | Purpose |
|---|---|
| `origin_status` | Origin version/build, active window, installed builds, recent dialogs |
| `project_new` / `project_open` / `project_save` | project lifecycle (`.opju`); `project_open` uses the native arg-launch pathway, **verifies the requested file actually opened** (session-restore races are retried), and returns `{"status": "opening"}` if still in progress — poll by calling again (macOS paths are mapped to the VM automatically) |
| `project_inventory` | list worksheet books + graph pages |
| `data_load` | create a worksheet from a 2-D array (PutWorksheet path) |
| `data_from_file` | import CSV/TXT (whitespace-delimited `.dat` works too) with row-complete polling; **rejects ragged CSVs** (misaligned columns silently render blank plots); warns on mixed text/numeric columns and on quoted embedded newlines (impasc truncates them) |
| `worksheet_read` | read data back for verification |
| `worksheet_stats` | per-column n/numeric/text/min/max/mean via COM (safe on damaged projects; LabTalk `stat` can crash Origin) |
| `graph_create` | plot columns; `plot_type` line/scatter/linesym/column/area/histogram/box/waterfall/bar/stackarea/stackbar; `errcol` adds Y error bars; `colors` NPG palette; `width` in pt; `symbol_shape` (name / code 0-7 / `"auto"` = distinct shape per curve) + `symbol_size` (pt) — requesting colors or symbols switches multi-curve plots to the sequential per-curve path |
| `graph_add_plot` | append a curve to an existing page (`errcol`, `symbol_shape`, `symbol_size` supported) |
| `heatmap` | 2-D field plot: contour/heatmap — from a 2-D grid array directly, or from scan_x/scan_y/value triad columns of a worksheet (the common 2-D parameter-scan output). Text X/Y columns become categorical axes (exact cells). `label` sets the data identifier drawn on the plot (e.g. `"Z"`), `template` selects an Origin graph template (e.g. `Heat_Map_With_Labels` for an annotated heatmap) |
| `heatmap_style` | style a heatmap/contour: `palette` (.pal file), `zmin`/`zmax`, explicit colour-band `levels` (non-linear colormaps, e.g. matplotlib TwoSlopeNorm), per-cell `label_form`/`label_size`, and Origin `Spectrum1` colour-bar controls (title, label size/decimals, custom tick from/to/inc/first, barthick, lgap, geometry); every value read back |
| `fit_linear` | closed-form linear regression (returns slope/intercept/r²/n; `x_from`/`x_to` restrict the range, e.g. Arrhenius branch); `draw_to` appends the fit line to an existing graph (>=5-row padded book — 2-row books never render after save/reopen) |
| `fit_curve` | nonlinear least squares via Origin's NLF engine: gauss/lorentz/voigt/lognormal/sine, expdec1/expdec2/expgrow1, boltzmann/logistic/hill, allometric1 (Freundlich). Returns parameter values + standard errors + r²/adj_r²/ssr/dof/rmse and `converged` (never report non-converged params); `p0` initial guesses by canonical param name, `errcol` instrumental weighting, `x_from`/`x_to` fit window, `draw_to` draws the fitted curve (crimson line) |
| `graph_style` | four-sided frame (`frame="box"`, default), axis titles, ranges, legend — every setting is **verified by LabTalk readback** |
| `publication_style` | one-call journal look: axis-title / tick / legend font sizes, major & minor tick steps, per-plot line width in **points** (converted to Origin's internal `set -w` units), four-sided frame (`box=0` removes it), `tick_dir` (in/out/both), `font` (family — numeric font IDs; `font$` strings are write-only on 2026), optional `page_width_cm`/`page_height_cm` (unlocks `page.kar` and sets `page.width/height` in printer dots); every value read back |
| `graph_export` | PNG inline + pdf/tif; **true 600 dpi** (vector PDF exported from Origin, rasterised with `pdftoppm` on the host); `out_dir` must live under `/Users/<user>`; `blank_check` plus a **final PDF collision audit** (text/text, text/curve, text/frame, clipping). Failed audits block delivery and write an overlay PDF; `allow_failed_audit=True` is debugging-only |
| `figure_audit` | audit any final PDF with the vendored Apache-2.0 collision checker; optional overlay PDF; strict mode blocks WARN |
| `graph_export_all` | bulk preview: export every graph page of the current project into `out_dir` (JSON per graph: ok/size/`blank_check`, no inline images); deliverables still go through `graph_export` for the audit gate |
| `graph_plots` | list a graph's dataplots (index + dataset name) — verify plots exist after create/append/save+reopen |
| `legend_set` | rebuild a legend via the regeneration channel (full swatches): column labels, 1/2-column pairing (`\\l(n) %(n)` auto-labels), extra text rows (style keys), position in axis data units |
| `graph_inspect` | deterministic readback of axes/titles/legend, four-sided frame state and layer geometry |
| `graph_merge`, `placeholder_panel`, `page_delete` | composites and housekeeping; `graph_merge(rows, cols, gap_mm=4)` uses Origin's `row`/`col` + millimetre gap options and verifies layer separation |
| `labtalk` | escape hatch with `read` map for verified readbacks |

### User control & defaults

Colors follow the **NPG / Nature palette** by default (`npg_red #E64B35, npg_cyan #4DBBD5, npg_teal #00A087, npg_navy #3C5488, …`) but the **user always has the final say**: pass `colors=["npg_navy","npg_orange"]`, a single palette name, an index, or raw `[r,g,b]` to any plotting tool. Style (fonts, sizes, line widths) inherits the Origin template — apply your journal theme afterwards in Origin if needed.

Exports default to **600 dpi PNG**: Origin renders vector PDF and the host rasterises it with `pdftoppm`, so the bitmap carries real 600-dpi resolution (no LANCZOS up-scaling). Pass `dpi=0` for the native raster or choose `pdf`/`tif`.

Line widths are given in **points** (`width=` / `line_width_pt=`); internally they are converted to Origin's `set -w` units as `500 × pt` (re-calibrated on Origin 2026 against `layer.plotN.line.width` readback and measured PDF stroke widths: `w=700 → 1.4 pt → 1.44 pt stroke`).

## Worked example

`examples/` is a self-contained demo over **synthetic** datasets covering the
main simulation figure families (parity, EOS, phonons, RDF, MSD, NEB,
isotherms, PXRD, training loss, selectivity, kinetics/Arrhenius fits,
waterfall spectra, histogram/box sampling, 2-D scans):

```bash
python examples/make_demo_data.py                # generate the synthetic CSVs (numpy)
python examples/plot_demo.py                     # drive Origin for every dataset
python examples/plot_demo.py --only eos,kinetics # or just a subset
```

Each recipe is a short function built on the public tools
(`data_from_file` -> `graph_create`/`heatmap`/`fit_linear` -> `graph_style`
-> `graph_export` -> `project_save`) — copy one and adapt it to your own
data. Figures land in `examples/figures/<name>/`, the project in
`examples/figures/demo.opju`.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `VM (…8765) unreachable` | VM paused / net adapter down / bridge not started | `prlctl resume "Windows 11"`; `prlctl set "Windows 11" --device-connect net0`; `schtasks /run /tn OriginAPI` |
| COM call times out, `worker_busy_s` grows | modal dialog blocking Origin | watchdog auto-dismisses; check `dialogs_recent` in `/health`; rerun `host/origin_vm.py deploy` to restart the bridge |
| Curves black / color wrong | pre-2026-11-29 build | update to ≥ `e733ebe` (explicit dataset-name coloring) |
| Curves flat/truncated after CSV import | import polled incomplete | update to ≥ `e733ebe` (row-count polling) |
| Export succeeds but 0 bytes / "File Exists!" in `dialogs_recent` | page has a Long Name: `expGraph` names the file after it and the bridge's pre-delete misses | export before setting `page.longname$`, or delete the `<longname>.png` target first |
| Appended curve missing after save/reopen | page created via `plotxy ogl:=` onto a nonexistent page name (transient, not persisted) | create the page with a plain `plotxy` first; append with `ogl:=` afterwards |
| Styles (colors/symbols/dashes) gone after save/reopen | styled via `layer.plotN.*` (live-only) | style via `set <sheet>_<colLetter>` (persists) |
| Bridge returns an empty HTTP body occasionally | rapid back-to-back requests race the worker | retry the call (the op may or may not have run — verify by readback) |

## Validated LabTalk idioms (save → reopen round trips, Origin 2026)

These were established while scripting ~20 publication panels; violating
any of them silently produces empty or unstyled files:

- **Page creation**: the first curve must be a plain `plotxy iy:=…`
  (it creates the page). `ogl:=[Name]1!` onto a nonexistent page name
  builds a transient page whose plots do not survive `Save()`.
- **Heatmap colour maps**: appending any dataplot to a heatmap graph (`graph_add_plot` / `plotxy ogl:=`) resets its colour-map levels to the data min/max; append overlays first and apply `heatmap_style` (palette, z range, `levels`, labels, colour bar) LAST. A fresh template heatmap also needs the palette re-loaded after the band levels are rebuilt (`heatmap_style` does this).
- **Appends**: `plotxy … ogl:=[Graph1]1!` onto an existing page is safe
  and persists, but can fail silently under rapid bridge calls — verify
  each append landed (e.g. count `\l(n)` entries in the default
  `legend.text$` via `graph_inspect`) and retry.
- **Error bars**: `plotxy iy:=(x,y,err)` with the err column designated
  type 5.
- **Per-series styling**: `set <sheet>_<colLetter> -c/-cf/-k/-d/-w`
  (color / fill / symbol / dash / width) persists with the project.
  `layer.plotN.*` applies live but is lost on save. `set -k` codes:
  0 square, 1 circle, 2 triangle-up, 3 triangle-down, 4 diamond,
  5 plus, 6 cross.
- **Legend**: `legend.text$` with REAL CR/LF characters between entries
  persists; the two-character `\r\n` sequence is stored literally.
  `%H` readback is unreliable (has returned `""`); page names after a
  fresh project are deterministic — don't read back what you can
  predict.
- **Text X columns** plot as categorical axes; text Y columns are
  refused by `plotxy`. For several series over the same categories,
  share ONE text-X column (per-book text X assigns category indices
  independently and misaligns series).

## Known limitations

- Origin COM is session-bound: the bridge must run inside the logged-in desktop session (the scheduled task handles this). RDP/logout breaks it.
- Per-curve coloring of **appended** plots is unreliable on some builds (first plot always colors correctly); the full-numeric `data_load` pathway colors correctly.
- Pages living inside sub-folders may not be addressable by short name (`Graph7` under `/Folder1/`) — keep plots at project root.
- LabTalk dialogs hang COM forever; the watchdog closes them but avoid dialog-producing commands (`type -n`, interactive X-Functions).
- `data_from_file` imports ASCII only (`impasc`): CSV/TXT/whitespace-delimited `.dat`. XLSX and other binary formats need a pre-conversion step.
- `merge_graph` is unreliable for >4 pages and cannot be activated
  against a chosen page from here; prefer exporting single panels and
  assembling composites in Origin interactively.

## Repository layout

```
guest/    VM-side bridge: origin_api.py (stdlib HTTP + pywin32), install.ps1
host/     MCP server (origin_mcp_server.py) + origin_vm.py helper (doctor/up/deploy)
examples/ synthetic demo data + demo driver for every figure family
          (make_demo_data.py, plot_demo.py)
skill/    origin-plot agent skill (usage workflow + MLIP figure recipes)
tests/    MCP stdio end-to-end test, offline unit tests (incl. figure QA),
          18-case robustness suite
docs/     SETUP manual, per-client configs
```

## License

MIT — see [LICENSE](LICENSE). OriginLab Origin is commercial software and must be licensed separately; this project is not affiliated with OriginLab.
