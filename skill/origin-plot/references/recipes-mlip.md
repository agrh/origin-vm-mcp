# MLIP / simulation figure recipes (Origin via origin-plot MCP)

Column convention: `x` is the abscissa column (1-based); multiple `y` columns
allowed. Ask about error bars / units / semantics when unclear.

## 1. Parity (train/test)
- Columns: DFT, MLIP (+ optional error)
- `graph_create(plot_type=scatter)`; `graph_style(x_title="DFT (eV)", y_title="MLIP (eV)")`
- y=x guide: `labtalk("draw -n -l 0 1;")` or a two-point line CSV
- Annotate RMSE/MAE via a text object (Phase-2; or the composite tool)

## 2. EOS (Volume vs Energy)
- scatter + smooth line; axes "Volume (Å³)" / "Energy (eV)"

## 3. Phonon dispersion
- pre-computed band segments stacked as line curves; high-sym labels via text
- axes "Wave Vector" / "Frequency (THz)"

## 4. RDF g(r)
- shared r column, one line curve per system; "r (Å)" / "g(r)"

## 5. MSD
- time + one MSD column per temperature; "Time (ps)" / "MSD (Å²)"
- diffusion coefficient from slope; log-log via `layer.x.type=2`

## 6. Stress–strain
- one line per direction; mark yield with a text label
- "Strain (%)" / "Stress (GPa)"

## 7. NEB barrier
- reaction coordinate + energy columns; ΔE‡ as a text label
- "Reaction Coordinate" / "Energy (kJ mol⁻¹)"

## 8. GCMC isotherms / Qst
- one scatter+line series per temperature; log x via `layer.x.type=2`
- "Pressure (bar)" / "Uptake (cm³/g)"; Qst subplot "Enthalpy (kJ/mol)"

## 9. PXRD stack
- normalized patterns offset vertically (stack in prep, one page per pattern
  or one page per stack); "2θ (degree)" / "Intensity (a.u.)"

## 10. Band / DOS
- band segments as line curves; DOS as line/area; Fermi level as hline

## 11. Training loss / RMSE
- step + loss columns (train/test), often log-log

## 12. Peak fitting (spectra: PSD, Raman, XPS, XRD peaks)
- `fit_curve(function="gauss"|"lorentz"|"voigt"|"lognormal", x_from=, x_to=)`
  restricts the fit to one peak region; returns values + standard errors +
  r2 + converged
- CAUTION: Origin's gauss/lorentz/lognormal are AREA-normalized —
  report A as peak area; gauss w = 2·sigma; voigt wG/wL = FWHMs
- `draw_to` overlays the fitted curve (crimson line); peak centre/height/
  area then annotate the figure with the fitted numbers

## 13. Adsorption / Freundlich isotherm
- uptake vs pressure (log-x common): `fit_curve(function="allometric1")`
  -> q = a·p^b, report a/b with errors (b ≈ 1 Henry, b < 1 saturation)
- S-shaped V-J / sorption curves -> `function="boltzmann"` (A1, A2, x0, dx)
  or `logistic`; kinetics decays -> `expdec1`/`expdec2` (t1/t2 time constants)
- weighted data: `errcol=` (instrumental 1/σ² weighting)

## Journal layout defaults
- 89 mm single-column / 183 mm double-column; export TIF/PDF at 600 dpi
- fonts >= 8 pt, lines >= 1 pt, color-blind-safe palettes (NPG default)

## Style mining from past projects
- iCloud `Papers/origin_data` + `Papers/Published` hold ~230 historical
  `.opj/.opju`; open with `project_open`, export with `graph_export`, and
  distill fonts/colors/layout into your own theme.
