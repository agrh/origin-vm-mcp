# origin_api.py -- zero-dependency HTTP bridge to Origin 2018 COM (Windows guest).
# Runs inside the Parallels VM in the INTERACTIVE user session (schtasks /it).
#   python origin_api.py  -> serves POST /cmd + GET /health on 0.0.0.0:8765
# Auth: Authorization: Bearer <token>  (token from C:\\OriginProbe\\api_token or env ORIGIN_API_TOKEN)
# Design notes (validated in Phase 0, see repo docs/phase0-report.md):
#   - Origin COM is ROT-based: ensure Origin95_64.exe is running, then EnsureDispatch.
#   - COM has thread affinity: ALL COM calls run on ONE worker thread via a queue.
#   - A PID-scoped watchdog dismisses modal dialogs (they would hang COM forever).
#   - LabTalk Execute() returns bool and is NOT trustworthy; every op verifies via
#     LTVar/LTStr readback or filesystem evidence.
import base64
import hmac
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST_HOME_R = os.environ.get("ORIGIN_HOST_HOME", r"\\Mac\Home")  # Parallels share
WORK_DIR = os.environ.get("ORIGIN_WORK_DIR", r"C:\OriginProbe")
TOKEN_FILE = os.path.join(WORK_DIR, "api_token")
PORT = int(os.environ.get("ORIGIN_API_PORT", "8765"))
EXPORT_BASE = os.environ.get("ORIGIN_EXPORT_DIR", r"C:\OriginExport")
PROJECT_DIR = os.environ.get("ORIGIN_PROJECT_DIR", r"C:\OriginProjects")
ORIGIN_PROJECTS = PROJECT_DIR


def _detect_origins():
    """Find installed Origin builds: {version_float: exe_path}.

    Scans every OriginLab install dir (default "C:\\Program Files\\OriginLab",
    override with env ORIGIN_INSTALL_ROOT) for the main executable
    (Origin64.exe for 2021+; legacy 2018 uses Origin95_64.exe). The newest
    build wins -- override with env ORIGIN_EXE for a fixed choice.
    """
    import glob
    root = os.environ.get("ORIGIN_INSTALL_ROOT",
                          r"C:\Program Files\OriginLab")
    year2ver = {2018: 9.5, 2019: 9.6, 2020: 9.7, 2021: 9.8, 2022: 9.9,
                2023: 10.0, 2024: 10.1, 2025: 10.2, 2026: 10.3}
    out = {}
    for d in sorted(glob.glob(os.path.join(root, "Origin*"))):
        m = re.search(r"(\d{4})$", d)
        if not m:
            continue
        year = int(m.group(1))
        exe = None
        for name in ("Origin64.exe", "Origin95_64.exe"):
            p = os.path.join(d, name)
            if os.path.exists(p):
                exe = p
                break
        if exe:
            out[year2ver.get(year, year / 1000.0)] = exe
    return out


ORIGINS = _detect_origins()
if os.environ.get("ORIGIN_EXE"):
    ORIGIN_EXE = os.environ["ORIGIN_EXE"]
elif ORIGINS:
    ORIGIN_EXE = ORIGINS[max(ORIGINS)]      # newest installed build
else:
    ORIGIN_EXE = None

PLOT_CODES = {"line": 200, "scatter": 201, "linesym": 202, "column": 203,
              "area": 204, "waterfall": 208, "histogram": 209}

STATE = {
    "token": None,
    "started": time.time(),
    "dialogs_seen": [],
    "last_error": None,
    "worker_busy_since": None,   # wall time when current COM job started
}

_lock_queue = queue.Queue()
_job_id = [0]

# NPG (Nature Publishing Group) palette -- default journal colors
NPG_RGB = {
    "npg_red": (230, 75, 53), "npg_cyan": (77, 187, 213), "npg_teal": (0, 160, 135),
    "npg_navy": (60, 84, 136), "npg_orange": (243, 155, 127), "npg_grayblue": (132, 145, 180),
    "npg_mint": (145, 209, 197), "npg_crimson": (220, 0, 0), "npg_brown": (126, 97, 72),
    "npg_sand": (176, 156, 133), "black": (0, 0, 0), "gray": (128, 128, 128),
}
NPG_ORDER = ["npg_red", "npg_cyan", "npg_teal", "npg_navy", "npg_orange",
             "npg_grayblue", "npg_mint", "npg_crimson", "npg_brown", "npg_sand"]


def _color_rgb(spec):
    """Color spec: NPG name, (r,g,b) list, or index into NPG_ORDER."""
    if spec is None:
        return None
    if isinstance(spec, int):
        spec = NPG_ORDER[spec % len(NPG_ORDER)]
    if isinstance(spec, str) and spec in NPG_RGB:
        return NPG_RGB[spec]
    if isinstance(spec, (list, tuple)) and len(spec) == 3:
        return tuple(spec)
    raise ValueError("bad color spec: %r" % (spec,))


def _col_letter(n):
    """Worksheet column number (1-based) -> dataset letters (A..Z, AA..)."""
    if n < 1:
        raise ValueError("column %d out of range" % n)
    letters = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


# --------------------------------------------------------------------------
# path mapping
# --------------------------------------------------------------------------
HOME_USER = os.environ.get("ORIGIN_HOST_USER", "dfan")


def to_guest_path(p):
    if not p:
        return p
    if p.lower().startswith("\\\\mac\\home"):
        return p                      # already a guest UNC path
    if p.startswith("/Users/"):
        parts = p[len("/Users/"):].split("/", 1)
        if parts[0].lower() != HOME_USER:
            raise ValueError("only paths under /Users/%s are shared with the VM"
                             % HOME_USER)
        if len(parts) == 1:
            return "\\\\Mac\\Home\\"
        return "\\\\Mac\\Home\\" + parts[1].replace("/", "\\")
    if p.startswith("/"):
        return p.replace("/", "\\")   # guest-local absolute path, unix style
    return p                          # assume guest-native (C:\...) already


def to_host_path(p):
    if not p:
        return p
    low = p.lower()
    if low.startswith("\\\\mac\\home\\"):
        return "/Users/%s/" % HOME_USER + p[11:].replace("\\", "/")
    if low == "\\\\mac\\home":
        return "/Users/%s" % HOME_USER
    return p


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


# --------------------------------------------------------------------------
# dialog watchdog
# --------------------------------------------------------------------------
def _start_watchdog():
    import win32con
    import win32gui
    import win32process

    def _dialog_text(hwnd):
        texts = []

        def child_cb(h, _):
            try:
                t = win32gui.GetWindowText(h)
                if t:
                    texts.append(t)
            except Exception:
                pass
        try:
            win32gui.EnumChildWindows(hwnd, child_cb, None)
        except Exception:
            pass
        return " | ".join(texts[:6])

    def _loop():
        while True:
            # Only police dialogs while an MCP job is in flight. When idle,
            # never touch the user's own interactive Origin sessions.
            if STATE.get("worker_busy_since") is None:
                time.sleep(1.0)
                continue
            # refresh each pass: dialogs can belong to ANY process in the
            # Origin family (Origin95_64.exe, ORGExportAux.exe, ...), and
            # processes may start or die at any moment
            pids = _origin_family_pids()
            try:
                def cb(hwnd, _):
                    try:
                        if win32gui.GetClassName(hwnd) != "#32770":
                            return
                        if not win32gui.IsWindowVisible(hwnd):
                            return
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        if pid not in pids:
                            return
                        title = win32gui.GetWindowText(hwnd)
                        body = _dialog_text(hwnd)
                        STATE["dialogs_seen"].append(
                            {"t": time.strftime("%H:%M:%S"), "title": title,
                             "body": body[:300]})
                        del STATE["dialogs_seen"][:-50]
                        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                    except Exception:
                        pass
                win32gui.EnumWindows(cb, None)
            except Exception:
                pass
            time.sleep(1.0)

    threading.Thread(target=_loop, daemon=True).start()


ORIGIN_FAMILY = ("Origin95_64.exe", "ORGExportAux.exe", "ORGABFFIO.exe",
                 "RunOriginFile.exe")

_pids_cache = {"t": 0.0, "pids": set()}
_PIDS_TTL = 3.0          # seconds -- tasklist is expensive; never flood it


def _origin_family_pids():
    """PIDs of all Origin-family processes (cached, TTL 3 s).

    NOTE: tasklist may report the image as the 8.3 short name (ORIGIN~1.EXE)
    depending on how the process was started, so match loose prefixes.
    """
    now = time.time()
    if now - _pids_cache["t"] < _PIDS_TTL:
        return _pids_cache["pids"]
    try:
        tl = subprocess.run(["tasklist", "/FO", "CSV"], capture_output=True,
                            text=True, timeout=15).stdout
    except Exception:
        return _pids_cache["pids"]
    pids = set()
    for line in tl.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 2:
            continue
        low = parts[0].lower()
        if low.startswith("origin") or low.startswith("org"):
            try:
                pids.add(int(parts[1]))
            except ValueError:
                pass
    _pids_cache["t"] = now
    _pids_cache["pids"] = pids
    return pids


def kill_origin_family():
    pids = _origin_family_pids()
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True)
    return len(pids)


def _origin_pid():
    """PID of any running Origin main executable (cached; None if none)."""
    for pid in _origin_family_pids():
        # family scan already filters to origin/org prefixes; any hit works
        # for liveness reporting (exact exe identity lives in op_status)
        return pid
    return None


# --------------------------------------------------------------------------
# COM worker: ONE dedicated thread (COM objects have thread affinity)
# --------------------------------------------------------------------------
class OriginEngine:
    def __init__(self):
        self.app = None
        self.q = queue.Queue()
        self._started = False
        self.lock = threading.Lock()   # serializes submitters, not COM
        self.allow_autolaunch = True   # False during project_open (arg-launch owns startup)

    def _ensure_worker(self):
        if self._started:
            return
        self._started = True

        def loop():
            import pythoncom
            pythoncom.CoInitialize()
            while True:
                fn, res_q, done = self.q.get()
                try:
                    self.ensure()
                    res_q.put(("ok", fn(self)))
                except BaseException as e:   # noqa: BLE001 - report all
                    res_q.put(("err", e))
                finally:
                    done.set()

        threading.Thread(target=loop, daemon=True).start()

    def ensure(self):
        if self.app is not None:
            return
        import win32com.client
        deadline = time.time() + 90
        last_err = None
        while time.time() < deadline:
            try:
                self.app = win32com.client.gencache.EnsureDispatch(
                    "Origin.ApplicationSI")
                self.app.Execute("@E = 0;")
                return
            except Exception as e:
                last_err = str(e)
                self.app = None
                if self.allow_autolaunch and _origin_pid() is None:
                    try:
                        subprocess.Popen([ORIGIN_EXE])
                    except Exception:
                        pass
                time.sleep(4)
        raise RuntimeError("Origin COM connect failed after 90s: %s" % last_err)

    def call(self, fn, timeout=300):
        """Run fn(engine) on the dedicated COM worker thread; wait with timeout."""
        self._ensure_worker()
        res_q = queue.Queue()
        done = threading.Event()
        STATE["worker_busy_since"] = time.time()
        self.q.put((fn, res_q, done))
        if not done.wait(timeout):
            raise TimeoutError("COM op timed out after %ss "
                               "(worker may be stuck; run "
                               "`host/origin_vm.py deploy` to restart the API)"
                               % timeout)
        kind, payload = res_q.get_nowait()
        STATE["worker_busy_since"] = None
        if kind == "err":
            raise payload
        return payload


ENGINE = OriginEngine()


# --------------------------------------------------------------------------
# ops (each receives params, runs on caller thread with engine lock held)
# --------------------------------------------------------------------------
def op_health(params):
    busy = STATE.get("worker_busy_since")
    return {"origin_running": _origin_pid() is not None,
            "uptime_s": round(time.time() - STATE["started"]),
            "worker_busy_s": round(time.time() - busy) if busy else None,
            "dialogs_recent": STATE["dialogs_seen"][-5:]}


def op_status(params):
    def work(eng):
        v = eng.app.LTVar("@V")
        active = eng.app.LTStr("%H")
        return {"origin_version": str(v), "active_window": active,
                "origin_pid": _origin_pid(), "origin_exe": ORIGIN_EXE,
                "installed": {str(k): v for k, v in ORIGINS.items()},
                "user_files": eng.app.Path(0)}
    return _run(work)


def op_project_new(params):
    """Start a clean project. NewProject() silently fails while Origin is
    busy, which corrupts every later recipe with stale pages -- so verify
    emptiness and, on failure, restart the Origin process (verified clean)."""
    def work(eng):
        for attempt in (1, 2):
            eng.app.NewProject()
            eng.app.Execute("@E = 0;")
            eng.app.Execute('double __n = 0;')
            eng.app.Execute('doc -e W { __n = __n + 1; }')
            try:
                cnt = int(float(eng.app.LTVar("__n")))
            except Exception:
                cnt = -1
            if cnt == 0:
                return {"active_window": str(eng.app.LTStr("%H")),
                        "clean": True}
            # still dirty: restart the whole Origin process
            subprocess.run(["taskkill", "/F", "/IM", "Origin64.exe"],
                           capture_output=True)
            subprocess.run(["taskkill", "/F", "/IM", "Origin95_64.exe"],
                           capture_output=True)
            kill_origin_family()
            time.sleep(5)
            eng.app = None
        raise RuntimeError("could not obtain a clean project after restart")
    return _run(work, timeout=280)


def op_project_open(params):
    """Open a project file by native shell launch.

    On this Origin 2018 build every project-level replacement (app.Load,
    doc -o, doc -n) deadlocks while a COM client is attached (probes
    load/load2/load3 + e2e). The only reliable path: fully exit Origin,
    launch the file via shell association (double-click equivalent, no COM
    attached during load), then reconnect. NOTE: this restarts Origin --
    unsaved work in the running instance is lost.
    """
    path = to_guest_path(params["path"])
    if not os.path.exists(path):
        raise FileNotFoundError("guest path not found: %s" % path)
    local = ORIGIN_PROJECTS
    os.makedirs(local, exist_ok=True)
    # unique name: a previous Origin may still hold the old copy locked
    stem, ext = os.path.splitext(os.path.basename(path))
    local_path = os.path.join(
        local, "%s_%s%s" % (stem, time.strftime("%H%M%S"), ext or ".opju"))
    import shutil
    shutil.copyfile(path, local_path)

    subprocess.run(["taskkill", "/F", "/IM", "Origin95_64.exe"],
                   capture_output=True)
    kill_origin_family()      # 8.3 short-name instances evade /IM matching
    time.sleep(4)
    ENGINE.app = None                     # cached COM object is now dead
    # Launch Origin WITH the file as argv (probe_argopen verified: loads the
    # project deterministically; shell `start` association is unreliable).
    ENGINE.allow_autolaunch = False       # bare Popen in ensure() would race
    try:
        # Launch 1: Origin starts; a session-restore may replace the arg
        # project shortly after startup (observed on this build).
        subprocess.Popen([ORIGIN_EXE, local_path])
        time.sleep(50)
        # Launch 2: forward the file to the now-running instance. Session
        # restore only runs at startup, so this open STICKS (verified).
        subprocess.Popen([ORIGIN_EXE, local_path])
        time.sleep(8)

        def w_active(eng):
            return str(eng.app.LTStr("%H"))
        active = ""
        deadline = time.time() + 120
        while time.time() < deadline:
            time.sleep(4)
            try:
                active = ENGINE.call(w_active, timeout=25)
                if active:
                    break
            except Exception:
                continue
    finally:
        ENGINE.allow_autolaunch = True
    inv = op_project_inventory({})
    return {"active_window": active, "source": path,
            "local_path": local_path, "inventory": inv.get("data", {})}


def op_project_save(params):
    path = to_guest_path(params["path"])
    ensure_dir(os.path.dirname(path) or ".")

    def work(eng):
        ok = eng.app.Save(path)
        size = os.path.getsize(path) if os.path.exists(path) else 0
        return {"save_ok": bool(ok), "size": size, "guest_path": path,
                "host_path": to_host_path(path)}
    return _run(work)


def op_data_load(params):
    data = params["data"]                    # 2d array
    if not data or not isinstance(data[0], list):
        raise ValueError("data must be a 2d array")
    ncols = len(data[0])

    def work(eng):
        eng.app.Execute("win -t data;")
        book = str(eng.app.LTStr("%H"))
        rows = len(data)
        # None (missing) -> Origin missing value via 0-row guard: replace with
        # None-safe lists per column is not supported by PutWorksheet; drop
        # trailing all-None columns is NOT done here. Pass through as-is but
        # convert None to -9999 sentinel the caller can rescale away? No --
        # PutWorksheet accepts python lists of float/int only: sanitize.
        import math
        clean = [[v if v is not None else math.nan for v in row] for row in data]
        ok = eng.app.PutWorksheet(book, clean, 0, 0)
        names = params.get("column_names") or []
        set_labels = []
        for i, name in enumerate(names[:ncols], start=1):
            eng.app.Execute('col(%d)[L]$ = "%s";' % (i, name.replace('"', "")))
            set_labels.append(name)
        readback = []
        for i in range(1, min(ncols, 4) + 1):
            try:
                readback.append(str(eng.app.LTStr("col(%d)[L]$" % i)))
            except Exception:
                readback.append(None)
        checked = eng.app.GetWorksheet(book, 0, 0, min(2, rows) - 1, ncols - 1) \
            if rows >= 1 else None
        return {"book": book, "put_ok": bool(ok), "rows": rows, "ncols": ncols,
                "column_names_readback": readback,
                "first_rows_readback": [list(r) for r in (checked or [])][:2]}
    return _run(work)


def op_data_from_file(params):
    src = to_guest_path(params["path"])
    expect_rows = int(params.get("expect_rows", 0))

    def work(eng):
        if not os.path.exists(src):
            raise FileNotFoundError("guest path not found: %s" % src)
        eng.app.Execute("win -t data;")
        book = str(eng.app.LTStr("%H"))
        eng.app.Execute('impasc fname:="%s";' % src)
        # impasc is ASYNC and fills rows incrementally on 2021+/2026: poll
        # until the sheet holds ALL expected rows (a max()>0 check passes
        # too early and downstream plots get truncated/flat curves).
        book_final = str(eng.app.LTStr("%H"))
        ready = False
        deadline = time.time() + 60
        while time.time() < deadline:
            eng.app.Execute("win -a %s; double __nr = wks.maxRows;" % book_final)
            try:
                nrows = int(float(eng.app.LTVar("__nr")))
                if nrows > 0 and (expect_rows <= 0 or nrows >= expect_rows):
                    ready = True
                    break
                if expect_rows <= 0 and nrows > 0:
                    # no expectation given: require row count to be stable
                    time.sleep(1.0)
                    eng.app.Execute("win -a %s; double __nr2 = wks.maxRows;"
                                    % book_final)
                    if int(float(eng.app.LTVar("__nr2"))) == nrows:
                        ready = True
                        break
                    continue
            except Exception:
                pass
            time.sleep(0.8)
        return {"book": book_final, "src": src, "ready": ready,
                "rows_seen": nrows if 'nrows' in dir() else 0,
                "host_path": to_host_path(src)}
    return _run(work)


def op_worksheet_read(params):
    book = params["book"]

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        r1 = params.get("r1", 0); c1 = params.get("c1", 0)
        r2 = params.get("r2", 10 ** 6); c2 = params.get("c2", 10 ** 6)
        data = eng.app.GetWorksheet(book, r1, c1, r2, c2)
        return {"book": book, "rows": len(data) if data else 0,
                "data": [list(r) for r in (data or [])][:5000]}
    return _run(work)


def _curve_color_cmd(color, ws_name=None, ycol=None):
    """Color commands via EXPLICIT dataset names.

    `set %C` only works for the FIRST plot of a page right after plotxy;
    appended plots need `set <bookShort>_<colLetter> -c/-cf color(r,g,b)`.
    -c sets line/symbol color, -cf sets fill (column/bar). Sending both is
    harmless for lines and required for bars.
    """
    rgb = _color_rgb(color)
    if rgb is None:
        return ""
    if not ws_name or not ycol:
        return ""
    ds = "%s_%s" % (ws_name, _col_letter(ycol))
    return (" set {0} -c color({1},{2},{3}); set {0} -cf color({1},{2},{3});"
            .format(ds, rgb[0], rgb[1], rgb[2]))


def op_graph_create(params):
    book = params["book"]
    ycols = params.get("ycols", [2])
    xcol = params.get("xcol", 1)
    ptype = params.get("plot_type", "scatter")
    colors = params.get("colors")              # list per ycol or single spec

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        ws.Activate()
        graphs = []
        code = PLOT_CODES.get(ptype, 201)
        if colors and len(ycols) > 1:
            # SEQUENTIAL plot: one plotxy per curve (first creates the
            # page, the rest append via ogl:=), each colored explicitly.
            # Grouped plotxy masks per-plot `set -c/-cf` styling, so this
            # is the path that honors the caller's colors.
            specs = colors if isinstance(colors, list) else [colors] * len(ycols)
            for i, y in enumerate(ycols):
                if i == 0:
                    eng.app.Execute("plotxy iy:=(%d,%d) plot:=%d;"
                                    % (xcol, y, code))
                    time.sleep(0.6)
                    graphs.append({"graph": str(eng.app.LTStr("%H")),
                                   "plot_code": code, "group": False})
                else:
                    g = graphs[0]["graph"]
                    eng.app.Execute(
                        "plotxy iy:=(%d,%d) plot:=%d ogl:=[%s]1!;"
                        % (xcol, y, code, g))
                    time.sleep(0.6)
                ds = str(eng.app.LTStr("%C"))
                rgb = _color_rgb(specs[i] if i < len(specs) else None)
                if ds and ds not in ("0", "") and rgb:
                    eng.app.Execute("set %s -c color(%d,%d,%d); "
                                    "set %s -cf color(%d,%d,%d);"
                                    % (ds, rgb[0], rgb[1], rgb[2],
                                       ds, rgb[0], rgb[1], rgb[2]))
            if graphs:
                eng.app.Execute("win -a %s;" % graphs[0]["graph"])
        elif len(ycols) > 1:
            # GROUP plot: one plotxy call draws all curves and Origin's
            # built-in color list cycles automatically (the only reliable
            # multi-curve coloring path over COM on 2021+/2026 when no
            # explicit colors are requested).
            pairs = ",".join("(%d,%d)" % (xcol, y) for y in ycols)
            rc = eng.app.Execute("plotxy iy:=((%s)) plot:=%d;" % (pairs, code))
            graphs.append({"graph": str(eng.app.LTStr("%H")),
                           "plot_code": code, "group": True,
                           "rc": bool(rc)})
        else:
            y = ycols[0]
            rc = eng.app.Execute("plotxy iy:=(%d,%d) plot:=%d;"
                                 % (xcol, y, code))
            time.sleep(0.6)   # async: %C/set need the plot to exist
            ds = str(eng.app.LTStr("%C"))
            rgb = _color_rgb(colors[0] if isinstance(colors, list) else colors)
            if ds and ds not in ("0", "") and rgb:
                eng.app.Execute("set %s -c color(%d,%d,%d); "
                                "set %s -cf color(%d,%d,%d);"
                                % (ds, rgb[0], rgb[1], rgb[2],
                                   ds, rgb[0], rgb[1], rgb[2]))
            graphs.append({"graph": str(eng.app.LTStr("%H")),
                           "plot_code": code})
        return {"graphs": graphs, "plot_type_requested": ptype}
    return _run(work)


def op_graph_add_plot(params):
    """Append a curve to an EXISTING graph layer (plotxy ogl:=[page]1!).

    The color is applied in the SAME Execute as the plotxy (`set %C ...`
    right after the append -- dataset-name addressing does not work on this
    Origin build, and %C is only valid immediately after plotxy).
    """
    book = params["book"]
    graph = params["graph"]
    ycol = params["ycol"]
    xcol = params.get("xcol", 1)
    ptype = params.get("plot_type", "scatter")
    color = params.get("color")

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        # ws.Activate() is REQUIRED here: `win -a <shortname>` silently fails
        # on 2021+ for impasc-created books, and plotxy then reads whatever
        # sheet is active -> flat/garbage curves (validated on 2026).
        ws.Activate()
        code = PLOT_CODES.get(ptype, 201)
        rc = eng.app.Execute("plotxy iy:=(%d,%d) plot:=%d ogl:=[%s]1!;"
                             % (xcol, ycol, code, graph))
        time.sleep(0.6)         # plotxy is async: color cmd needs the plot to exist
        ds = str(eng.app.LTStr("%C"))          # ACTIVE dataset name of new plot
        rgb = _color_rgb(color)
        if ds and ds != "0" and rgb:
            eng.app.Execute("set %s -c color(%d,%d,%d); "
                            "set %s -cf color(%d,%d,%d);"
                            % (ds, rgb[0], rgb[1], rgb[2],
                               ds, rgb[0], rgb[1], rgb[2]))
        eng.app.Execute("win -a %s;" % graph)     # keep graph active for legend
        # NOTE: plotxy's Execute rc is UNRELIABLE (False even when the curve
        # is created). Never raise here; the caller verifies visually.
        return {"graph": graph, "append_rc": bool(rc)}
    return _run(work)


def op_graph_merge(params):
    """Merge all current graph pages into one page (rows x cols)."""
    rows = params.get("rows", 1)
    cols = params.get("cols", 2)

    def work(eng):
        rc = eng.app.Execute("merge_graph rows:=%d cols:=%d;" % (rows, cols))
        return {"merge_rc": bool(rc), "merged_page": str(eng.app.LTStr("%H"))}
    return _run(work)


def op_placeholder_panel(params):
    """Create a BLANK placeholder panel (for VESTA structures, snapshots,
    migration paths -- anything Origin cannot draw). User requirement: the
    placeholder is intentionally empty; label it later in the composite if
    needed. Also removes the legend box if present."""
    label = params.get("label", "")     # kept for API compatibility, unused

    def work(eng):
        eng.app.Execute("win -t plot;")
        gname = str(eng.app.LTStr("%H"))
        rc_legend = eng.app.Execute("label -r legend;")
        return {"graph": gname, "label_removed": bool(rc_legend)}
    return _run(work)


def op_page_delete(params):
    """Destroy graph/workbook pages by name (keeps project tidy before merges)."""
    names = params.get("names", [])

    def work(eng):
        results = {}
        for n in names:
            try:
                ok = eng.app.Execute('win -c %s;' % n)
            except Exception:
                ok = False
            results[n] = bool(ok)
        return {"deleted": results}
    return _run(work)


def op_graph_style(params):
    graph = params.get("graph")
    cmds = []
    read_plan = []

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        applied, readback = [], {}
        if "x_title" in params:
            eng.app.Execute('xb.text$ = "%s";' % params["x_title"].replace('"', ""))
            applied.append("xb.text$")
            read_plan.append(("xb.text$", "str"))
        if "y_title" in params:
            eng.app.Execute('yl.text$ = "%s";' % params["y_title"].replace('"', ""))
            applied.append("yl.text$")
            read_plan.append(("yl.text$", "str"))
        if "x_from" in params:
            eng.app.Execute("layer.x.from = %s;" % params["x_from"])
            eng.app.Execute("layer.x.rescale = 0;")
            applied.append("layer.x.from")
            read_plan.append(("layer.x.from", "num"))
        if "x_to" in params:
            eng.app.Execute("layer.x.to = %s;" % params["x_to"])
            applied.append("layer.x.to")
            read_plan.append(("layer.x.to", "num"))
        if "y_from" in params:
            eng.app.Execute("layer.y.from = %s;" % params["y_from"])
            eng.app.Execute("layer.y.rescale = 0;")
            applied.append("layer.y.from")
            read_plan.append(("layer.y.from", "num"))
        if "y_to" in params:
            eng.app.Execute("layer.y.to = %s;" % params["y_to"])
            applied.append("layer.y.to")
            read_plan.append(("layer.y.to", "num"))
        if "legend_text" in params:
            eng.app.Execute('legend.text$ = "%s";' %
                            params["legend_text"].replace('"', ""))
            applied.append("legend.text$")
            read_plan.append(("legend.text$", "str"))
        for var, kind in read_plan:
            try:
                val = eng.app.LTStr(var) if kind == "str" else eng.app.LTVar(var)
                readback[var] = str(val)
            except Exception as e:
                readback[var] = "readback err: %s" % str(e)[:60]
        return {"applied": applied, "readback": readback,
                "graph": str(eng.app.LTStr("%H"))}
    return _run(work)


def op_graph_export(params):
    graph = params.get("graph")
    fmt = params.get("fmt", "png").lower()
    out_dir = to_guest_path(params.get("dir", EXPORT_BASE))
    ensure_dir(out_dir)
    if not out_dir.endswith(("\\", "/")):
        out_dir += "\\"

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        gname = str(eng.app.LTStr("%H"))
        # filename is <PageName>.<ext>
        ext = {"png": ".png", "pdf": ".pdf", "tif": ".tif", "jpg": ".jpg",
               "emf": ".emf"}.get(fmt, "." + fmt)
        guest_file = os.path.join(out_dir.rstrip("\\"), gname + ext)
        # pre-delete: expGraph pops a modal "File Exists?" otherwise
        try:
            if os.path.exists(guest_file):
                os.remove(guest_file)
        except Exception:
            pass
        rc = eng.app.Execute('expGraph type:=%s path:="%s";' % (fmt, out_dir))
        size = 0
        for _ in range(15):
            try:
                size = os.path.getsize(guest_file)
            except Exception:
                size = 0
            if size > 8:
                break
            time.sleep(1)
        out = {"graph": gname, "exp_ok": bool(rc) and size > 8,
               "guest_file": guest_file, "host_file": to_host_path(guest_file),
               "size": size}
        if fmt == "png" and size > 8 and size < 8 * 1024 * 1024:
            with open(guest_file, "rb") as f:
                out["png_base64"] = base64.b64encode(f.read()).decode("ascii")
        return out
    return _run(work)


def op_graph_inspect(params):
    graph = params.get("graph")

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        gname = str(eng.app.LTStr("%H"))
        res = {"graph": gname}
        for var in ("layer.x.from", "layer.x.to", "layer.y.from", "layer.y.to"):
            try:
                res[var] = eng.app.LTVar(var)
            except Exception:
                res[var] = None
        for var in ("xb.text$", "yl.text$", "legend.text$"):
            try:
                res[var] = eng.app.LTStr(var)
            except Exception:
                res[var] = None
        return res
    return _run(work)


def op_project_inventory(params):
    """Enumerate workbooks and graph pages of the current project.

    Books: doc -e W loop (%H DOES update for W loops on this Origin build).
    Graphs: the doc -e G loop freezes %H/page.name$ on Origin 2018 (probed),
    so we scan FindGraphLayer("GraphN") for N=1..max_scan instead.
    """

    def work(eng):
        res = {}
        eng.app.Execute('string __inv$ = "";')
        eng.app.Execute('doc -e W { __inv$ = "%(__inv$)%H|"; }')
        try:
            raw = str(eng.app.LTStr("__inv$"))
        except Exception:
            raw = ""
        res["books"] = [x for x in raw.split("|") if x]
        graphs = []
        max_scan = int(params.get("max_scan", 80))
        for i in range(1, max_scan + 1):
            try:
                # NOTE: page numbering is NOT contiguous when pages live in
                # folders (e.g. Graph7 under /Folder1/), so never break early.
                if eng.app.FindGraphLayer("Graph%d" % i) is not None:
                    graphs.append("Graph%d" % i)
            except Exception:
                continue
        res["graphs"] = graphs
        res["active_window"] = str(eng.app.LTStr("%H"))
        return res
    return _run(work)


def op_graph_export_all(params):
    """Export every graph page of the current project as PNG into out_dir."""
    out_dir = to_guest_path(params.get("dir", EXPORT_BASE))
    ensure_dir(out_dir)
    fmt = params.get("fmt", "png").lower()
    inv = op_project_inventory({"max_scan": 80}).get("data", {})
    graphs = inv.get("graphs", [])
    exported = []

    def work(eng):
        for g in graphs:
            eng.app.Execute("win -a %s;" % g)
            ext = ".png" if fmt == "png" else "." + fmt
            f = os.path.join(out_dir.rstrip("\\"), g + ext)
            try:                    # pre-delete to avoid "File Exists?" modal
                if os.path.exists(f):
                    os.remove(f)
            except Exception:
                pass
            rc = eng.app.Execute('expGraph type:=%s path:="%s";' % (fmt, out_dir))
            ok = os.path.exists(f) and os.path.getsize(f) > 8
            exported.append({"graph": g, "ok": bool(rc) and ok, "file": f})
        return {"exported": exported}
    res = _run(work, timeout=max(120, 30 * len(graphs)))
    if res.get("ok"):
        for e in res["data"]["exported"]:
            e["host_file"] = to_host_path(e["file"])
            e["size"] = os.path.getsize(e["file"]) if os.path.exists(e["file"]) else 0
        res["data"]["inventory_graphs"] = graphs
    return res


def op_matrix_load(params):
    """Create a new matrix window, fill it via COM PutMatrix and plot a
    contour (Origin's native matrix->contour path)."""
    data = params["data"]                       # 2-D numeric array
    name = params.get("name", "esp")

    def work(eng):
        eng.app.Execute("win -tm;")
        mobj = str(eng.app.LTStr("%C"))          # active matrix object name
        if not mobj:
            mobj = "MatY"
        ok = eng.app.PutMatrix(mobj, data)
        time.sleep(0.4)
        rc = eng.app.Execute("plot_contour;")
        gname = str(eng.app.LTStr("%H"))
        return {"matrix_object": mobj, "put_ok": bool(ok),
                "contour_rc": bool(rc), "page": gname}
    return _run(work)


def op_labtalk(params):
    script = params["script"]
    read = params.get("read", {})          # {var: "num"|"str"}
    readback = {}

    def work(eng):
        rc = eng.app.Execute(script)
        for var, kind in read.items():
            try:
                readback[var] = (eng.app.LTVar(var) if kind == "num"
                                 else eng.app.LTStr(var))
            except Exception as e:
                readback[var] = "readback err: %s" % str(e)[:60]
        return {"exec_rc": bool(rc), "readback": readback,
                "active_window": str(eng.app.LTStr("%H"))}
    return _run(work)


OPS = {
    "health": op_health,
    "status": op_status,
    "project_new": op_project_new,
    "project_open": op_project_open,
    "project_save": op_project_save,
    "project_inventory": op_project_inventory,
    "graph_export_all": op_graph_export_all,
    "matrix_load": op_matrix_load,
    "graph_add_plot": op_graph_add_plot,
    "graph_merge": op_graph_merge,
    "placeholder_panel": op_placeholder_panel,
    "page_delete": op_page_delete,
    "data_load": op_data_load,
    "data_from_file": op_data_from_file,
    "worksheet_read": op_worksheet_read,
    "graph_create": op_graph_create,
    "graph_style": op_graph_style,
    "graph_export": op_graph_export,
    "graph_inspect": op_graph_inspect,
    "labtalk": op_labtalk,
}


def _run(work, timeout=300):
    """Run COM work on the dedicated worker thread; recover from a dead COM link."""
    t0 = time.time()
    for attempt in (1, 2):
        try:
            data = ENGINE.call(work, timeout=timeout)
            return {"ok": True, "elapsed_s": round(time.time() - t0, 2),
                    "data": data}
        except Exception as e:
            msg = "%s: %s" % (type(e).__name__, str(e)[:300])
            STATE["last_error"] = msg
            low = str(e).lower()
            stale = any(s in low for s in (
                "not connected to server", "co_e_objnotconnected",
                "rpc server is unavailable", "server execution failed",
                "call was rejected by callee"))
            if stale and attempt == 1:
                ENGINE.app = None      # force reconnect on retry
                continue
            return {"ok": False, "elapsed_s": round(time.time() - t0, 2),
                    "error": "%s: %s" % (type(e).__name__, str(e)[:400]),
                    "tb": traceback.format_exc()[-800:],
                    "dialogs_recent": STATE["dialogs_seen"][-5:]}


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _authed(self):
        tok = STATE["token"]
        if not tok:
            return True
        hdr = self.headers.get("Authorization", "")
        return hmac.compare_digest(hdr, "Bearer " + tok)

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if urllib.parse.urlparse(self.path).path == "/health":
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            try:
                return self._send(200, {"status": "ok", **op_health({})})
            except Exception as e:
                return self._send(200, {"status": "degraded",
                                        "error": str(e)[:200]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/cmd":
            return self._send(404, {"error": "not found"})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            op = req.get("op")
            params = req.get("params", {})
            if op not in OPS:
                return self._send(400, {"error": "unknown op: %s" % op,
                                        "ops": sorted(OPS)})
            result = OPS[op](params)
            return self._send(200, result)
        except Exception as e:
            return self._send(500, {"error": "%s: %s" % (type(e).__name__,
                                                         str(e)[:300])})


def load_token():
    tok = os.environ.get("ORIGIN_API_TOKEN")
    if tok:
        return tok
    try:
        with open(TOKEN_FILE) as f:
            tok = f.read().strip()
        if tok:
            return tok
    except Exception:
        pass
    return None


def main():
    if not ORIGIN_EXE:
        print("[origin_api] ERROR: no Origin installation found under the "
              "OriginLab install root. Install Origin 2021+ or set "
              "ORIGIN_EXE / ORIGIN_INSTALL_ROOT.", flush=True)
        sys.exit(2)
    STATE["token"] = load_token()
    ensure_dir(EXPORT_BASE)
    ensure_dir(WORK_DIR)
    _start_watchdog()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("[origin_api] listening on 0.0.0.0:%d token=%s" %
          (PORT, "set" if STATE["token"] else "NONE"), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
