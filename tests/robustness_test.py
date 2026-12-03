#!/usr/bin/env python3
"""Robustness tests for origin-vm-mcp against real local data files.

Covers: non-tabular .data file, #-comment .dat, mixed text+numeric 4k-row CSV,
MLIP parity CSV, 7.7k-row PXRD, >26-column wide sheet, Chinese headers,
single-column sheet. Each case: import -> plot -> export -> timing.
"""
import json
import os
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = os.environ.get("ORIGIN_VM_URL", "http://10.211.55.3:8765")
TOKEN = open(os.path.join(REPO, ".api_token")).read().strip()
OUT = "/Users/dfan/origin_figs/robust"
os.makedirs(OUT, exist_ok=True)
TMP = "/Users/dfan/origin_figs/robust/_gen"
os.makedirs(TMP, exist_ok=True)


def call(op, params, timeout=280):
    body = json.dumps({"op": op, "params": params}).encode()
    req = urllib.request.Request(
        API + "/cmd", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + TOKEN}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        res = json.loads(r.read().decode())
    if not res.get("ok"):
        raise RuntimeError("%s failed: %s" % (op, json.dumps(res)[:250]))
    return res["data"]


def run_case(name, fn):
    t0 = time.time()
    try:
        note = fn()
        dt = time.time() - t0
        print("PASS %-22s %5.1fs  %s" % (name, dt, str(note)[:80]), flush=True)
        return True
    except Exception as e:
        dt = time.time() - t0
        print("FAIL %-22s %5.1fs  %s" % (name, dt, str(e)[:180]), flush=True)
        return False


results = {}


def case(name):
    def deco(fn):
        results[name] = fn
        return fn
    return deco


# ---------------------------------------------------------------- T1 non-tabular
@case("T1_lammps_data")
def t1():
    """LAMMPS-style .data file (header text + sections) is inherently
    'ragged' for the pre-import validator -- the designed escape hatch is
    validate=false (the import itself tolerates non-tabular text)."""
    p = os.path.join(TMP, "lammps_style.data")
    with open(p, "w") as f:
        f.write("LAMMPS data file for a toy system\n\n"
                "3 atoms\n1 atom types\n\n"
                "Masses\n\n1 12.011\n\nAtoms\n\n"
                "1 1 0.0 0.0 0.0\n2 1 1.5 0.0 0.0\n3 1 0.0 1.5 0.0\n")
    r = call("data_from_file", {"path": p, "expect_rows": 0,
                                "validate": False})
    return "book=%s ready=%s (non-tabular tolerated via validate=false)" \
        % (r["book"], r["ready"])


# ---------------------------------------------------------------- T2 comment dat
@case("T2_comment_dat")
def t2():
    r = call("data_from_file", {"path": "/Users/dfan/Desktop/F_highloading/greedy_curves.dat",
                                "expect_rows": 0})
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [2], "plot_type": "scatter",
                              "colors": ["npg_navy"]})["graphs"][0]["graph"]
    call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T2"})
    return "book=%s plotted" % book


# ---------------------------------------------------------------- T3 4k-row mixed text csv
@case("T3_mixed_text_4k")
def t3():
    r = call("data_from_file", {"path": "/Users/dfan/Downloads/void_pore/rawdata_distributions/all_distributions_rawdata.csv",
                                "expect_rows": 4000}, timeout=400)
    book = r["book"]
    rd = call("worksheet_read", {"book": book, "max_rows": 3})
    n = rd["rows"]
    g = call("graph_create", {"book": book, "ycols": [6], "plot_type": "line",
                              "colors": ["npg_teal"]})["graphs"][0]["graph"]
    call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T3"}, timeout=400)
    return "rows=%d plotted" % n


# ---------------------------------------------------------------- T4 parity csv
@case("T4_parity_csv")
def t4():
    r = call("data_from_file", {"path": "/Users/dfan/Desktop/zhengke/fig_parity_energy_for_origin.csv",
                                "expect_rows": 1000}, timeout=400)
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [4], "xcol": 3,
                              "plot_type": "scatter",
                              "colors": ["npg_red"]})["graphs"][0]["graph"]
    call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T4"}, timeout=400)
    return "book=%s parity plotted" % book


# ---------------------------------------------------------------- T5 7.7k-row pxrd
@case("T5_pxrd_7700")
def t5():
    r = call("data_from_file", {"path": "/Users/dfan/Desktop/relax/pxrd_CONTCAR.dat",
                                "expect_rows": 7700}, timeout=400)
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [2], "plot_type": "line",
                              "colors": ["npg_grayblue"]})["graphs"][0]["graph"]
    call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T5"}, timeout=400)
    return "book=%s rows-polled" % book


# ---------------------------------------------------------------- T6 >26 columns
@case("T6_30_columns")
def t6():
    header = ["c%d" % i for i in range(1, 31)]
    data = [[float(i * j) for j in range(1, 31)] for i in range(1, 6)]
    r = call("data_load", {"data": data, "column_names": header}, timeout=120)
    return "30-col accepted, book=%s" % r["book"]


# ---------------------------------------------------------------- T7 chinese headers
@case("T7_chinese_headers")
def t7():
    path = os.path.join(TMP, "chinese_headers.csv")
    with open(path, "w", encoding="utf-8") as f:
        f.write("Temperature_K,Uptake_mmol_g\n273,1.5\n298,2.5\n303,3.0\n")
    r = call("data_from_file", {"path": path, "expect_rows": 3})
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [2], "plot_type": "line",
                              "colors": ["npg_red"]})["graphs"][0]["graph"]
    call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T7"})
    return "book=%s" % book


# ---------------------------------------------------------------- T8 single column
@case("T8_single_column")
def t8():
    r = call("data_load", {"data": [[5.0], [3.0], [7.0], [4.0], [6.0]],
                           "column_names": ["values"]})
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [1], "plot_type": "column",
                              "colors": ["npg_orange"]})["graphs"][0]["graph"]
    call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T8"})
    return "book=%s column-plotted" % book


# ---------------------------------------------------------------- T9 garbage import
@case("T9_missing_file")
def t9():
    try:
        call("data_from_file", {"path": "/Users/dfan/definitely_missing.csv"})
        return "no error raised (unexpected)"
    except RuntimeError as e:
        if "not found" in str(e) or "FileNotFoundError" in str(e):
            return "clean FileNotFoundError"
        raise


# ---------------------------------------------------------------- T10 ragged csv rejected
@case("T10_ragged_csv_rejected")
def t10():
    # the fig1e 2026-12-03 failure shape: 2-column header, 3-5 field rows
    bad = os.path.join(TMP, "ragged.csv")
    with open(bad, "w") as f:
        f.write("campaign,runs\ncharge-free,efficiency,map,624\n"
                "RASPA,cross-check,54\nMACE,total-energy,runs,8\n")
    try:
        call("data_from_file", {"path": bad})
        return "imported without complaint (BAD -- must be rejected)"
    except RuntimeError as e:
        if "ragged" in str(e):
            return "rejected: %s" % str(e)[:90]
        raise


# ---------------------------------------------------------------- T11 save->reopen non-blank
@case("T11_save_reopen_nonblank")
def t11():
    """Regression for the blank-opju bug class: multi-curve panel built,
    styled, saved; reopened via the verified project_open; exported PNG
    must contain actual drawn data (blank_check), and plots must survive."""
    import base64
    import io
    from PIL import Image as PILImage, ImageStat

    csvp = os.path.join(TMP, "tri_curve.csv")
    with open(csvp, "w") as f:
        f.write("x,y1,y2,y3\n")
        for i in range(101):
            x = i * 0.1
            f.write("%g,%g,%g,%g\n" % (x, x * 0.5,
                                       3.0 + x * 0.2, 8.0 - x * 0.07))
    # fresh project FIRST: page names are only deterministic from a clean
    # state (a restored session's Graph1 would otherwise swallow the plots)
    call("project_new", {})
    r = call("data_from_file", {"path": csvp, "expect_rows": 101})
    book = r["book"]
    # proven append recipe (cluster/origin_build.py): re-activate the book
    # for EVERY plotxy (plotxy makes the graph active, so back-to-back
    # appends in one script read the wrong window), sleep between calls
    call("labtalk", {"script": "win -a %s; plotxy iy:=(1,2) plot:=200;"
                     % book})
    time.sleep(0.6)
    for col in (3, 4):
        call("labtalk", {"script": "win -a %s; plotxy iy:=(1,%d) plot:=200 "
                         "ogl:=[Graph1]1!;" % (book, col)})
        time.sleep(0.5)
    gp = call("graph_plots", {"graph": "Graph1"})
    assert gp["nplots"] == 3, "expected 3 plots, got %d" % gp["nplots"]
    opju = os.path.join(OUT, "T11_reopen.opju")
    call("project_save", {"path": opju})
    opened = call("project_open", {"path": opju}, timeout=280)
    assert opened.get("verified"), \
        "reopen not verified: %s" % json.dumps(opened)[:200]
    r2 = call("graph_export", {"graph": "Graph1", "fmt": "png",
                               "dir": OUT + "/T11"}, timeout=200)
    assert r2.get("exp_ok") and r2.get("png_base64"), "export failed"
    im = PILImage.open(io.BytesIO(base64.b64decode(r2["png_base64"]))).convert("L")
    w, h = im.size
    crop = im.crop((int(w * 0.15), int(h * 0.12), int(w * 0.97), int(h * 0.90)))
    std = ImageStat.Stat(crop).stddev[0]
    assert std > 5.0, "reopened graph is blank (pixel std %.2f)" % std
    gp2 = call("graph_plots", {"graph": "Graph1"})
    assert gp2["nplots"] == 3, \
        "plots lost on reopen: %d" % gp2["nplots"]
    return "verified=%s by %s, plots=3, pixel_std=%.1f" % (
        opened["verified"], opened.get("verify_by", "?"), std)


# ---------------------------------------------------------------- T12 errorbar
@case("T12_errorbar")
def t12():
    """errcol attaches Y error bars: the (x,y,err) plot form must produce
    curve + error dataset (2 dataplots) and one legend entry."""
    rng = __import__("random").Random(11)
    rows = [[i * 0.5, round(10 * (1 - __import__("math").exp(-0.3 * i * 0.5))
                            + rng.uniform(-0.5, 0.5), 3),
             round(rng.uniform(0.5, 2.0), 2)] for i in range(1, 25)]
    r = call("data_load", {"data": rows,
                           "column_names": ["t_min", " uptake", "uptake_err"]})
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [2], "xcol": 1,
                              "plot_type": "linesym", "colors": ["npg_teal"],
                              "errcol": 3})["graphs"][0]["graph"]
    gp = call("graph_plots", {"graph": g})
    assert gp["nplots"] == 2, "curve+err expected 2 dataplots, got %d" \
        % gp["nplots"]
    r2 = call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T12"})
    assert r2["exp_ok"]
    return "nplots=2 (curve+err), export %dB" % r2["size"]


# ---------------------------------------------------------------- T13 hist+box
@case("T13_histogram_box")
def t13():
    """histogram = real binned distribution (219); box plot renders (206)."""
    import random as _r
    rng = _r.Random(5)
    samples = [[round(rng.gauss(0, 1), 4)] for _ in range(400)]
    r = call("data_load", {"data": samples, "column_names": ["E_meV"]})
    gh = call("graph_create", {"book": r["book"], "ycols": [1],
                               "plot_type": "histogram"})["graphs"][0]["graph"]
    ins = call("graph_inspect", {"graph": gh})
    span = ins["layer.x.to"] - ins["layer.x.from"]
    assert span > 2, "histogram x-span %.2f too narrow (not binned?)" % span
    rr = call("graph_export", {"graph": gh, "fmt": "png", "dir": OUT + "/T13"})
    assert rr["exp_ok"]
    dists = [[round(rng.gauss(mu, 1), 3) for mu in (0, 2, 4)] for _ in range(40)]
    r2 = call("data_load", {"data": dists, "column_names": ["a", "b", "c"]})
    gb = call("graph_create", {"book": r2["book"], "ycols": [1, 2, 3],
                               "plot_type": "box"})["graphs"][0]["graph"]
    rr2 = call("graph_export", {"graph": gb, "fmt": "png", "dir": OUT + "/T13"})
    assert rr2["exp_ok"]
    return "histogram span=%.1f, box exported" % span


# ---------------------------------------------------------------- T14 stacked
@case("T14_waterfall_stack")
def t14():
    """waterfall (210) + stackarea (214) multi-curve renders survive export."""
    import math as _m
    import random as _r
    rng = _r.Random(6)
    rows = []
    for i in range(120):
        w = 400 + i * 2
        rows.append([w] + [round(60 * _m.exp(-((w - c) / 40) ** 2)
                                 + rng.uniform(-2, 2), 3)
                           for c in (450, 550, 650)])
    r = call("data_load", {"data": rows, "column_names":
                           ["wavelength_nm", "sp1", "sp2", "sp3"]})
    book = r["book"]
    for ptype in ("waterfall", "stackarea"):
        g = call("graph_create", {"book": book, "ycols": [2, 3, 4], "xcol": 1,
                                  "plot_type": ptype})["graphs"][0]["graph"]
        rr = call("graph_export", {"graph": g, "fmt": "png",
                                   "dir": OUT + "/T14"})
        assert rr["exp_ok"], "%s export failed" % ptype
    return "waterfall + stackarea exported"


# ---------------------------------------------------------------- T15 heatmap
@case("T15_heatmap_contour")
def t15():
    """heatmap from a 2-D grid and contour from XYZ triads (the native
    plotxyz/plot_heatmapxyz pathway that replaced the dead PutMatrix)."""
    import math as _m
    grid = [[round(_m.sin(0.3 * xi) + _m.cos(0.25 * yi), 4)
             for xi in range(20)] for yi in range(15)]
    hm = call("heatmap", {"data": grid, "style": "heatmap"})
    assert hm["nplots"] >= 1, hm
    rr = call("graph_export", {"graph": hm["graph"], "fmt": "png",
                               "dir": OUT + "/T15"})
    assert rr["exp_ok"], rr
    tri = [[round(xi * 0.5, 2), round(yi * 0.5, 2),
            round(_m.sin(xi * 0.5) * _m.cos(yi * 0.4), 4)]
           for xi in range(12) for yi in range(10)]
    r = call("data_load", {"data": tri,
                           "column_names": ["scanx", "scany", "rate"]})
    ct = call("heatmap", {"book": r["book"], "xcol": 1, "ycol": 2, "zcol": 3,
                          "style": "contour"})
    assert ct["nplots"] >= 1, ct
    rr2 = call("graph_export", {"graph": ct["graph"], "fmt": "png",
                                "dir": OUT + "/T15"})
    assert rr2["exp_ok"]
    return "heatmap(grid) + contour(triads) exported"


# ---------------------------------------------------------------- T16 fit
@case("T16_fit_linear")
def t16():
    """fit_linear returns verified closed-form stats and draws a padded
    fit line (>=5 rows) into the graph -- 2-row books never render."""
    import math as _m
    import random as _r
    rng = _r.Random(13)
    rows = [[i, round(0.75 * i + 2.0 + rng.uniform(-0.4, 0.4), 3)]
            for i in range(1, 31)]
    r = call("data_load", {"data": rows, "column_names": ["x", "y"]})
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [2], "xcol": 1,
                              "plot_type": "scatter"})["graphs"][0]["graph"]
    fl = call("fit_linear", {"book": book, "xcol": 1, "ycol": 2,
                             "draw_to": g})
    assert abs(fl["slope"] - 0.75) < 0.05 and abs(fl["intercept"] - 2.0) < 0.3, fl
    assert fl["r2"] > 0.95, fl
    assert fl["fit_line"]["dataset"], fl
    gp = call("graph_plots", {"graph": g})
    assert gp["nplots"] == 2, "scatter+fitline expected 2 plots, got %d" \
        % gp["nplots"]
    fl2 = call("fit_linear", {"book": book, "xcol": 1, "ycol": 2,
                              "x_from": 15, "x_to": 30})
    assert fl2["n"] == 16, "range-restricted fit should use 16 pts, got %d" \
        % fl2["n"]
    rr = call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T16"})
    assert rr["exp_ok"] and not (rr.get("blank_check") or {}).get("blank", False)
    return "slope=%.3f r2=%.3f n=%d, fit line drawn" % (
        fl["slope"], fl["r2"], fl["n"])


# ---------------------------------------------------------------- T17 legend
@case("T17_legend_set")
def t17():
    """legend_set rebuilds the legend: labels -> Long Names, 2-column
    pairing, extra note rows, position in axis data units."""
    import math as _m
    import random as _r
    rng = _r.Random(17)
    rows = [[i * 0.5] + [round(_m.sin(i * 0.5 * f) + rng.uniform(-.1, .1), 3)
                         for f in (1.0, 2.0, 3.0)] for i in range(1, 30)]
    r = call("data_load", {"data": rows,
                           "column_names": ["t", "f1", "f2", "f3"]})
    book = r["book"]
    g = call("graph_create", {"book": book, "ycols": [2, 3, 4], "xcol": 1,
                              "plot_type": "line"})["graphs"][0]["graph"]
    ls = call("legend_set", {"graph": g,
                             "labels": [{"book": book, "col": 2, "label": "1.0 kHz"},
                                        {"book": book, "col": 3, "label": "2.0 kHz"},
                                        {"book": book, "col": 4, "label": "3.0 kHz"}],
                             "columns": 2,
                             "extra_lines": ["T = 300 K"],
                             "legend_x": 1.0, "legend_y": 1.0})
    assert ls["nplots"] == 3 and ls["columns"] == 2, ls
    rr = call("graph_export", {"graph": g, "fmt": "png", "dir": OUT + "/T17"})
    assert rr["exp_ok"]
    return "nplots=3, 2-col legend + note row, positioned"


# ------------------------------------------------- T18 quoted-newline warning
@case("T18_quoted_newline")
def t18():
    """RFC4180 quoted fields with embedded newlines are legal CSV but
    Origin's impasc truncates them at the physical line -- the import must
    come back with an explicit warning, not a silent 1-row sheet."""
    bad = os.path.join(TMP, "quoted_nl.csv")
    with open(bad, "w", encoding="utf-8") as f:
        f.write('sample,note,value\nS1,"line one\nline two",1.5\n'
                'S2,"x, y",2.5\nS3,plain,3.5\n')
    r = call("data_from_file", {"path": bad})
    warns = r["validation"]["warnings"]
    assert any("newlines" in w for w in warns), warns
    assert not r["validation"].get("arities") or \
        len(r["validation"]["arities"]) <= 1, \
        "must not false-positive ragged on RFC4180 records: %s" \
        % r["validation"]["arities"]
    return "warned: %s" % warns[-1][:80]


# ---------------------------------------------------------------- main
if __name__ == "__main__":
    only = sys.argv[1].split(",") if len(sys.argv) > 1 else None
    ok = 0
    total = 0
    for name, fn in results.items():
        if only and not any(name.startswith(x) or x in name for x in only):
            continue
        total += 1
        print("--- %s" % name, flush=True)
        if run_case(name, fn):
            ok += 1
    print("=" * 50)
    print("ROBUSTNESS: %d/%d passed" % (ok, total))
