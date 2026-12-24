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

# Plot type IDs (OriginLab "Plot Type IDs" table, verified live on 2026:
# 219 renders real binned histograms, 210 the native waterfall, 208/209 are
# NOT histogram/waterfall -- 208 is the XYAM vector plot).
PLOT_CODES = {"line": 200, "scatter": 201, "linesym": 202, "column": 203,
              "area": 204, "box": 206, "waterfall": 210, "bar": 215,
              "stackarea": 214, "stackbar": 216, "histogram": 219}

# Nonlinear fitting via Origin's NLF engine. VERIFIED on Origin 2026:
# `nlbegin` SILENTLY NO-OPS unless `nltree:=<name>` is given, results come
# from the tree (the `nlr.*` object of older builds does not exist), and
# everything is wiped by `nlend` -- read results BEFORE nlend.
# Parameter names are the canonical FDF names (FitFunc/*.FDF `Names=`).
FIT_FUNCTIONS = {
    "gauss": ("y0", "xc", "w", "A"),            # AREA form: w=2*sigma, A=area
    "lorentz": ("y0", "xc", "w", "A"),          # AREA form: w=HWHM*2, A=area
    "voigt": ("y0", "xc", "A", "wG", "wL"),     # Gaussian/Lorentzian FWHMs
    "lognormal": ("y0", "xc", "w", "A"),
    "sine": ("y0", "xc", "w", "A"),
    "expdec1": ("y0", "A1", "t1"),              # y0 + A1*exp(-x/t1)
    "expdec2": ("y0", "A1", "t1", "A2", "t2"),
    "expgrow1": ("y0", "x0", "A1", "t1"),
    "boltzmann": ("A1", "A2", "x0", "dx"),      # sigmoid (V-J / S-curves)
    "logistic": ("A1", "A2", "x0", "p"),
    "hill": ("Vmax", "k", "n"),
    "allometric1": ("a", "b"),                  # Freundlich isotherm y=a*x^b
}

# `set <ds> -k <code>` symbol shapes -- every code verified on 2026 by
# pixel forensics of exported PNGs (0 renders nothing).
SYMBOL_SHAPE_CODES = {"none": 0, "square": 1, "circle": 2, "triangle_up": 3,
                      "triangle_down": 4, "diamond": 5, "plus": 6,
                      "multiply": 7}
SYMBOL_AUTO_ORDER = ("circle", "square", "triangle_up", "triangle_down",
                     "diamond", "plus", "multiply")

# `layer.x.ticks` tick direction -- 1/2/3 verified via export forensics
# (stub ink above vs below the frame line); readback confirmed int storage.
TICK_DIR_CODES = {"in": 1, "out": 2, "both": 3}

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


def _dataset_name(ws, ycol):
    """Dataset name as Origin writes it in a plot: <bookShortName>_<colLetter>."""
    try:
        name = str(ws.Name) if ws is not None else ""
        return "%s_%s" % (name, _col_letter(int(ycol))) if name else ""
    except Exception:
        return ""


def _plot_names(eng, max_plots=300):
    """Actual dataplot dataset names of the active layer (layer.plotN.name$).

    This is the ONLY authoritative name map: `Worksheet.Name` does not always
    match the short name used in plots, and a wrong name makes `set -c/-w`
    fail silently (root cause of uncoloured appended curves).
    """
    names = []
    for pi in range(1, max_plots + 1):
        try:
            nm = str(eng.app.LTStr("layer.plot%d.name$" % pi))
        except Exception:
            break
        if not nm or nm in ("0", "None", "--"):
            break
        names.append(nm)
    return names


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
        # A POSIX path outside the shared home is NOT reachable from the VM;
        # silently converting it produced "export succeeded but no host_file".
        raise ValueError(
            "path %r is not shared with the VM; only /Users/%s (or a guest "
            "path such as C:\\OriginExport) is writable" % (p, HOME_USER))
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


def _origin_family_pids(force=False):
    """PIDs of all Origin-family processes (cached, TTL 3 s).

    NOTE: tasklist may report the image as the 8.3 short name (ORIGIN~1.EXE)
    depending on how the process was started, so match loose prefixes.
    """
    now = time.time()
    if not force and now - _pids_cache["t"] < _PIDS_TTL:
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


def kill_origin_family(timeout_s=25):
    """Kill every Origin-family process and WAIT for real exit.

    taskkill returns SUCCESS while the process is still tearing down (COM
    cleanup takes seconds); relaunching before actual exit stacks Origin
    instances (3 concurrent Origin64.exe observed 2026-12-03), so poll the
    process table until it is genuinely empty. Returns True only when the
    table is really empty (False on timeout with processes still alive)."""
    subprocess.run(["taskkill", "/F", "/IM", "Origin95_64.exe"],
                   capture_output=True)
    subprocess.run(["taskkill", "/F", "/IM", "Origin64.exe"],
                   capture_output=True)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        pids = _origin_family_pids(force=True)
        if not pids:
            return True
        for pid in pids:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True)
        time.sleep(1.5)
    return False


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


def _norm_token(s):
    """Normalize a file/window name for matching: alnum only, lowercased."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _origin_window_titles():
    """Titles of all visible top-level windows of Origin-family processes.
    The MDI frame title contains the open project's file name once loaded.
    Force-refreshes the PID cache: the caller just restarted Origin, and a
    stale cache (old PID set) would filter away the NEW process's windows."""
    import win32gui
    import win32process
    pids = _origin_family_pids(force=True)
    titles = []

    def cb(h, _):
        try:
            _, pid = win32process.GetWindowThreadProcessId(h)
            if pid in pids and win32gui.IsWindowVisible(h):
                t = win32gui.GetWindowText(h)
                if t:
                    titles.append(t)
        except Exception:
            pass
    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        pass
    return titles


def _basename_any(p):
    """Basename that works for BOTH separators on any OS (host unit tests
    run on POSIX where os.path.basename keeps 'C:\\dir\\name' intact)."""
    return os.path.basename((p or "").replace("\\", "/"))


def _open_matches(path, inv, local_path=None):
    """Verify the requested project really opened. Origin's session restore
    can swap in a DIFFERENT file after our argv launch (observed: asked
    fig5a_easy, got fig5a_intermediate), so the result is checked against
    the file stem: any workbook short name, or the MDI frame title.
    The launcher opens a timestamped LOCAL COPY (local_path), so the frame
    title carries THAT name ("alpha_004045.opju - C:\\OriginProjects\\ -");
    match it as well as the original. Title matching compares
    '-'-separated title SEGMENTS by equality/suffix -- a bare substring
    check would "verify" fig5a against a fig5a_easy window."""
    stem = _norm_token(os.path.splitext(_basename_any(path))[0])
    if not stem:
        return False, "empty stem"
    fnames = {_norm_token(_basename_any(path))}   # stem + extension(s)
    if local_path:
        fnames.add(_norm_token(_basename_any(local_path)))
    for b in inv.get("books", []):
        if _norm_token(b) == stem:
            return True, "book:%s" % b
    titles = _origin_window_titles()
    seg_norms = []
    for t in titles:
        for seg in re.split(r"[-\u2013\u2014]", t):
            norm = _norm_token(seg)
            if norm:
                seg_norms.append(norm)
            if norm and (norm in fnames or norm == stem
                         or any(norm.endswith(f) for f in fnames)):
                return True, "title:%s" % t[:60]
    return False, ("no workbook/title matches stem '%s' (fnames=%r, "
                   "books=%r, seg_norms=%r)"
                   % (stem, sorted(fnames), (inv.get("books") or [])[:5],
                      seg_norms[:8]))


def _wait_active(timeout_s):
    """Poll COM until %H is non-empty (Origin started and a window exists)."""
    def w_active(eng):
        return str(eng.app.LTStr("%H"))
    deadline = time.time() + timeout_s
    active = ""
    while time.time() < deadline:
        time.sleep(3)
        try:
            active = ENGINE.call(w_active, timeout=20)
            if active:
                break
        except Exception:
            continue
    return active


def _open_project_blocking(path, progress=lambda stage: None):
    """Kill Origin, relaunch it with `path` as argv, and VERIFY the open.
    Retries up to 3 times: session restore may win the startup race and
    leave a different project open; verification catches it and reopens.
    NOTE: restarts Origin -- unsaved work in the running instance is lost.
    """
    import shutil
    last_reason = ""
    for attempt in (1, 2, 3):
        progress("attempt%d_killing" % attempt)
        kill_origin_family()   # both image names + 8.3 short-name stragglers
        time.sleep(3)
        ENGINE.app = None      # cached COM object is now dead
        os.makedirs(ORIGIN_PROJECTS, exist_ok=True)
        # unique name: a previous Origin may still hold the old copy locked
        stem, ext = os.path.splitext(os.path.basename(path))
        local_path = os.path.join(
            ORIGIN_PROJECTS, "%s_%s%s" % (stem, time.strftime("%H%M%S"),
                                          ext or ".opju"))
        shutil.copyfile(path, local_path)
        ENGINE.allow_autolaunch = False   # bare Popen in ensure() would race
        try:
            progress("attempt%d_launching" % attempt)
            # Launch 1: Origin starts; a session-restore may replace the arg
            # project shortly after startup (observed on this build).
            subprocess.Popen([ORIGIN_EXE, local_path])
            active = _wait_active(75)
            progress("attempt%d_forwarding" % attempt)
            if active:
                # Launch 2: forward the file to the now-running instance.
                # Session restore only runs at startup, so this open STICKS.
                subprocess.Popen([ORIGIN_EXE, local_path])
                active = _wait_active(30) or active
            progress("attempt%d_verifying" % attempt)
            # the frame title and MDI children can lag the COM %H by several
            # seconds after startup: poll the match a few times before
            # declaring this attempt failed
            data = {}
            for _vt in range(4):
                inv = op_project_inventory({})
                data = inv.get("data", inv)
                ok, why = _open_matches(path, data, local_path)
                last_reason = why
                if ok:
                    break
                time.sleep(5)
            if ok:
                return {"active_window": active, "source": path,
                        "local_path": local_path, "verified": True,
                        "verify_by": why, "attempt": attempt,
                        "inventory": data}
        finally:
            ENGINE.allow_autolaunch = True
    inv = op_project_inventory({})
    return {"active_window": "", "source": path, "verified": False,
            "verify_fail_reason": last_reason,
            "inventory": inv.get("data", inv)}


_OPEN_JOB = {"lock": threading.Lock(), "state": None}


def op_project_open(params):
    """Blocking open + verify (used by scripts with long HTTP timeouts).
    NOTE: returns the standard {"ok", "data"} envelope even though it does
    not run via _run (the blocking open manages its own ENGINE access)."""
    path = to_guest_path(params["path"])
    if not os.path.exists(path):
        raise FileNotFoundError("guest path not found: %s" % path)
    t0 = time.time()
    res = _open_project_blocking(path)
    return {"ok": True, "elapsed_s": round(time.time() - t0, 2),
            "data": res}


def op_project_open_begin(params):
    """Kick off project_open in a background thread; poll via
    project_open_status. Idempotent for the same in-flight path.
    The worker threads capture their OWN job dict and only write to it while
    it is still the current slot -- a second begin for a different path
    replaces the slot, and the stale thread's completion must not pollute
    the new job's poll results."""
    path = to_guest_path(params["path"])
    if not os.path.exists(path):
        raise FileNotFoundError("guest path not found: %s" % path)
    with _OPEN_JOB["lock"]:
        st = _OPEN_JOB["state"]
        if (st and st.get("path") == path
                and st.get("stage") not in ("done", "failed")):
            return {"ok": True, "data": {"status": "already_running",
                                         "stage": st.get("stage"),
                                         "started_at": st.get("started_at")}}
        job = {"path": path, "stage": "queued",
               "started_at": time.strftime("%H:%M:%S")}
        _OPEN_JOB["state"] = job

    def progress(stage):
        with _OPEN_JOB["lock"]:
            if _OPEN_JOB["state"] is job:
                job["stage"] = stage

    def run():
        try:
            res = _open_project_blocking(path, progress)
            with _OPEN_JOB["lock"]:
                if _OPEN_JOB["state"] is job:
                    job.update(
                        {"stage": "done" if res.get("verified") else "failed",
                         "result": res})
        except Exception as e:   # noqa: BLE001
            with _OPEN_JOB["lock"]:
                if _OPEN_JOB["state"] is job:
                    job.update({"stage": "failed", "error": str(e)[:300]})
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "data": {"status": "started", "path": path}}


def op_project_open_status(params):
    with _OPEN_JOB["lock"]:
        st = dict(_OPEN_JOB["state"]) if _OPEN_JOB["state"] else None
    if not st:
        return {"ok": True, "data": {"status": "idle"}}
    out = {"status": st.get("stage"), "path": st.get("path"),
           "started_at": st.get("started_at")}
    if st.get("stage") in ("done", "failed"):
        out["result"] = st.get("result")
        out["error"] = st.get("error")
    return {"ok": True, "data": out}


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


def _validate_csv(src):
    """Pre-import sanity check. Ragged rows import as misaligned columns and
    mixed text/numeric Y columns import as (mostly text) -> flat/blank plots
    -- the silent fig1e failure of 2026-12-03 (staging CSV had rows of 3-5
    fields under a 2-column header). Returns (errors, warnings, stats)."""
    import csv as _csv
    import io as _io
    errors, warnings = [], []
    arities = {}       # {n_fields: n_rows}
    col_num, col_text = {}, {}
    with open(src, "r", encoding="utf-8-sig", errors="replace",
              newline="") as f:
        lines = f.readlines()
    # strip comment lines (impasc tolerates them; validation should too)
    lines = [ln for ln in lines if not ln.lstrip().startswith("#")]
    n_phys = sum(1 for ln in lines if ln.strip())   # physical data lines
    sample = "".join(lines[:200])
    # whitespace-separated .dat files (the common MD/XRD flavor) must be
    # parsed as such: a comma-dialect read collapses every row to one
    # field and can false-positive the ragged check (Mn_interface_distance
    # 2026-12-03). Only use a CSV dialect when a real delimiter exists.
    if any(d in sample for d in ",;\t"):
        try:
            dialect = _csv.Sniffer().sniff(sample, delimiters=",;\t")
        except Exception:
            dialect = _csv.excel
        # csv.reader over the WHOLE text (not per line): RFC4180 allows
        # quoted fields with embedded newlines, and a per-line reader would
        # split those records into fake rows -> false "ragged" rejection.
        rows_iter = _csv.reader(_io.StringIO("".join(lines)), dialect)
        dialect_mode = True
    else:
        rows_iter = (ln.split() for ln in lines)
        dialect_mode = False
    recs = []
    for row in rows_iter:
        if not any(str(v).strip() for v in row if v is not None):
            continue
        recs.append(row)
        if len(recs) >= 500000:
            break
    n_recs = len(recs)
    # header heuristic: a first record containing ANY text cell is a header
    # row; counting it would false-positive "mixed text/numeric" on every
    # titled numeric CSV. Data records start after it.
    data_start = 0
    if recs:
        def _isnum(v):
            try:
                float(v)
                return True
            except ValueError:
                return False
        first = [str(v or "").strip() for v in recs[0]]
        if any(v and not _isnum(v) for v in first):
            data_start = 1
    for row in recs[data_start:]:
        n = len(row)
        arities[n] = arities.get(n, 0) + 1
        for i, v in enumerate(row):
            v = (v or "").strip()
            if not v:
                continue
            try:
                float(v)
                col_num[i] = col_num.get(i, 0) + 1
            except ValueError:
                col_text[i] = col_text.get(i, 0) + 1
    if len(arities) > 1:
        errors.append("ragged rows (fields per row: %s)"
                      % json.dumps(arities))
    mixed = []
    for i in sorted(set(col_num) | set(col_text)):
        n_num, n_txt = col_num.get(i, 0), col_text.get(i, 0)
        if n_num and n_txt:
            mixed.append("col%d: %d num / %d text" % (i + 1, n_num, n_txt))
    if mixed:
        warnings.append(
            "mixed text/numeric columns (import as text -> flat plots): %s"
            % "; ".join(mixed))
    if dialect_mode and n_recs < n_phys:
        # RFC4180-correct input that Origin's impasc CANNOT import: it
        # terminates records at the first physical line (verified 2026-12-04:
        # a quoted "a\nb" note field truncated the import to 1 row).
        warnings.append(
            "quoted fields contain newlines (RFC4180); Origin's impasc "
            "truncates such records at the physical line -- re-export with "
            "one record per line (%d records vs %d physical lines)"
            % (n_recs, n_phys))
    return errors, warnings, {"rows_scanned": n_recs, "arities": arities}


def op_data_from_file(params):
    src = to_guest_path(params["path"])
    expect_rows = int(params.get("expect_rows", 0))
    validate = bool(params.get("validate", True))

    def work(eng):
        if not os.path.exists(src):
            raise FileNotFoundError("guest path not found: %s" % src)
        errors, warnings, stats = _validate_csv(src) if validate else \
            ([], [], {"rows_scanned": None})
        if errors:
            raise ValueError(
                "CSV pre-import validation FAILED (fix the file, or pass "
                "validate=false to force): %s | stats=%s"
                % ("; ".join(errors), json.dumps(stats)))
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
                "validation": {"warnings": warnings, **stats},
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


def op_worksheet_stats(params):
    """Column-level stats (n, numeric vs text, min/max/mean) computed in
    pure Python over COM GetWorksheet. Deliberately NOT LabTalk `stat`:
    stat traverses sheet/plot internals and hard-crashes Origin on damaged
    projects (2026-12-03, the blank fig5a opju files); GetWorksheet is a
    safe cell copy."""
    book = params["book"]

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        max_rows = int(params.get("max_rows", 200000))
        data = eng.app.GetWorksheet(book, 0, 0, max_rows - 1, 10 ** 6)
        if not data:
            return {"book": book, "rows": 0, "ncols": 0, "columns": []}
        ncols = max(len(r) for r in data)
        cols = [{"col": i + 1, "n": 0, "n_numeric": 0, "n_text": 0,
                 "min": None, "max": None, "sum": 0.0} for i in range(ncols)]
        for r in data:
            for i, v in enumerate(r):
                c = cols[i]
                if v is None or v == "":
                    continue
                c["n"] += 1
                if isinstance(v, (int, float)):
                    fv = float(v)
                    c["n_numeric"] += 1
                    c["sum"] += fv
                    if c["min"] is None or fv < c["min"]:
                        c["min"] = fv
                    if c["max"] is None or fv > c["max"]:
                        c["max"] = fv
                else:
                    c["n_text"] += 1
        for c in cols:
            total = c.pop("sum")
            c["mean"] = (round(total / c["n_numeric"], 6)
                         if c["n_numeric"] else None)
        return {"book": book, "rows": len(data), "ncols": ncols,
                "columns": cols}
    return _run(work)


def _active_layer_nplots(eng, cap=300):
    """Number of dataplots in the ACTIVE layer, via the `layer.plotN.name$`
    readback (verified safe even on damaged pages; do NOT read row-range or
    linewidth properties -- those crash Origin on damaged projects)."""
    n = 0
    for pi in range(1, cap + 1):
        try:
            nm = str(eng.app.LTStr("layer.plot%d.name$" % pi))
        except Exception:
            break
        if not nm or nm in ("0", "None", "--"):
            break
        n = pi
    return n


# `set <dataset> -w` does NOT take points: it takes Origin's internal line
# width units. Re-calibrated on Origin 2026 (2026-12-22) by reading back
# `layer.plotN.line.width` (points) and measuring the exported PDF stroke
# width (PyMuPDF) as a function of the value passed to -w on line plots:
#     w = 400 -> 0.8 pt (PDF stroke 0.72 pt)
#     w = 700 -> 1.4 pt (PDF stroke 1.44 pt)
#     w = 800 -> 1.6 pt (PDF stroke 1.68 pt)
# i.e. line width (pt) = w / 500 exactly.  The previous calibration
# (w = 118.8 * pt - 18.8) produced a hairline (PDF stroke 0.0 pt) for a
# requested 1.4 pt line and 0.48 pt for a requested 2 pt line.
_WIDTH_UNITS_PER_PT = 500.0


def _width_native(pt):
    """Convert a line width in POINTS to the value `set -w` expects."""
    try:
        pt = float(pt)
    except (TypeError, ValueError):
        return None
    if pt <= 0:
        return None
    return max(1, int(round(_WIDTH_UNITS_PER_PT * pt)))


def _style_dataset(eng, ds, rgb, width):
    """Apply line/symbol color + fill + data width to ONE dataset via
    explicit `set <book>_<col>` commands (persists with the project, unlike
    live-only `layer.plotN.*` styling). Returns the commands actually sent;
    empty list when there is nothing to apply."""
    if not ds or ds in ("0", ""):
        return []
    cmds = []
    if rgb:
        cmds.append("set %s -c color(%d,%d,%d); "
                    "set %s -cf color(%d,%d,%d);"
                    % (ds, rgb[0], rgb[1], rgb[2],
                       ds, rgb[0], rgb[1], rgb[2]))
    native = _width_native(width)
    if native:
        cmds.append("set %s -w %d;" % (ds, native))
    for c in cmds:
        eng.app.Execute(c)
    return cmds


def _resolve_symbol_shape(spec, index=0):
    """symbol_shape spec -> int code for `set -k`.

    Accepts a shape name, an int code (0-7), or "auto" which rotates the
    distinct-shape order by curve index (colorblind/print-friendly: curves
    stay distinguishable when color fails). None means leave untouched.
    """
    if spec is None:
        return None
    if spec == "auto":
        spec = SYMBOL_AUTO_ORDER[index % len(SYMBOL_AUTO_ORDER)]
    if isinstance(spec, bool):
        raise ValueError("symbol_shape must be a name, code or 'auto'")
    if isinstance(spec, int):
        if spec not in range(8):
            raise ValueError("symbol_shape code %d out of range 0-7" % spec)
        return spec
    spec = str(spec).lower()
    if spec in SYMBOL_SHAPE_CODES:
        return SYMBOL_SHAPE_CODES[spec]
    raise ValueError("unknown symbol_shape %r; use one of %s or 'auto'"
                     % (spec, ", ".join(SYMBOL_SHAPE_CODES)))


def _apply_symbol_style(eng, ds, code, size_pt):
    """Apply `set <ds> -k/-z` symbol shape/size to ONE dataset.

    There is NO readback for symbol shape/size on 2026 (layer.plotN.* and
    COM DataPlot both dead -- the COM layer cannot even attach outside the
    interactive session); the sent commands are returned for the caller to
    verify visually on the next export."""
    if not ds or ds in ("0", ""):
        return []
    cmds = []
    if code is not None:
        cmds.append("set %s -k %d;" % (ds, code))
    if size_pt:
        cmds.append("set %s -z %g;" % (ds, float(size_pt)))
    for c in cmds:
        eng.app.Execute(c)
    return cmds


def op_graph_plots(params):
    """List the dataplots of a graph page's ACTIVE layer via the
    `layer.plotN.name$` readback (verified safe even on damaged pages;
    do NOT read row-range/linewidth properties here -- they crash Origin
    on damaged projects). Build scripts assert on plot count before save."""
    graph = params.get("graph")

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        gname = str(eng.app.LTStr("%H"))
        max_plots = int(params.get("max_plots", 300))
        with_color = bool(params.get("with_color", False))
        plots = []
        for pi in range(1, max_plots + 1):
            try:
                nm = str(eng.app.LTStr("layer.plot%d.name$" % pi))
            except Exception:
                break
            if not nm or nm in ("0", "None", "--"):
                break
            entry = {"index": pi, "name": nm}
            if with_color:
                try:
                    entry["color"] = eng.app.LTVar(
                        "layer.plot%d.color" % pi)
                except Exception:
                    pass
            plots.append(entry)
        nlayers = None
        try:
            eng.app.Execute("double __gpN = page.nlayers;")
            nlayers = int(float(eng.app.LTVar("__gpN")))
        except Exception:
            pass
        return {"graph": gname, "nlayers": nlayers, "nplots": len(plots),
                "plots": plots}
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


def _read_active_dataset(eng, tries=4, wait=0.8):
    """Dataset short name (%C) of the most recent plotxy. The readback lags
    the async plotxy by up to a few seconds, so poll; returns "" if never
    seen (callers must treat styling as optional)."""
    for _ in range(max(1, tries)):
        time.sleep(wait)
        try:
            ds = str(eng.app.LTStr("%C"))
        except Exception:
            ds = ""
        if ds and ds not in ("0", ""):
            return ds
    return ""


def _set_four_sided_frame(eng):
    """Draw all four axis lines and verify by readback.

    `layer.box = 1` is the documented switch, but on the deployed Origin 2026
    build its readback is unreliable (returns 0 / garbage even when the frame
    is drawn, and it is a NO-OP on freshly created pages in some sessions).
    The per-axis "show opposite" flags ARE reliable and mean exactly the same
    thing, so set both and verify those.
    """
    eng.app.Execute("layer.box = 1;")
    eng.app.Execute("layer.x.opposite = 1; layer.y.opposite = 1;")
    try:
        ox = float(eng.app.LTVar("layer.x.opposite"))
        oy = float(eng.app.LTVar("layer.y.opposite"))
    except Exception as exc:
        raise RuntimeError("cannot read back the opposite-axis flags for the "
                           "four-sided frame") from exc
    if ox != 1 or oy != 1:
        raise RuntimeError("four-sided frame not applied: opposite axes = %r/%r"
                           % (ox, oy))
    return int(ox and oy)


def _graph_layer_geometry(eng, max_layers=80):
    """Read back layer rectangles on the active graph page.

    Origin exposes layer geometry as ``layer.left/top/width/height``. Values
    are returned in Origin's page units; the merge command requests millimetres
    via ``spaceunit:="mm"``. The caller verifies separation, not a guessed unit
    conversion.
    """
    layers = {}
    for index in range(1, max_layers + 1):
        name = "Graph%d" % index
        try:
            if eng.app.FindGraphLayer(name) is None:
                continue
            values = {}
            for prop in ("left", "top", "width", "height"):
                values[prop] = float(eng.app.LTVar("layer.%s" % prop))
            if values["width"] <= 0 or values["height"] <= 0:
                raise ValueError("non-positive layer size")
            layers[name] = values
        except Exception as exc:
            raise RuntimeError("cannot read back merged layer geometry for %s: %s" % (name, exc)) from exc
    if not layers:
        raise RuntimeError("merged graph has no readable GraphN layers")
    return layers


def _verify_layer_separation(layers):
    """Reject overlapping or touching layer rectangles; return the smallest gaps."""
    boxes = {name: (v["left"], v["top"], v["left"] + v["width"], v["top"] + v["height"])
             for name, v in layers.items()}
    x_gaps, y_gaps = [], []
    names = sorted(boxes)
    for i, first in enumerate(names):
        a = boxes[first]
        for second in names[i + 1:]:
            b = boxes[second]
            overlap_x = min(a[2], b[2]) - max(a[0], b[0])
            overlap_y = min(a[3], b[3]) - max(a[1], b[1])
            if overlap_x > 1e-6 and overlap_y > 1e-6:
                raise RuntimeError("merged subplots overlap: %s / %s" % (first, second))
            x_gap = max(a[0] - b[2], b[0] - a[2])
            y_gap = max(a[1] - b[3], b[1] - a[3])
            if overlap_y > 0:
                if x_gap <= 1e-6:
                    raise RuntimeError("merged subplots touch horizontally: %s / %s" % (first, second))
                x_gaps.append(x_gap)
            if overlap_x > 0:
                if y_gap <= 1e-6:
                    raise RuntimeError("merged subplots touch vertically: %s / %s" % (first, second))
                y_gaps.append(y_gap)
    return {"min_x_gap": min(x_gaps) if x_gaps else None,
            "min_y_gap": min(y_gaps) if y_gaps else None}


def op_graph_create(params):
    book = params["book"]
    ycols = params.get("ycols", [2])
    xcol = params.get("xcol", 1)
    ptype = params.get("plot_type", "scatter")
    colors = params.get("colors")              # list per ycol or single spec
    width = params.get("width", 2)             # data line width in pt
    errcol = params.get("errcol")              # Y-error column (1-based) or None
    sym_spec = params.get("symbol_shape")      # None | name | code | "auto" | list
    sym_size = params.get("symbol_size")       # symbol size in pt (-z)

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        ws.Activate()
        if errcol:
            # Y-Error designation (type 5): documented idiom for the
            # 3-element iy range; harmless if already set.
            eng.app.Execute("wks.col%d.type = 5;" % int(errcol))
        # iy range: 3-element (x, y, err) attaches the error bars to the
        # curve (verified on 2026: legend stays 1 entry, the error dataset
        # appears as an extra dataplot).
        if errcol:
            rng = "(%d,%d,%d)" % (xcol, ycols[0], int(errcol))
        else:
            rng = None
        graphs = []
        code = PLOT_CODES.get(ptype, 201)
        symbols_applied = []
        if (colors or sym_spec is not None) and len(ycols) > 1:
            # SEQUENTIAL plot: one plotxy per curve (first creates the
            # page, the rest append via ogl:=), each styled explicitly.
            # Grouped plotxy masks per-plot `set -c/-cf` styling, so this
            # is the path that honors the caller's colors AND symbols.
            specs = colors if isinstance(colors, list) else [colors] * len(ycols)
            for i, y in enumerate(ycols):
                iy = ("(%d,%d,%d)" % (xcol, y, int(errcol))) if errcol \
                    else "(%d,%d)" % (xcol, y)
                if i == 0:
                    eng.app.Execute("plotxy iy:=%s plot:=%d;" % (iy, code))
                    graphs.append({"graph": str(eng.app.LTStr("%H")),
                                   "plot_code": code, "group": False})
                else:
                    g = graphs[0]["graph"]
                    # plotxy reads the ACTIVE sheet: after the first plot the
                    # graph owns the focus, so `iy:=(x,y)` silently resolves
                    # against the graph and no curve is appended. Reactivate
                    # the worksheet before every append (root cause of the
                    # "ycols=[2,3] produced one curve" bug).
                    ws.Activate()
                    eng.app.Execute(
                        "plotxy iy:=%s plot:=%d ogl:=[%s]1!;"
                        % (iy, code, g))
            if graphs:
                eng.app.Execute("win -a %s;" % graphs[0]["graph"])
            # style by the names Origin really assigned (see _plot_names)
            for i, ds in enumerate(_plot_names(eng)[:len(ycols)]):
                rgb = _color_rgb(specs[i] if i < len(specs) else None)
                _style_dataset(eng, ds, rgb, width)
                spec = sym_spec[i] if isinstance(sym_spec, list) \
                    else sym_spec
                scode = _resolve_symbol_shape(spec, i)
                sym_cmds = _apply_symbol_style(eng, ds, scode, sym_size)
                if sym_cmds:
                    symbols_applied.append({"dataset": ds,
                                            "shape_code": scode})
        elif len(ycols) > 1:
            # GROUP plot: one plotxy call draws all curves and Origin's
            # built-in color list cycles automatically (the only reliable
            # multi-curve coloring path over COM on 2021+/2026 when no
            # explicit colors are requested). NOTE: the group also masks
            # per-plot `set -w`, so `width` cannot be honored here (the
            # group keeps the template line width).
            if errcol:
                pairs = ",".join("(%d,%d,%d)" % (xcol, y, int(errcol))
                                 for y in ycols)
            else:
                pairs = ",".join("(%d,%d)" % (xcol, y) for y in ycols)
            rc = eng.app.Execute("plotxy iy:=((%s)) plot:=%d;" % (pairs, code))
            graphs.append({"graph": str(eng.app.LTStr("%H")),
                           "plot_code": code, "group": True,
                           "rc": bool(rc)})
        else:
            iy = rng or ("(%d,%d)" % (xcol, ycols[0]))
            rc = eng.app.Execute("plotxy iy:=%s plot:=%d;" % (iy, code))
            ds = _read_active_dataset(eng)
            rgb = _color_rgb(colors[0] if isinstance(colors, list) else colors)
            sent = _style_dataset(eng, ds, rgb, width)
            if sym_spec is not None:
                spec = sym_spec[0] if isinstance(sym_spec, list) else sym_spec
                scode = _resolve_symbol_shape(spec, 0)
                sym_cmds = _apply_symbol_style(eng, ds, scode, sym_size)
                if sym_cmds:
                    symbols_applied.append({"dataset": ds,
                                            "shape_code": scode})
            graphs.append({"graph": str(eng.app.LTStr("%H")),
                           "plot_code": code,
                           "dataset": ds, "styled": sent})
        for graph in graphs:
            eng.app.Execute("win -a %s;" % graph["graph"])
            graph["frame"] = _set_four_sided_frame(eng)
        result = {"graphs": graphs, "plot_type_requested": ptype}
        if symbols_applied:
            # no readback exists for -k/-z; verify visually on the next export
            result["symbols"] = symbols_applied
        return result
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
    width = params.get("width", 2)             # data line width in pt
    errcol = params.get("errcol")              # Y-error column (1-based) or None
    sym_spec = params.get("symbol_shape")      # None | name | code | "auto"
    sym_size = params.get("symbol_size")       # symbol size in pt (-z)

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        # ws.Activate() is REQUIRED here: `win -a <shortname>` silently fails
        # on 2021+ for impasc-created books, and plotxy then reads whatever
        # sheet is active -> flat/garbage curves (validated on 2026).
        ws.Activate()
        if errcol:
            eng.app.Execute("wks.col%d.type = 5;" % int(errcol))
        code = PLOT_CODES.get(ptype, 201)
        iy = ("(%d,%d,%d)" % (xcol, ycol, int(errcol))) if errcol \
            else "(%d,%d)" % (xcol, ycol)
        rc = eng.app.Execute("plotxy iy:=%s plot:=%d ogl:=[%s]1!;"
                             % (iy, code, graph))
        # `plotxy ... ogl:=` does not leave %C resolving reliably and
        # Worksheet.Name does not always equal the plot's dataset name, so
        # take the NEW plot's real name from layer.plotN.name$.
        eng.app.Execute("win -a %s;" % graph)
        names = _plot_names(eng)
        ds = names[-1] if names else ""
        if not ds:
            ds = _read_active_dataset(eng)  # last resort
        rgb = _color_rgb(color)
        sent = _style_dataset(eng, ds, rgb, width)
        scode = None
        if sym_spec is not None:
            # "auto" rotates by the new plot's index in the layer
            scode = _resolve_symbol_shape(sym_spec, max(0, len(names) - 1))
            _apply_symbol_style(eng, ds, scode, sym_size)
        eng.app.Execute("win -a %s;" % graph)     # keep graph active for legend
        frame = _set_four_sided_frame(eng)
        # NOTE: plotxy's Execute rc is UNRELIABLE (False even when the curve
        # is created). Never raise here; the caller verifies visually.
        out = {"graph": graph, "append_rc": bool(rc),
               "dataset": ds, "styled": sent, "frame": frame}
        if scode is not None:
            out["symbol"] = {"dataset": ds, "shape_code": scode}
        return out
    return _run(work)


def op_graph_merge(params):
    """Merge all current graph pages into one page with verified panel gaps."""
    rows = int(params.get("rows", 1))
    cols = int(params.get("cols", 2))
    gap_mm = int(params.get("gap_mm", 4))
    if rows < 1 or cols < 1:
        raise ValueError("rows and cols must be positive")
    if gap_mm < 1:
        raise ValueError("gap_mm must be at least 1 mm")

    def work(eng):
        # Origin's X-Function uses row/col (not rows/cols); spaceunit selects
        # millimetres for xgap/ygap. The old rows/cols spelling was silently
        # ignored and was one source of unreliable composites.
        command = ('merge_graph row:=%d col:=%d spaceunit:="mm" '
                   'xgap:=%d ygap:=%d leftmg:=5 rightmg:=5 topmg:=5 bottommg:=5;'
                   % (rows, cols, gap_mm, gap_mm))
        rc = eng.app.Execute(command)
        layers = _graph_layer_geometry(eng)
        separation = _verify_layer_separation(layers)
        return {"merge_rc": bool(rc), "merged_page": str(eng.app.LTStr("%H")),
                "rows": rows, "cols": cols, "gap_mm": gap_mm,
                "layers": layers, "separation": separation,
                "gap_verified": True}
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
    frame = params.get("frame", "box")
    if frame not in {"box", "none"}:
        raise ValueError("frame must be 'box' or 'none'")
    cmds = []
    read_plan = []

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        applied, readback = [], {}
        if frame == "box":
            applied.append("layer.box")
            readback["layer.box"] = str(_set_four_sided_frame(eng))
        else:
            # `layer.box = 0` alone leaves the opposite-axis lines of
            # template graphs (e.g. heatmaps) visible; the 2026 build draws
            # the frame through the opposite-axis / showAxes switches, so
            # clear all of them (labels stay visible via showLabels).
            eng.app.Execute("layer.box = 0; layer.x.opposite = 0; "
                            "layer.y.opposite = 0; layer.x.showAxes = 0; "
                            "layer.y.showAxes = 0; "
                            "layer.x.showLabels = 1; layer.y.showLabels = 1;")
            applied.append("frame=none")
            for key in ("layer.x.opposite", "layer.y.opposite",
                        "layer.x.showAxes", "layer.y.showAxes"):
                try:
                    readback[key] = str(eng.app.LTVar(key))
                except Exception as exc:                   # noqa: BLE001
                    readback[key] = "readback err: %s" % str(exc)[:60]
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
        if "legend_x" in params:
            eng.app.Execute("legend.x = %s;" % params["legend_x"])
            applied.append("legend.x")
            read_plan.append(("legend.x", "num"))
        if "legend_y" in params:
            eng.app.Execute("legend.y = %s;" % params["legend_y"])
            applied.append("legend.y")
            read_plan.append(("legend.y", "num"))
        if "legend_text" in params:
            # Python "\n" used to reach Origin literally ("Spin up\nSpin down"
            # was rendered as one row). Origin separates legend rows with CR+LF.
            text = str(params["legend_text"]).replace("\r\n", "\n")
            text = (chr(13) + chr(10)).join(text.split("\n")).replace('"', "")
            eng.app.Execute('legend.text$ = "%s";' % text)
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


def op_publication_style(params):
    """Apply a journal-figure style to a graph in ONE call and read it back.

    Tuned to match the matplotlib reference used for the MOF DOS delivery:
    compact page, 16 pt axis titles, 13 pt tick labels, 12 pt legend,
    four-sided frame, explicit major/minor tick steps and a per-plot line
    width given in POINTS (converted to Origin's internal `set -w` units).

    Parameters (all optional except `graph`):
      page_width_cm, page_height_cm
      title_size_pt (16), tick_size_pt (13), legend_size_pt (12)
      line_width_pt (1.8)         applied to EVERY plot of the active layer
      x_tick_inc, y_tick_inc      major tick increment in axis units
      x_minor_ticks, y_minor_ticks (1)
      box (1 = four-sided frame)
    """
    graph = params.get("graph")

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        gname = str(eng.app.LTStr("%H"))
        applied, readback = [], {}

        def ex(cmd, var=None, kind="num"):
            eng.app.Execute(cmd)
            applied.append(cmd.split("=")[0].strip())
            if var:
                try:
                    readback[var] = (str(eng.app.LTStr(var)) if kind == "str"
                                     else float(eng.app.LTVar(var)))
                except Exception as exc:
                    readback[var] = "readback err: %s" % str(exc)[:60]

        # Page size (2026 fix): `page.width`/`page.height` are in PRINTER DOTS
        # (inches * page.resx / page.resy) and the page keeps its aspect ratio
        # unless `page.kar = 0` is set first -- assigning a small number like
        # 18 directly collapsed the page to 18 dots, which is why this used to
        # be skipped.  With kar=0 and dots-based values it works and reads
        # back exactly.
        if params.get("page_width_cm") or params.get("page_height_cm"):
            eng.app.Execute("page.kar = 0;")
            applied.append("page.kar=0")
            if params.get("page_width_cm"):
                inches = float(params["page_width_cm"]) / 2.54
                eng.app.Execute("page.width = %.6f * page.resx;" % inches)
                applied.append("page.width")
            if params.get("page_height_cm"):
                inches = float(params["page_height_cm"]) / 2.54
                eng.app.Execute("page.height = %.6f * page.resy;" % inches)
                applied.append("page.height")
            try:
                resx = float(eng.app.LTVar("page.resx")) or 1.0
                resy = float(eng.app.LTVar("page.resy")) or 1.0
                w = float(eng.app.LTVar("page.width"))
                h = float(eng.app.LTVar("page.height"))
                readback["page_size_pt"] = [round(w * 72.0 / resx, 2),
                                            round(h * 72.0 / resy, 2)]
                readback["page_size_cm"] = [round(w / resx * 2.54, 3),
                                            round(h / resy * 2.54, 3)]
            except Exception as exc:                       # noqa: BLE001
                readback["page_size"] = "readback err: %s" % str(exc)[:60]
        if params.get("box", 1):
            _set_four_sided_frame(eng)
            applied.append("layer.box")
        else:
            eng.app.Execute("layer.box = 0; layer.x.opposite = 0; "
                            "layer.y.opposite = 0; layer.x.showAxes = 0; "
                            "layer.y.showAxes = 0; "
                            "layer.x.showLabels = 1; layer.y.showLabels = 1;")
            applied.append("frame=none")
        for key, var in (("title_size_pt", "xb.fsize"), ("title_size_pt", "yl.fsize"),
                         ("tick_size_pt", "layer.x.label.pt"),
                         ("tick_size_pt", "layer.y.label.pt"),
                         ("legend_size_pt", "legend.fsize")):
            if params.get(key):
                ex("%s = %s;" % (var, params[key]), var)
        for key, var in (("x_tick_inc", "layer.x.inc"),
                         ("y_tick_inc", "layer.y.inc"),
                         ("x_minor_ticks", "layer.x.minorTicks"),
                         ("y_minor_ticks", "layer.y.minorTicks")):
            if params.get(key) is not None:
                ex("%s = %s;" % (var, params[key]), var)

        # Tick direction: 1=in, 2=out, 3=both (verified on 2026 via export
        # forensics; readback is an int).
        tick_dir = params.get("tick_dir")
        if tick_dir:
            td_code = TICK_DIR_CODES.get(str(tick_dir).lower())
            if not td_code:
                raise ValueError("tick_dir must be one of %s"
                                 % ", ".join(TICK_DIR_CODES))
            ex("layer.x.ticks = %d;" % td_code, "layer.x.ticks")
            ex("layer.y.ticks = %d;" % td_code, "layer.y.ticks")

        # Font family: obj.font$ strings are WRITE-ONLY on 2026 (readback
        # is always empty), so fonts go through the numeric IDs that DO
        # read back: font("<name>") resolves the id, xb/yl/legend and the
        # tick-label label.font properties store it verbatim (probe:
        # Arial=38, Times New Roman=210 in one session).
        font_family = params.get("font")
        if font_family:
            fam = str(font_family).replace('"', "").strip()
            eng.app.Execute('double __fit_fid = font("%s");' % fam)
            fid = float(eng.app.LTVar("__fit_fid"))
            if fid <= 0:
                raise ValueError("font not found on Origin: %r" % fam)
            readback["font_id"] = int(fid)
            for var in ("xb.font", "yl.font", "legend.font",
                        "layer.x.label.font", "layer.y.label.font"):
                ex("%s = %d;" % (var, int(fid)), var)

        # per-plot line width: appended curves are only addressable by name
        width = params.get("line_width_pt")
        native = _width_native(width) if width else None
        plots = []
        if native:
            for pi in range(1, 301):
                try:
                    nm = str(eng.app.LTStr("layer.plot%d.name$" % pi))
                except Exception:
                    break
                if not nm or nm in ("0", "None", "--"):
                    break
                eng.app.Execute("set %s -w %d;" % (nm, native))
                plots.append(nm)
            readback["line_width_native"] = native
            readback["width_applied_to"] = plots
        return {"graph": gname, "applied": applied, "readback": readback}
    return _run(work)


def op_legend_set(params):
    """Set a graph legend via the REGENERATION channel (the only path
    that renders a swatch on every row): set plotted columns' Long
    Names, `label -r legend; legend;`, then optionally overwrite with a
    custom layout -- `columns`=2 pairs plots per row as
    `\\l(a) %(a) \\l(b) %(b)` (auto-labels), `extra_lines` append plain
    text rows. legend_x/legend_y position the box in AXIS DATA units.
    Direct legend.text$ writes keep a swatch on the first row only."""
    graph = params.get("graph")
    labels = params.get("labels")            # [{"book","col","label"}]
    columns = int(params.get("columns", 1))
    extra_lines = params.get("extra_lines", [])
    lx = params.get("legend_x")
    ly = params.get("legend_y")

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        gname = str(eng.app.LTStr("%H"))
        for lab in labels or []:
            eng.app.Execute('win -a %s; col(%d)[L]$ = "%s";'
                            % (lab["book"], int(lab["col"]),
                               str(lab["label"]).replace('"', "")))
        if graph:
            eng.app.Execute("win -a %s;" % graph)   # legend targets the graph
        if params.get("regen", True):
            eng.app.Execute("label -r legend; legend;")
        nplots = _active_layer_nplots(eng)
        if columns > 1 or extra_lines:
            CR = chr(13) + chr(10)
            parts = []
            if columns > 1:
                for i in range(0, nplots, columns):
                    seg = " ".join("\\l(%d) %%(%d)" % (pi, pi)
                                   for pi in range(i + 1,
                                                   min(i + columns,
                                                       nplots) + 1))
                    parts.append(seg)
            else:
                for pi in range(1, nplots + 1):
                    parts.append("\\l(%d) %%(%d)" % (pi, pi))
            parts += [str(x) for x in extra_lines]
            eng.app.Execute('legend.text$ = "%s";'
                            % CR.join(parts).replace('"', ""))
        if lx is not None:
            eng.app.Execute("legend.x = %g;" % float(lx))
        if ly is not None:
            eng.app.Execute("legend.y = %g;" % float(ly))
        return {"graph": gname, "nplots": nplots,
                "columns": columns, "extra_lines": len(extra_lines)}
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
        # a page Long Name makes expGraph name the file after IT, so the
        # pre-delete below misses -> "File Exists!" modal -> watchdog kills
        # it -> silent 0-byte export (figured out 2026-12-03 on reopened
        # opju files, whose pages carry titles). Blank it for the export,
        # restore afterwards.
        saved_ln = ""
        try:
            saved_ln = str(eng.app.LTStr("page.longname$"))
        except Exception:
            saved_ln = ""
        if saved_ln:
            eng.app.Execute('page.longname$ = "";')
        try:
            # pre-delete: expGraph pops a modal "File Exists?" otherwise
            try:
                if os.path.exists(guest_file):
                    os.remove(guest_file)
            except Exception:
                pass
            rc = eng.app.Execute('expGraph type:=%s path:="%s";'
                                 % (fmt, out_dir))
            size = 0
            for _ in range(30):
                try:
                    size = os.path.getsize(guest_file)
                except Exception:
                    size = 0
                if size > 8:
                    break
                time.sleep(1)
            qa_file = guest_file if fmt == "pdf" else None
            if params.get("qa_pdf") and fmt != "pdf":
                qa_dir = to_guest_path(params.get("qa_dir") or
                                       os.path.join(out_dir, "_qa"))
                ensure_dir(qa_dir)
                if not qa_dir.endswith(("\\", "/")):
                    qa_dir += "\\"
                qa_file = os.path.join(qa_dir.rstrip("\\"), gname + ".pdf")
                try:
                    if os.path.exists(qa_file):
                        os.remove(qa_file)
                except Exception:
                    pass
                eng.app.Execute('expGraph type:=pdf path:="%s";' % qa_dir)
                qa_size = 0
                for _ in range(30):
                    try:
                        qa_size = os.path.getsize(qa_file)
                    except Exception:
                        qa_size = 0
                    if qa_size > 8:
                        break
                    time.sleep(1)
                if qa_size <= 8:
                    raise RuntimeError("QA PDF export failed: %s" % qa_file)
        finally:
            if saved_ln:
                eng.app.Execute('page.longname$ = "%s";'
                                % saved_ln.replace('"', ""))
        out = {"graph": gname, "exp_ok": bool(rc) and size > 8,
               "guest_file": guest_file, "host_file": to_host_path(guest_file),
               "size": size}
        if qa_file:
            out["qa_pdf"] = to_host_path(qa_file)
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
        try:
            res["layer.box"] = float(eng.app.LTVar("layer.box"))
        except Exception:
            res["layer.box"] = None
        # layer.box readback is unreliable on Origin 2026; the opposite-axis
        # flags are the dependable truth for "is the frame four-sided".
        try:
            res["opposite_axes"] = [float(eng.app.LTVar("layer.x.opposite")),
                                    float(eng.app.LTVar("layer.y.opposite"))]
            res["four_sided"] = all(v == 1 for v in res["opposite_axes"])
        except Exception:
            res["four_sided"] = None
        try:
            res["layer_geometry"] = _graph_layer_geometry(eng)
        except Exception as exc:
            res["layer_geometry_error"] = str(exc)[:160]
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


def op_heatmap(params):
    """2-D field plot (contour or heatmap) from XYZ data -- the native
    `plotxyz` / `plot_heatmapxyz` X-Functions with an iz:=(x,y,z) range
    (verified live on 2026). Two input forms:
      - book+xcol/ycol/zcol: the triad columns of an existing worksheet
        (scan_x, scan_y, value -- the common output of 2-D parameter scans)
      - data: a 2-D grid array (rows x cols), expanded to triads internally
    The old COM PutMatrix + plot_contour pathway is dead on 2026 (both calls
    return False), so everything goes through the verified X-Functions."""
    book = params.get("book")
    xcol = int(params.get("xcol", 1))
    ycol = int(params.get("ycol", 2))
    zcol = int(params.get("zcol", 3))
    style = params.get("style", "contour")     # contour | heatmap
    grid = params.get("data")                  # optional 2-D array
    label = params.get("label")                # data identifier, e.g. "Z"
    template = params.get("template")          # e.g. "Heat_Map_With_Labels"

    def work(eng):
        src = book
        cx, cy, cz = xcol, ycol, zcol
        if grid is not None:
            if not grid or not isinstance(grid[0], list):
                raise ValueError("data must be a 2d array (rows of columns)")
            rows, cols = len(grid), len(grid[0])
            triads = []
            for ri in range(rows):
                for ci in range(cols):
                    v = grid[ri][ci]
                    if v is None:
                        continue
                    triads.append([ci, ri, v])   # x=col index, y=row index
            eng.app.Execute("win -t data;")
            tbook = str(eng.app.LTStr("%H"))
            eng.app.Execute('col(1)[L]$ = "x_index"; col(2)[L]$ = "y_index";'
                            'col(3)[L]$ = "value";')
            ok = eng.app.PutWorksheet(tbook, triads, 0, 0)
            if not ok:
                raise RuntimeError("PutWorksheet failed for the triad book")
            src = tbook
            cx, cy, cz = 1, 2, 3
        if not src:
            raise ValueError("either 'data' (2d grid) or 'book' is required")
        ws = eng.app.FindWorksheet(src)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % src)
        ws.Activate()
        xf = "plot_heatmapxyz" if style == "heatmap" else "plotxyz"
        cmd = "%s iz:=(%d,%d,%d)" % (xf, cx, cy, cz)
        if label:
            # cell/contour data identifier (e.g. "Z" = Z values, shows the
            # per-cell values when the template enables labels)
            cmd += ' label:="%s"' % str(label).replace('"', "")
        if template:
            tname = os.path.basename(str(template))
            if tname.lower().endswith(".otpu"):
                tname = tname[:-5]
            cmd += ' template:="%s"' % tname.replace('"', "")
        rc = eng.app.Execute(cmd + ";")
        time.sleep(1.0)                        # async: %H/readbacks follow
        gname = str(eng.app.LTStr("%H"))
        nplots = _active_layer_nplots(eng)
        return {"graph": gname, "style": style, "op_rc": bool(rc),
                "nplots": nplots, "source_book": src,
                "label": label, "template": template}
    return _run(work)


def _palette_path(p):
    """Resolve a palette spec for layer.cmap.load(): host paths under
    /Users/<user> are mapped to C:/Mac/Home/... (forward slashes work with
    Origin's loader; backslash-escaped LabTalk strings do not), guest paths
    get forward slashes, bare palette names are passed through."""
    p = str(p)
    if p.startswith("/"):
        gp = to_guest_path(p)
    else:
        gp = p
    if gp.lower().startswith("\\\\mac\\home"):
        gp = "C:/Mac/Home" + gp[len("\\\\Mac\\Home"):].replace("\\", "/")
    elif "\\" in gp:
        gp = gp.replace("\\", "/")
    return gp


def op_heatmap_style(params):
    """Style a 2-D field (heatmap / contour) graph, every value verified by
    LabTalk readback:
      palette         palette file (host path, guest path or palette name)
      zmin, zmax      colour-scale range
      levels          explicit colour-band boundary Z values (list); with a
                      plain palette this gives a non-linear colour mapping
                      (e.g. matplotlib TwoSlopeNorm via inverse-transformed
                      boundaries) -- numColors = len(levels) - 1
      label_form      custom format string for the per-cell Z labels, e.g.
                      "$(z, .3)" (Escaped literally; no $() evaluation)
      label_size      heatmap label font size (pt)
      colorbar_*      Spectrum1 colour-scale controls: title, label_size,
                      digits, tick_from/tick_to/tick_inc/tick_first, barthick,
                      lgap, left, top, width, height
    """
    graph = params.get("graph")
    palette = params.get("palette")
    zmin = params.get("zmin")
    zmax = params.get("zmax")
    levels = params.get("levels")
    label_form = params.get("label_form")
    label_size = params.get("label_size")
    cb_title = params.get("colorbar_title")
    cb_size = params.get("colorbar_label_size")
    cb_digits = params.get("colorbar_digits")
    cb_from = params.get("colorbar_tick_from")
    cb_to = params.get("colorbar_tick_to")
    cb_inc = params.get("colorbar_tick_inc")
    cb_first = params.get("colorbar_tick_first")
    # width/height first: resizing Spectrum1 re-centres the object around its
    # old centre, so left/top must be applied AFTER the size is final.
    cb_props = (("barthick", params.get("colorbar_barthick")),
                ("lgap", params.get("colorbar_lgap")),
                ("width", params.get("colorbar_width")),
                ("height", params.get("colorbar_height")),
                ("left", params.get("colorbar_left")),
                ("top", params.get("colorbar_top")))

    def _rb(eng, key, kind):
        try:
            return (str(eng.app.LTStr(key)) if kind == "str"
                    else float(eng.app.LTVar(key)))
        except Exception as exc:                       # noqa: BLE001
            return "readback err: %s" % str(exc)[:60]

    def work(eng):
        if graph:
            eng.app.Execute("win -a %s;" % graph)
        gname = str(eng.app.LTStr("%H"))
        applied = []
        cmap_changed = False
        if palette is not None:
            ppath = _palette_path(palette)
            # Load twice: the first load on a freshly created heatmap only
            # registers the palette name (colours keep the template palette
            # until a subsequent load/update on Origin 2026); the second load
            # actually binds the colours.
            for _ in range(2):
                eng.app.Execute('layer.cmap.load("%s");' % ppath.replace('"', ""))
                time.sleep(0.3)
            applied.append("layer.cmap.load(%s)" % ppath)
            cmap_changed = True
        if zmin is not None:
            eng.app.Execute("layer.cmap.zmin = %r;" % float(zmin))
            applied.append("layer.cmap.zmin")
            cmap_changed = True
        if zmax is not None:
            eng.app.Execute("layer.cmap.zmax = %r;" % float(zmax))
            applied.append("layer.cmap.zmax")
            cmap_changed = True
        nlev = None
        lev = [float(v) for v in levels] if levels else None
        if lev:
            nlev = len(lev) - 1
            eng.app.Execute("layer.cmap.numMinorLevels = 0; "
                            "layer.cmap.numMajorLevels = %d;" % nlev)
            applied.append("layer.cmap.numMajorLevels=%d" % nlev)
            cmap_changed = True
        if cmap_changed:
            eng.app.Execute("layer.cmap.setLevels(1);")
        if lev:
            # setZLevels() reads the boundaries from a dataset: stage them in
            # a temp worksheet, apply, then close it again.
            eng.app.Execute("win -t data;")
            tbook = str(eng.app.LTStr("%H"))
            ok = eng.app.PutWorksheet(tbook, [[v] for v in lev], 0, 0)
            if not ok:
                raise RuntimeError("PutWorksheet failed staging the levels")
            eng.app.Execute("win -a %s;" % gname)
            eng.app.Execute("range __rlev = [%s]1!1; "
                            "layer.cmap.setZLevels(__rlev, 0);" % tbook)
            applied.append("layer.cmap.setZLevels(%d levels)" % len(lev))
            try:
                eng.app.Execute("win -c %s;" % tbook)
            except Exception:                              # noqa: BLE001
                pass
            eng.app.Execute("win -a %s;" % gname)
        if cmap_changed:
            eng.app.Execute("layer.cmap.updateScale();")
        if palette is not None:
            # Level rebuilds (setLevels / setZLevels) on a freshly created
            # heatmap drop the palette's colour binding (the name stays, the
            # cells keep the template palette).  Re-loading the palette AFTER
            # the levels are final binds the colours; the custom levels are
            # kept (verified: z1..zN unchanged, cell colours = palette).
            eng.app.Execute('layer.cmap.load("%s");' % ppath.replace('"', ""))
            eng.app.Execute("layer.cmap.updateScale();")
            applied.append("layer.cmap.load(re-bind after levels)")
        if label_form is not None:
            # <[<...>]> literal string: prevents $(z) evaluation by LabTalk
            lit = str(label_form).replace(">]>", ">] >")
            eng.app.Execute("layer.plot1.label.form$ = <[<%s>]>;" % lit)
            applied.append("layer.plot1.label.form$")
        if label_size is not None:
            eng.app.Execute("layer.plot1.label.fsize = %r;" % float(label_size))
            applied.append("layer.plot1.label.fsize")
        if cb_title is not None:
            if str(cb_title) == "":
                eng.app.Execute("Spectrum1.title = 0;")
            else:
                eng.app.Execute('Spectrum1.title = 1; Spectrum1.title$ = "%s";'
                                % str(cb_title).replace('"', ""))
            applied.append("Spectrum1.title")
        if cb_size is not None:
            eng.app.Execute("Spectrum1.labels.fsize = %r;" % float(cb_size))
            applied.append("Spectrum1.labels.fsize")
        if cb_digits is not None:
            eng.app.Execute("Spectrum1.labels.autodisp = 0; "
                            "Spectrum1.labels.numdisp = 1; "
                            "Spectrum1.labels.decplaces = %d;"
                            % int(cb_digits))
            applied.append("Spectrum1.labels.decplaces")
        if cb_from is not None or cb_to is not None or cb_inc is not None \
                or cb_first is not None:
            eng.app.Execute("Spectrum1.levels.major = 3;")
            if cb_from is not None:
                eng.app.Execute("Spectrum1.levels.from = %r;" % float(cb_from))
            if cb_to is not None:
                eng.app.Execute("Spectrum1.levels.to = %r;" % float(cb_to))
            if cb_inc is not None:
                eng.app.Execute('Spectrum1.levels.inc = 1; '
                                'Spectrum1.levels.inc$ = "%s";' % cb_inc)
            if cb_first is not None:
                eng.app.Execute('Spectrum1.levels.firsttick = 1; '
                                'Spectrum1.levels.firsttick$ = "%s";' % cb_first)
            applied.append("Spectrum1.levels(custom)")
        for prop, val in cb_props:
            if val is not None:
                eng.app.Execute("Spectrum1.%s = %r;" % (prop, float(val)))
                applied.append("Spectrum1.%s" % prop)
        eng.app.Execute("doc -uw;")
        rd = {}
        for key, kind in (
                ("layer.cmap.palette$", "str"), ("layer.cmap.zmin", "num"),
                ("layer.cmap.zmax", "num"), ("layer.cmap.numColors", "num"),
                ("layer.cmap.z1", "num"), ("layer.cmap.z2", "num"),
                ("layer.cmap.z128", "num"),
                ("layer.plot1.label.form$", "str"),
                ("layer.plot1.label.fsize", "num"),
                ("Spectrum1.title", "num"), ("Spectrum1.labels.fsize", "num"),
                ("Spectrum1.labels.decplaces", "num"),
                ("Spectrum1.levels.inc$", "str"),
                ("Spectrum1.levels.firsttick$", "str"),
                ("Spectrum1.barthick", "num"), ("Spectrum1.lgap", "num"),
                ("Spectrum1.left", "num"), ("Spectrum1.top", "num"),
                ("Spectrum1.width", "num"), ("Spectrum1.height", "num")):
            if key.startswith("Spectrum1") and not any(
                    k.startswith("Spectrum1") for k in applied):
                continue
            rd[key] = _rb(eng, key, kind)
        if nlev:
            rd["layer.cmap.zN"] = _rb(eng, "layer.cmap.z%d" % nlev, "num")
        return {"graph": gname, "applied": applied, "readback": rd}
    return _run(work)


def _linfit(xs, ys):
    """Closed-form least squares on paired sequences (pure Python: no
    numpy on the guest). Returns slope, intercept, r, r2, n."""
    n = 0
    sx = sy = sxx = syy = sxy = 0.0
    for x, y in zip(xs, ys):
        n += 1
        sx += x
        sy += y
        sxx += x * x
        syy += y * y
        sxy += x * y
    if n < 2:
        raise ValueError("need at least 2 numeric points, got %d" % n)
    sxx -= sx * sx / n
    syy -= sy * sy / n
    sxy -= sx * sy / n
    if sxx == 0:
        raise ValueError("zero variance in X (vertical line cannot be fit)")
    slope = sxy / sxx
    intercept = (sy - slope * sx) / n
    r = sxy / (sxx * syy) ** 0.5 if syy > 0 else 0.0
    return slope, intercept, r, r * r, n


def op_fit_linear(params):
    """Linear regression y = slope*x + intercept on worksheet columns,
    computed in closed form over COM GetWorksheet (deterministic; LabTalk
    `lr` returned zeros on this build and FitLinear needs a report tree).
    Optionally draws the fit line into `draw_to` (an existing graph) via
    the validated >=5-row padded-book recipe -- 2-row books make plots
    that exist but never render after save/reopen (fig4b, 2026-12-03)."""
    book = params["book"]
    xcol = int(params.get("xcol", 1))
    ycol = int(params.get("ycol", 2))
    x_from = params.get("x_from")
    x_to = params.get("x_to")
    draw_to = params.get("draw_to")            # optional graph page name
    max_rows = int(params.get("max_rows", 500000))

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        xdata = eng.app.GetWorksheet(book, 0, xcol - 1,
                                     max_rows - 1, xcol - 1)
        ydata = eng.app.GetWorksheet(book, 0, ycol - 1,
                                     max_rows - 1, ycol - 1)
        if not xdata or not ydata:
            raise RuntimeError("no data in columns %d/%d of %s"
                               % (xcol, ycol, book))
        xs, ys = [], []
        for rx, ry in zip(xdata, ydata):
            vx = rx[0] if rx else None
            vy = ry[0] if ry else None
            if not isinstance(vx, (int, float)) or \
               not isinstance(vy, (int, float)):
                continue
            if x_from is not None and vx < x_from:
                continue
            if x_to is not None and vx > x_to:
                continue
            xs.append(float(vx))
            ys.append(float(vy))
        slope, intercept, r, r2, n = _linfit(xs, ys)
        out = {"book": book, "xcol": xcol, "ycol": ycol, "n": n,
               "slope": round(slope, 8), "intercept": round(intercept, 8),
               "r": round(r, 6), "r2": round(r2, 6),
               "x_from": min(xs), "x_to": max(xs)}
        if draw_to:
            eng.app.Execute("win -a %s;" % draw_to)
            gname = str(eng.app.LTStr("%H"))
            if gname != draw_to:
                raise RuntimeError("graph not found or not active: %s"
                                   % draw_to)
            # >=5-row padded book (NaN gaps + repeated segment): a 2-row
            # book creates a "zombie" plot that never renders on reopen.
            nan = float("nan")
            rows = [[xs[0], ys[0]], [nan, nan], [xs[-1], ys[-1]],
                    [nan, nan], [xs[0], ys[0]], [xs[-1], ys[-1]]]
            eng.app.Execute("win -t data;")
            fbook = str(eng.app.LTStr("%H"))
            eng.app.Execute('col(1)[L]$ = "x_fit"; col(2)[L]$ = "y_fit";')
            ok = eng.app.PutWorksheet(fbook, rows, 0, 0)
            ws2 = eng.app.FindWorksheet(fbook)
            ws2.Activate()
            eng.app.Execute("plotxy iy:=(1,2) plot:=200 ogl:=[%s]1!;"
                            % draw_to)
            # dataset name is deterministic (<shortbook>_<colletter> -- the
            # graph_plots readback confirms it lands); %C is unreliable here
            # because the just-created fit book confuses the active-dataset
            # state on this build (observed 2026-12-04)
            ds = "%s_%s" % (fbook, _col_letter(2))
            out["fit_line"] = {"book": fbook, "dataset": ds,
                               "put_ok": bool(ok), "graph": draw_to,
                               "endpoints": [[xs[0], ys[0]], [xs[-1], ys[-1]]]}
        return out
    return _run(work)


def op_fit_curve(params):
    """Nonlinear least squares via Origin's NLF engine (nlbegin/nlfit).

    VERIFIED mechanism on Origin 2026 (probes 2026-12-25):
      - `nlbegin` silently no-ops without `nltree:=<name>`;
      - results live in the tree (no `nlr.*` object on 2026) and are WIPED
        by `nlend` -- everything is read before nlend;
      - `tt.<param>` assignments before `nlfit` are honored as p0 while
        auto-initialization stays on for the rest;
      - fitstatus "100" = converged, negative codes = failure;
      - `fity = fit(fitx);` generates the fitted curve (used for draw_to).

    The kept rows are copied into a temp workbook (numeric rows within
    [x_from, x_to]), so arbitrary x windows / gaps / non-monotonic x are
    handled uniformly and the source book is never touched. The temp book
    is deleted after the fit; the fit curve (if drawn) goes into its own
    padded >=5-row book via the op_fit_linear recipe.

    errcol enables instrumental weighting (weight:=ins) with the error
    column as 1/sigma^2. p0 keys must be the function's canonical parameter
    names (FIT_FUNCTIONS). Returns converged=False (with fitstatus) instead
    of raising when the engine fails to converge -- callers must not use
    the parameters of a non-converged fit.
    """
    book = params["book"]
    xcol = int(params.get("xcol", 1))
    ycol = int(params.get("ycol", 2))
    errcol = params.get("errcol")
    function = str(params.get("function", "gauss")).lower()
    x_from = params.get("x_from")
    x_to = params.get("x_to")
    p0 = params.get("p0") or {}
    draw_to = params.get("draw_to")
    max_rows = int(params.get("max_rows", 500000))

    if function not in FIT_FUNCTIONS:
        raise ValueError("unknown function %r; available: %s"
                         % (function, ", ".join(sorted(FIT_FUNCTIONS))))
    pnames = FIT_FUNCTIONS[function]
    for key in p0:
        if key not in pnames:
            raise ValueError("p0 key %r is not a parameter of %s (use: %s)"
                             % (key, function, ", ".join(pnames)))

    def work(eng):
        ws = eng.app.FindWorksheet(book)
        if ws is None:
            raise RuntimeError("worksheet not found: %s" % book)
        cols = [eng.app.GetWorksheet(book, 0, c - 1, max_rows - 1, c - 1)
                for c in ((xcol, ycol) + ((errcol,) if errcol else ()))]
        if not cols[0] or not cols[1]:
            raise RuntimeError("no data in columns %d/%d of %s"
                               % (xcol, ycol, book))
        rows, dropped = [], 0
        for i in range(min(len(c) for c in cols)):
            vals = [c[i][0] if c[i] else None for c in cols]
            if not all(isinstance(v, (int, float)) for v in vals[:2]) or \
               (errcol and not isinstance(vals[2], (int, float))):
                dropped += 1
                continue
            if x_from is not None and vals[0] < x_from:
                dropped += 1
                continue
            if x_to is not None and vals[0] > x_to:
                dropped += 1
                continue
            rows.append([float(v) for v in vals])
        if len(rows) <= len(pnames):
            raise RuntimeError("only %d usable rows for %s (%d parameters); "
                               "fit is underdetermined"
                               % (len(rows), function, len(pnames)))

        eng.app.Execute("win -t data;")
        tbook = str(eng.app.LTStr("%H"))
        tws = eng.app.FindWorksheet(tbook)
        tws.Activate()
        put_ok = eng.app.PutWorksheet(tbook, rows, 0, 0)
        if not put_ok:
            raise RuntimeError("PutWorksheet failed for the fit staging book")
        fitcol = len(rows[0]) + 1               # fitted-y column
        if errcol:
            eng.app.Execute("wks.col3.type = 5;")   # Y-error designation
        iy = "(1,2,3)" if errcol else "(1,2)"
        weight = " weight:=ins" if errcol else ""
        eng.app.Execute("nlbegin iy:=%s func:=%s nltree:=tt%s;"
                        % (iy, function, weight))
        for pname, val in p0.items():
            eng.app.Execute("tt.%s = %.12g;" % (pname, float(val)))
        eng.app.Execute("nlfit;")

        status = str(eng.app.LTStr("tt.fitstatus1$")).strip()
        out = {
            "function": function, "book": book, "xcol": xcol, "ycol": ycol,
            "errcol": errcol,
            "converged": status == "100", "fitstatus": status,
            "n": int(float(eng.app.LTVar("tt.pts1"))),
            "niter": int(float(eng.app.LTVar("tt.niter"))),
            "params": {}, "staging_book": tbook, "rows_dropped": dropped,
        }
        for key, var in (("r2", "tt.cod1"), ("adj_r2", "tt.adjr1"),
                         ("ssr", "tt.ssr1"), ("dof", "tt.dof1"),
                         ("rmse", "tt.rmse"), ("chi2", "tt.chisqr1")):
            try:
                out[key] = round(float(eng.app.LTVar(var)), 8)
            except Exception:                      # noqa: BLE001
                pass
        for pname in pnames:
            v = float(eng.app.LTVar("tt.%s" % pname))
            e = float(eng.app.LTVar("tt.e_%s" % pname))
            out["params"][pname] = {"value": round(v, 8),
                                    "err": round(e, 8)}
        if not out["converged"]:
            out["warning"] = ("NLFit did not converge (fitstatus=%s); the "
                              "parameters are the stuck initial values -- "
                              "do not report them as results" % status)

        if draw_to:
            eng.app.Execute("win -a %s;" % draw_to)
            gname = str(eng.app.LTStr("%H"))
            if gname != draw_to:
                raise RuntimeError("graph not found or not active: %s"
                                   % draw_to)
            eng.app.Execute("win -a %s;" % tbook)
            eng.app.Execute("wks.addcol;")
            eng.app.Execute("range fitx = 1, fity = %d;" % fitcol)
            eng.app.Execute("fity = fit(fitx);")
            fy = eng.app.GetWorksheet(tbook, 0, fitcol - 1,
                                      len(rows) - 1, fitcol - 1)
            fvals = [r[0] for r in fy if isinstance(r[0], (int, float))]
            if not fvals:
                raise RuntimeError("fit(fitx) produced no fitted values")
            # >=5-row padded book (NaN gaps + repeated segment): a 2-row
            # book creates a "zombie" plot that never renders on reopen.
            nan = float("nan")
            xs = [r[0] for r in rows]
            prows = [[xs[0], fvals[0]], [nan, nan], [xs[-1], fvals[-1]],
                     [nan, nan], [xs[0], fvals[0]], [xs[-1], fvals[-1]]]
            eng.app.Execute("win -t data;")
            fbook = str(eng.app.LTStr("%H"))
            eng.app.Execute('col(1)[L]$ = "x_fit"; col(2)[L]$ = "y_fit";')
            eng.app.PutWorksheet(fbook, prows, 0, 0)
            eng.app.FindWorksheet(fbook).Activate()
            eng.app.Execute("plotxy iy:=(1,2) plot:=200 ogl:=[%s]1!;"
                            % draw_to)
            eng.app.Execute("win -a %s;" % draw_to)
            names = _plot_names(eng)
            ds = names[-1] if names else "%s_B" % fbook
            eng.app.Execute("set %s -c color(220,0,0); "
                            "set %s -cf color(220,0,0); "
                            "set %s -w 750;" % (ds, ds, ds))
            out["fit_line"] = {"book": fbook, "dataset": ds,
                               "graph": draw_to,
                               "endpoints": [[xs[0], fvals[0]],
                                             [xs[-1], fvals[-1]]]}

        eng.app.Execute("nlend;")
        eng.app.Execute("win -cd %s;" % tbook)   # drop the staging book
        return out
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
    "heatmap": op_heatmap,
    "heatmap_style": op_heatmap_style,
    "fit_linear": op_fit_linear,
    "fit_curve": op_fit_curve,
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
    "graph_plots": op_graph_plots,
    "publication_style": op_publication_style,
    "legend_set": op_legend_set,
    "worksheet_stats": op_worksheet_stats,
    "labtalk": op_labtalk,
    "project_open_begin": op_project_open_begin,
    "project_open_status": op_project_open_status,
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
            if _origin_pid() is None:
                # Origin died mid-op (crash): drop the dead COM object so the
                # next op relaunches, and say so instead of a bare COM error.
                ENGINE.app = None
                msg += (" [Origin process died during the op -- likely "
                        "crashed; it will relaunch on the next op]")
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
