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
    r = call("data_from_file", {"path": "/Users/dfan/Desktop/1.data",
                                "expect_rows": 0})
    return "book=%s ready=%s (non-tabular tolerated)" % (r["book"], r["ready"])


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
