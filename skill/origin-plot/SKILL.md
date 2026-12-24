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
   waterfall/bar/stackarea/stackbar; `errcol` adds Y error bars;
   `symbol_shape` (none/square/circle/triangle_up/triangle_down/diamond/plus/
   multiply, code 0-7, or `"auto"` = distinct shape per curve — use for
   multi-curve linesym so curves survive greyscale printing) with
   `symbol_size` (pt). Requesting colors or symbols switches multi-curve
   plots to the sequential path (per-curve styling honored). NOTE: symbols
   have NO LabTalk readback — verify them on the exported PNG.
4. **Special plots**: 2-D fields -> `heatmap` (2-D grid array, or x/y/z triad
   columns; style contour|heatmap; `label="Z"` + `template="Heat_Map_With_Labels"`
   for annotated heatmaps; text X/Y columns give categorical axes), then
   `heatmap_style` for palette / z range / explicit colour-band `levels` /
   per-cell `label_form` / colour-bar (`Spectrum1`) settings; legends with
   swatches -> `legend_set`;
   verified linear regression -> `fit_linear` (optionally `draw_to` a graph);
   nonlinear least squares -> `fit_curve` (gauss/lorentz/voigt/lognormal/sine/
   expdec1/expdec2/expgrow1/boltzmann/logistic/hill/allometric1; `p0` initial
   guesses by canonical param name; `errcol` = instrumental weighting;
   `x_from`/`x_to` fit window; `draw_to` draws the fitted curve as a crimson
   line). Returns parameter values + standard errors + r2/adj_r2/ssr/dof/
   rmse + `converged` — **only report results when `converged == true`**
   (fitstatus "100"); Origin's gauss/lorentz/lognormal are AREA-normalized
   (gauss: w = 2σ, A = area)
5. **Style**: `graph_style(x_title, y_title, x_from, x_to, legend_text, frame="box")`
   for titles/ranges, then `publication_style(...)` for the journal look:
   `title_size_pt`, `tick_size_pt`, `legend_size_pt`, `x_tick_inc`,
   `y_tick_inc`, `x_minor_ticks`, `y_minor_ticks`, `line_width_pt`,
   `tick_dir` (in/out/both — verified codes 1/2/3), `font` (family, e.g.
   "Arial"/"Times New Roman" — applied via numeric font IDs to titles,
   legend and tick labels; `font$` strings are write-only on 2026). Every
   setting is verified by LabTalk readback; **readback mismatch = not
   applied, retry or change method**.
   - `line_width_pt` is in POINTS; internally it is converted to Origin's
     `set -w` units as `500 × pt` (re-calibrated on Origin 2026: `w=700`
     reads back 1.4 pt and renders as a 1.44 pt PDF stroke).
   - `page_width_cm` / `page_height_cm` set the page size (clears the
     `page.kar` aspect lock and writes `page.width/height` in printer dots);
     `box=0` removes the frame.
   - The four-sided frame is verified through `layer.x/y.opposite`
     (`layer.box` readback is unreliable/no-op on 2026).
   - `page.width/height` are NOT writable on 2026 (assignment collapses the
     page to 2×2 pt); keep Origin's default page and let the 600-dpi export
     do the work.
6. **Export**: `graph_export(fmt=png|pdf|tif)` — PNG returns inline and a QA PDF
   is audited for text/text, text/curve, text/frame and clipping collisions.
   Delivery requires `figure_audit.verdict == "PASS"`; on failure inspect the
   generated `.overlay.pdf`. `allow_failed_audit=True` is debugging-only.
7. **Recheck**: `graph_inspect` for deterministic axis/legend/frame/layer geometry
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

- **Four-sided Cartesian frames**: `graph_create`/`graph_style` apply
  `layer.x/y.opposite = 1` and read them back (`layer.box` is sent too, but its
  readback is unreliable on 2026); `graph_inspect` must report
  `four_sided == True`. Non-Cartesian structure views are exempt.
- **No label/legend on curves or frames**: place legends outside the data
  region (and outside the four-sided frame — the collision audit treats any
  text inside the frame rect as colliding with it) with
  `legend_set`/`legend_x`/`legend_y`; never accept a collision because the
  corner looks empty at one zoom level.
- **Legends**: use `legend_set` with `labels=[{book,col,label}]` (it writes
  each column's Long Name and regenerates the legend so every row keeps its
  swatch). `graph_style(legend_text=...)` accepts `\n` and turns it into a
  real legend line break, but only the first row gets a swatch -- prefer
  `legend_set`.
  - Re-labeling an EXISTING legend leaves a stale box on 2026 (the frame
    no longer fits the new text -> real audit FAILs). Rebuild fresh:
    `labtalk("label -r legend; legend.fsize = <pt>; legend -r;")`, then
    reposition with `legend_x`/`legend_y`. After ANY `legend_set`, re-apply
    `publication_style(legend_size_pt=...)` before export.
  - Keep label text short enough for the frame: overflowing text past the
    legend frame is a REAL audit failure (see Graph1/Graph3 sessions,
    2026-12-25).
- **Multi-column plots**: `graph_create(ycols=[2,3,4])` now really draws one
  curve per column (the worksheet is reactivated before every `plotxy
  ogl:=`); per-curve `colors`/`width` are applied by the names Origin
  actually assigned (`layer.plotN.name$`), not by guessing `<book>_<col>`.
- **Nonlinear fitting goes through `fit_curve`**: on 2026 `nlbegin` silently
  no-ops without `nltree:=<name>`, results live in the fit tree (no `nlr.*`
  object) and are wiped by `nlend` — the op encodes the verified invocation
  (probes 2026-12-25). A failed fit returns `converged=false` with the stuck
  initial values instead of raising: NEVER report them as results.
- **Export**: `graph_export(dpi=600)` exports a vector PDF from Origin and
  rasterises it with `pdftoppm` on the host, so the PNG carries true 600-dpi
  detail. `out_dir` MUST be under `/Users/<user>` (the only share visible to
  the VM); any other POSIX path now raises instead of silently writing
  nowhere. `graph_export_all` is the bulk PREVIEW path (Origin's default
  raster dpi + blank verdicts, JSON only) — deliverables still go through
  `graph_export` for the audit gate.
- **Composites need a gap**: create panels first, then
  `graph_merge(rows=..., cols=..., gap_mm=4)`. The bridge uses Origin's
  `row`/`col` + `spaceunit="mm"` + `xgap`/`ygap` options, reads back layer
  rectangles and rejects overlapping/touching panels.
- **Final PDF audit is blocking**: `graph_export` runs it by default. A failed
  audit writes an overlay PDF; fix the layout and re-export. Do not deliver with
  `allow_failed_audit=True`.
- **Opening existing projects**: only via `project_open` (native arg-launch,
  restarts Origin — warn the user about unsaved work first).
- **Never** `app.Load` / `doc -o` / `doc -n` from COM (deadlocks while attached).
- Dialogs hang COM; the engine watchdog closes them (see `dialogs_recent`), but
  do not generate dialog-producing LabTalk (`type -n`, interactive X-Functions).
- `Execute()` booleans are not trustworthy — rely on readback only.
- Graph pages inside sub-folders are hard to address; keep pages at root.
- Bridge down? `prlctl set "<vm>" --device-connect net0` then
  `origin_vm.py deploy`.
