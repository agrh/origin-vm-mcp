#!/usr/bin/env python3
"""Generate synthetic demo data for every MLIP/simulation figure family.

Produces tidy CSVs in examples/data/ so the worked example in
scripts/make_figures.py runs without any real research data.
"""
import csv
import math
import os

import numpy as np

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "examples", "data")
os.makedirs(OUT, exist_ok=True)
rng = np.random.default_rng(42)


def write(name, header, rows):
    rows = list(rows)
    with open(os.path.join(OUT, name), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print("wrote %-26s %5d rows" % (name, len(rows)))


# 1. parity (DFT vs MLIP energies, meV/atom)
n = 400
truth = np.linspace(-60, 60, n)
pred = truth + rng.normal(0, 3.0, n)
write("demo_parity.csv", ["dft_meV_atom", "mlip_meV_atom"],
      zip(truth.round(3), pred.round(3)))

# 2. EOS (Birch-Murnaghan-like curve, 4 frameworks)
v = np.linspace(0.85, 1.15, 40)
write("demo_eos.csv", ["V_V0", "E_A", "E_B", "E_C", "E_D"],
      [[round(x, 4)] + [round(0.5 * 9 * (x ** -2 - 1) ** 2 * 1e2 + s, 4)
                        for s in (0.0, 0.4, -0.3, 0.2)] for x in v])

# 3. phonon dispersion (3 branches over a synthetic path)
q = np.linspace(0, 1, 60)
rows = []
for i, x in enumerate(q):
    rows.append([round(x, 4),
                 round(4 * math.sin(math.pi * x), 4),
                 round(2.5 * math.sin(2 * math.pi * x) + 3, 4),
                 round(6 - 4 * x + 0.5 * math.sin(4 * math.pi * x), 4)])
write("demo_phonon.csv", ["q", "branch1_THz", "branch2_THz", "branch3_THz"], rows)

# 4. RDF (Gaussian peaks on decaying baseline)
r = np.linspace(1, 10, 200)
g = sum(2.0 * np.exp(-((r - c) / w) ** 2) for c, w in
        ((2.8, 0.25), (4.9, 0.45), (7.2, 0.7))) + 1.0 / r
write("demo_rdf.csv", ["r_A", "g"],
      [[round(x, 3), round(y, 5)] for x, y in zip(r, g)])

# 5. MSD (two temperatures, diffusive)
t = np.linspace(0, 100, 50)
write("demo_msd.csv", ["t_ps", "MSD_300K", "MSD_600K"],
      [[round(x, 2), round(0.35 * x + rng.normal(0, 0.4), 3),
        round(1.4 * x + rng.normal(0, 1.2), 3)] for x in t])

# 6. NEB (two barriers)
rc = np.linspace(0, 1, 9)
neb1 = 31 * np.exp(-((rc - 0.5) / 0.28) ** 2) - 4 * rc
neb2 = 11 * np.exp(-((rc - 0.5) / 0.3) ** 2) + 2 * rc
write("demo_neb.csv", ["rc", "path_main_kJmol", "path_narrow_kJmol"],
      [[round(x, 3), round(a, 3), round(b, 3)]
       for x, a, b in zip(rc, neb1, neb2)])

# 7. isotherms (Langmuir, 2 temperatures x open/closed)
p = np.linspace(0.01, 1.0, 25)
q = lambda pk, km: pk * p / (km + p)
write("demo_isotherm.csv", ["P_bar", "closed_298K", "open_298K"],
      [[round(x, 3), round(a, 4), round(b, 4)]
       for x, a, b in zip(p, q(0.30, 0.25), q(0.33, 0.15))])

# 8. PXRD (Gaussian peaks on a flat baseline)
tt = np.linspace(4, 30, 400)
pattern = sum(100 * np.exp(-((tt - c) / w) ** 2)
              for c, w in ((8.8, 0.10), (9.6, 0.12), (11.2, 0.10),
                           (15.0, 0.14), (18.2, 0.16), (26.0, 0.20)))
write("demo_pxrd.csv", ["two_theta", "intensity"],
      [[round(x, 2), round(y + rng.normal(0, 1.5), 2)]
       for x, y in zip(tt, pattern)])

# 9. training loss (power-law decay, train/valid)
step = np.logspace(1, 5, 40)
write("demo_loss.csv", ["step", "train_rmse", "valid_rmse"],
      [[int(x), round(80 * x ** -0.45, 4), round(95 * x ** -0.42, 4)]
       for x in step])

# 10. selectivity (flat curves per framework)
p2 = np.linspace(0.05, 1.0, 15)
write("demo_selectivity.csv", ["P_bar", "framework_A", "framework_B", "framework_C"],
      [[round(x, 3), round(2.4 + 0.2 * math.sin(x) + rng.normal(0, .05), 3),
        round(4.2 + rng.normal(0, .05), 3), round(6.1 + rng.normal(0, .05), 3)]
       for x in p2])

print("ALL DEMO DATA ->", OUT)

# ---- multi-domain additions (2026-12-04): any simulation peer, not just DFT/MLIP

# 11. chemical kinetics: first-order decay with sampling error (errcol)
t = np.linspace(0, 30, 40)
conc = 100 * np.exp(-0.12 * t) + rng.normal(0, 1.2, t.size)
write("demo_kinetics.csv", ["time_s", "conc_mM", "conc_err_mM"],
      [[round(x, 2), round(c, 3), round(e, 2)]
       for x, c, e in zip(t, conc, np.abs(rng.normal(2.0, 0.6, t.size)) + 0.5)])

# 12. Arrhenius: ln(k) vs 1000/T is linear -> fit_linear returns -Ea/R
invT = np.linspace(1.0, 3.0, 12)          # 1000/T  (T = 333..1000 K)
lnk = 24.0 - 5.2 * invT + rng.normal(0, 0.06, invT.size)
write("demo_arrhenius.csv", ["invT_kK", "ln_k", "ln_k_err"],
      [[round(x, 4), round(y, 4), round(e, 4)]
       for x, y, e in zip(invT, lnk, np.abs(rng.normal(0.05, 0.02, invT.size)))])

# 13. stacked spectra (waterfall): 3 components + noise
wl = np.linspace(200, 800, 200)
def band(c, w, h):
    return h * np.exp(-((wl - c) / w) ** 2)
spec = [band(280, 30, 80) + 0.9 * band(520, 40, 30) + rng.normal(0, 1.5, wl.size),
        band(400, 45, 70) + 0.8 * band(650, 50, 25) + rng.normal(0, 1.5, wl.size),
        band(330, 25, 55) + band(700, 35, 45) + rng.normal(0, 1.5, wl.size)]
write("demo_spectra.csv", ["wavelength_nm", "run_1", "run_2", "run_3"],
      [[round(x, 1)] + [round(v, 3) for v in row]
       for x, row in zip(wl, zip(*spec))])

# 14. sampled energies at 3 temperatures (histogram / box)
rows = []
for mu, sig, n in ((-12.0, 1.2, 400), (-8.0, 2.0, 400), (-4.0, 3.2, 400)):
    for v in rng.normal(mu, sig, n):
        rows.append([round(float(v), 4)])
write("demo_samples.csv", ["E_meV"], rows)

# 15. 2-D parameter scan (contour/heatmap): rate(T, pH) triads
triads = []
for ti, T in enumerate(np.linspace(280, 380, 21)):
    for pi, pH in enumerate(np.linspace(2, 9, 15)):
        k = 0.05 * np.exp(-2400 / T) * (10 ** (-0.35 * abs(pH - 6.5)))
        triads.append([round(float(T), 1), round(float(pH), 2), round(float(k), 7)])
write("demo_scan2d.csv", ["T_K", "pH", "rate_s-1"], triads)

print("multi-domain demo data written")
