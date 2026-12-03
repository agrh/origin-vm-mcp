---
name: origin-plot
description: Draw publication-quality scientific figures with Origin (2021+/2026 tested, inside the Parallels Windows VM) through the origin-plot MCP tools. Use when the user asks for Origin figures (.opju deliverables, Origin styling), MLIP/simulation result plots (parity, EOS, phonon, RDF, MSD, strain-stress, NEB, GCMC isotherm, PXRD, band/DOS), or re-exporting figures from existing Origin projects. Not for quick matplotlib sketches.
---

# origin-plot: journal figures with Origin

Drive Origin inside the Parallels VM via the `origin-plot` MCP tools. Host
paths are mapped to the VM automatically; exported PNGs are returned inline for
visual verification.

## When to pick Origin over matplotlib

- The user explicitly wants Origin figures / an `.opju` deliverable
- Journal typesetting (89 mm single-column / 183 mm double-column, >= 8 pt)
- Reusing existing Origin styles (the user's iCloud `Papers/origin_data`
  holds ~230 historical projects to mine)

## Standard workflow (verify at every step)

1. **Status**: `origin_status` — check build/running; if unreachable run
   `<repo>/.venv/bin/python <repo>/host/origin_vm.py doctor`
2. **Data**: in-memory arrays -> `data_load`; CSV/TXT/whitespace `.dat` ->
   `data_from_file` (ragged files are rejected; warnings need attention)
3. **Plot**: `graph_create(book, ycols, plot_type, colors, errcol)` — returns
   page name. `plot_type`: line/scatter/linesym/column/area/histogram/box/
   waterfall/bar/stackarea/stackbar; `errcol` adds Y error bars
4. **Special plots**: 2-D fields -> `heatmap` (2-D grid array, or x/y/z triad
   columns; style contour|heatmap); legends with swatches -> `legend_set`;
   verified linear regression -> `fit_linear` (optionally `draw_to` a graph)
5. **Style**: `graph_style(x_title, y_title, x_from, x_to, legend_text)` —
   every setting is verified by LabTalk readback; **readback mismatch = not
   applied, retry or change method**
6. **Export**: `graph_export(fmt=png|pdf|tif)` — PNG returns inline, **always
   look at it before delivering** (check the `blank_check` verdict)
7. **Recheck**: `graph_inspect` for deterministic axis/legend verification
8. **Deliver**: `project_save(<path>.opju)` + tell the user where the file is

## Colors: user has the final say

Default palette is NPG/Nature (`npg_red, npg_cyan, npg_teal, npg_navy,
npg_orange, npg_grayblue, npg_mint, npg_crimson, npg_brown, npg_sand`). If the
user names colors, pass them via `colors=`/`color=` (palette names, indices or
`[r,g,b]`); otherwise default to NPG. Exports default to 600 dpi PNG.

## Figure recipes (MLIP / simulation) -> references/recipes-mlip.md

The same tools cover any computational-simulation field: kinetics error-bar
curves + `fit_linear` (Arrhenius), waterfall-stacked spectra, histogram/box
for sampled distributions, `heatmap` for 2-D parameter scans. Worked recipes:
`examples/plot_demo.py` (`kinetics`, `arrhenius`, `spectra`, `sampling`,
`scan2d`).

Infer column semantics from names/units (e.g. `temperature_C` -> "Temperature
(°C)"); ask when ambiguous. **Never fabricate data, errors or fit results.**

## Hard constraints (machine-verified; violating any hangs the pipeline)

- **Opening existing projects**: only via `project_open` (native arg-launch,
  restarts Origin — warn the user about unsaved work first).
- **Never** `app.Load` / `doc -o` / `doc -n` from COM (deadlocks while attached).
- Dialogs hang COM; the engine watchdog closes them (see `dialogs_recent`), but
  do not generate dialog-producing LabTalk (`type -n`, interactive X-Functions).
- `Execute()` booleans are not trustworthy — rely on readback only.
- Graph pages inside sub-folders are hard to address; keep pages at root.
- Bridge down? `prlctl set "<vm>" --device-connect net0` then
  `origin_vm.py deploy`.
