# origin_mcp_server.py -- MCP stdio server on the macOS host.
# Translates MCP tool calls into HTTP POSTs against the origin_api bridge
# running inside the Parallels Windows VM (interactive session, port 8765).
#
# Config (env):
#   ORIGIN_VM_URL      default http://10.211.55.3:8765
#   ORIGIN_API_TOKEN   token; falls back to <repo>/.api_token file
import base64
import json
import os
import sys
import urllib.error
import urllib.request

from mcp.server.fastmcp import FastMCP, Image

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

VM_URL = os.environ.get("ORIGIN_VM_URL", "http://10.211.55.3:8765").rstrip("/")
TOKEN = os.environ.get("ORIGIN_API_TOKEN") or ""
if not TOKEN:
    try:
        with open(os.path.join(REPO, ".api_token")) as f:
            TOKEN = f.read().strip()
    except Exception:
        pass

DEFAULT_TIMEOUT = 240

mcp = FastMCP(
    "origin-plot",
    instructions=(
        "Drive Origin 2021+/2026 inside the Parallels Windows VM to create "
        "publication figures. Typical flow: origin_status -> data_load -> "
        "graph_create -> graph_style -> graph_export (returns the PNG so you "
        "can visually verify, with a blank_check verdict) -> project_save. "
        "Specialized plots: heatmap/contour from a 2-D grid or XYZ triads "
        "(heatmap), error bars via errcol on graph_create/graph_add_plot, "
        "histogram/box/waterfall/stackarea/stackbar via plot_type, verified "
        "linear regression via fit_linear (optionally draws the fit line). "
        "Host paths under /Users/dfan are mapped to the VM automatically. "
        "LabTalk executed here is verified by readback, not by Execute()'s "
        "return value. Verify plots with graph_plots and sheets with "
        "worksheet_stats (never LabTalk `stat` -- it can crash Origin on "
        "damaged projects)."
    ),
)


def _call(op, params, timeout=DEFAULT_TIMEOUT):
    body = json.dumps({"op": op, "params": params}).encode("utf-8")
    req = urllib.request.Request(
        VM_URL + "/cmd", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + TOKEN},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8"))
        except Exception:
            detail = {}
        raise RuntimeError("origin_api HTTP %s: %s" % (e.code, detail)) from e
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(
            "VM (%s) unreachable: %s. Checklist: 1) Parallels VM running and "
            "logged in; 2) guest NIC connected (prlctl set '<vm>' "
            "--device-connect net0); 3) bridge started (see docs/SETUP.md)."
            % (VM_URL, e)) from e


def _require_ok(res):
    if not res.get("ok"):
        raise RuntimeError(json.dumps(res, ensure_ascii=False)[:800])
    return res["data"]


def _blank_stats(png_bytes):
    """Pixel metrics of the central plot region of an exported PNG.
    Catches the "graph saved without renderable plots" class of failure.
    A legend-only page activates ONE quadrant of the plot area; any real
    series (line/scatter/bars spanning the axes) activates >= 2, so the
    verdict counts active quadrants after ignoring the single busiest one.
    Returns metrics plus a `blank` verdict, or {"blank_check":
    "unavailable"} without PIL."""
    try:
        import io
        from PIL import Image as PILImage, ImageStat
        im = PILImage.open(io.BytesIO(png_bytes)).convert("L")
        w, h = im.size
        # crop tuned against the 20 preview exports of 2026-12-03: keeps
        # axis titles/tick labels (outside the axes box) out of the region
        crop = im.crop((int(w * 0.17), int(h * 0.14),
                        int(w * 0.95), int(h * 0.85)))
        st = ImageStat.Stat(crop)
        pixels = list(crop.getdata())
        ink = sum(1 for p in pixels if p < 200) / max(1, len(pixels))
        # 4x3 tile grid -> 2x2 quadrant scores; a legend-only blank page
        # activates ONE quadrant, real data spans >= 2 (validated: the 3
        # blank fig5a previews + broken fig1e -> blank; 16 good + T11 -> not)
        cw, ch = crop.width / 4.0, crop.height / 3.0
        quads = [0] * 4            # TL TR BL BR
        for ty in range(3):
            for tx in range(4):
                tile = crop.crop((int(tx * cw), int(ty * ch),
                                  int((tx + 1) * cw), int((ty + 1) * ch)))
                sd = ImageStat.Stat(tile).stddev[0]
                if sd > 6.0:
                    quads[(1 if ty else 0) * 2 + (1 if tx >= 2 else 0)] += 1
        active_q = [1 if q else 0 for q in quads]
        spread = sum(active_q) - max(active_q)   # ignore the busiest quadrant
        return {"pixel_std": round(st.stddev[0], 2),
                "ink_fraction": round(ink, 4),
                "active_quadrants": sum(active_q),
                "spread_excluding_best": spread,
                "blank": spread == 0}
    except Exception as e:   # noqa: BLE001
        return {"blank_check": "unavailable: %s" % str(e)[:80]}


@mcp.tool()
def origin_status() -> str:
    """Check the Origin bridge: Origin version, running state, active window, recent dialogs."""
    return json.dumps(_require_ok(_call("status", {})), ensure_ascii=False)


@mcp.tool()
def project_new() -> str:
    """Start a new empty Origin project."""
    return json.dumps(_require_ok(_call("project_new", {})), ensure_ascii=False)


@mcp.tool()
def project_open(path: str) -> str:
    """Open an existing Origin project (.opj/.opju). `path` may be a macOS path (/Users/dfan/...).
    Restarts the VM Origin and VERIFIES the requested file actually opened
    (Origin's session restore can race the open -- it retries up to 3x).
    If still in progress after ~45s the tool returns {"status": "opening"};
    call the same tool again with the same path to continue polling."""
    import time as _t
    _require_ok(_call("project_open_begin", {"path": path}))
    st = {}
    deadline = _t.time() + 45
    while _t.time() < deadline:
        _t.sleep(3)
        st = _require_ok(_call("project_open_status", {}))
        stage = st.get("status")
        if stage == "done":
            return json.dumps(st.get("result"), ensure_ascii=False)
        if stage == "failed":
            raise RuntimeError("project_open failed: %s"
                               % json.dumps(st, ensure_ascii=False)[:500])
    return json.dumps({"status": "opening", "stage": st.get("status"),
                       "path": path,
                       "note": "Origin is restarting; call project_open "
                               "again with the SAME path to keep polling "
                               "(an in-flight open of the same file is not "
                               "restarted)"},
                      ensure_ascii=False)


@mcp.tool()
def project_save(path: str) -> str:
    """Save the current Origin project to `path` (.opju). macOS paths are mapped to the VM."""
    return json.dumps(_require_ok(_call("project_save", {"path": path})),
                      ensure_ascii=False)


@mcp.tool()
def project_inventory() -> str:
    """List all worksheets (books) and graph pages in the current Origin project."""
    return json.dumps(_require_ok(_call("project_inventory", {})),
                      ensure_ascii=False)


@mcp.tool()
def data_load(data: list, column_names: list = None) -> str:
    """Create a new worksheet in Origin and fill it with a 2D numeric array `data` (rows of columns). Optional `column_names` sets column Long Names."""
    return json.dumps(_require_ok(_call(
        "data_load", {"data": data, "column_names": column_names or []})),
        ensure_ascii=False)


@mcp.tool()
def data_from_file(path: str) -> str:
    """Import a CSV/TXT (ASCII; also whitespace-delimited .dat) file into a new
    Origin worksheet. `path` may be a macOS path.
    The file is pre-validated: ragged rows are rejected (they import as
    misaligned columns and silently produce blank/flat plots), mixed
    text/numeric columns come back as warnings in the response."""
    return json.dumps(_require_ok(_call("data_from_file", {"path": path})),
                      ensure_ascii=False)


@mcp.tool()
def worksheet_read(book: str, max_rows: int = 50) -> str:
    """Read data back from an Origin worksheet (verification / inspection)."""
    res = _call("worksheet_read", {"book": book,
                                   "r2": max(1, max_rows) - 1})
    data = _require_ok(res)
    if len(data.get("data", [])) > max_rows:
        data["data"] = data["data"][:max_rows]
    return json.dumps(data, ensure_ascii=False)


@mcp.tool()
def graph_create(book: str, ycols: list = None, xcol: int = 1,
                 plot_type: str = "scatter", colors: list = None,
                 width: float = 2, errcol: int = None) -> str:
    """Create a graph from worksheet `book`. `ycols` are Y column numbers (1-based); `plot_type` in {line, scatter, linesym, column, area, histogram, box, waterfall, bar, stackarea, stackbar}. `errcol` = 1-based Y-error column -> the curve gets error bars (plot type becomes the (x,y,err) form; histogram/box ignore it). `colors` (one per ycol, or a single spec) accepts NPG names (npg_red/...), palette indices, or [r,g,b]. `width` = data line width in pt (default 2; ignored for grouped multi-curve plots and scatters). Returns the graph page names."""
    return json.dumps(_require_ok(_call(
        "graph_create", {"book": book, "ycols": ycols or [2], "xcol": xcol,
                         "plot_type": plot_type, "colors": colors,
                         "width": width, "errcol": errcol})),
        ensure_ascii=False)


@mcp.tool()
def graph_add_plot(book: str, graph: str, ycol: int, xcol: int = 1,
                   plot_type: str = "scatter", color=None,
                   width: float = 2, errcol: int = None) -> str:
    """Append a curve to an EXISTING graph layer. `color` is an NPG name (npg_red/npg_cyan/npg_teal/npg_navy/npg_orange/npg_grayblue/npg_mint/npg_crimson/npg_brown/npg_sand/black/gray), an index into that palette, or [r,g,b]. `errcol` = 1-based Y-error column -> error bars on the appended curve. `width` = data line width in pt (default 2)."""
    return json.dumps(_require_ok(_call(
        "graph_add_plot", {"book": book, "graph": graph, "ycol": ycol,
                           "xcol": xcol, "plot_type": plot_type,
                           "color": color, "width": width, "errcol": errcol})),
        ensure_ascii=False)


@mcp.tool()
def heatmap(data: list = None, book: str = None, xcol: int = 1,
            ycol: int = 2, zcol: int = 3, style: str = "contour") -> str:
    """2-D field plot: contour (default) or heatmap. EITHER pass `data` = a 2-D grid array (rows x cols; e.g. potential-energy surface, rate map, dose map) OR pass `book` + `xcol`/`ycol`/`zcol` naming the scan_x / scan_y / value triad columns of a worksheet (common 2-D parameter-scan output). Returns the graph page name."""
    return json.dumps(_require_ok(_call(
        "heatmap", {"data": data, "book": book, "xcol": xcol,
                    "ycol": ycol, "zcol": zcol, "style": style})),
        ensure_ascii=False)


@mcp.tool()
def fit_linear(book: str, xcol: int = 1, ycol: int = 2,
               x_from: float = None, x_to: float = None,
               draw_to: str = None) -> str:
    """Linear regression y = slope*x + intercept on worksheet columns, computed in closed form (verified numbers; not Origin's fit engine). `x_from`/`x_to` restrict the X range (e.g. Arrhenius high-T branch). `draw_to` = an existing graph name -> appends the fit line (>=5-row padded book; 2-row books make plots that never render after save/reopen). Returns slope/intercept/r/r2/n."""
    return json.dumps(_require_ok(_call(
        "fit_linear", {"book": book, "xcol": xcol, "ycol": ycol,
                       "x_from": x_from, "x_to": x_to, "draw_to": draw_to})),
        ensure_ascii=False)


@mcp.tool()
def graph_merge(rows: int = 1, cols: int = 2) -> str:
    """Merge ALL current graph pages into one rows x cols composite page. Create the panels first, then call this."""
    return json.dumps(_require_ok(_call("graph_merge", {"rows": rows,
                                                        "cols": cols})),
                      ensure_ascii=False)


@mcp.tool()
def placeholder_panel(label: str = "structure (not reproducible in Origin)") -> str:
    """Create a blank placeholder panel with a centered label (for VESTA structures, snapshots, migration paths)."""
    return json.dumps(_require_ok(_call("placeholder_panel", {"label": label})),
                      ensure_ascii=False)


@mcp.tool()
def page_delete(names: list) -> str:
    """Delete graph/workbook pages by name (tidy the project before merges)."""
    return json.dumps(_require_ok(_call("page_delete", {"names": names})),
                      ensure_ascii=False)


@mcp.tool()
def graph_style(graph: str = None, x_title: str = None, y_title: str = None,
                x_from: float = None, x_to: float = None,
                y_from: float = None, y_to: float = None,
                legend_text: str = None, legend_x: float = None,
                legend_y: float = None) -> str:
    """Style the active (or named) graph in ONE call: axis titles, axis ranges, legend, legend position. `legend_x`/`legend_y` are in AXIS DATA units (e.g. to park the legend in an empty corner of the data space). Every setting is verified by LabTalk readback and the readback values are returned."""
    params = {k: v for k, v in dict(
        graph=graph, x_title=x_title, y_title=y_title, x_from=x_from,
        x_to=x_to, y_from=y_from, y_to=y_to,
        legend_text=legend_text, legend_x=legend_x,
        legend_y=legend_y).items() if v is not None}
    return json.dumps(_require_ok(_call("graph_style", params)),
                      ensure_ascii=False)


@mcp.tool()
def legend_set(graph: str = None, labels: list = None, columns: int = 1,
               extra_lines: list = None, legend_x: float = None,
               legend_y: float = None) -> str:
    r"""Set a graph legend via the REGENERATION channel (every row renders its swatch). `labels` = [{"book","col","label"}] sets plotted columns' Long Names; `columns`=2 pairs plots per row as `\l(a) %(a) \l(b) %(b)` (two-column layout, auto-labels); `extra_lines` append plain text rows (e.g. style keys); `legend_x`/`legend_y` position the box in AXIS DATA units."""
    return json.dumps(_require_ok(_call(
        "legend_set", {"graph": graph, "labels": labels or [],
                       "columns": columns, "extra_lines": extra_lines or [],
                       "legend_x": legend_x, "legend_y": legend_y})),
        ensure_ascii=False)


@mcp.tool()
def graph_export(graph: str = None, fmt: str = "png",
                 out_dir: str = "/Users/dfan/origin_figs",
                 dpi: int = 600):
    """Export a graph (default: active graph) as png/pdf/tif into `out_dir`.
    PNG is upscaled to `dpi` (default 600, pass dpi=0 to keep native) and the
    DPI metadata is written so Word/PPT insert at the correct physical size.
    The image is returned inline so you can visually verify it. Colors: pass
    NPG palette names via graph_create/graph_add_plot `colors`/`color`."""
    # NOTE: no return annotation on purpose -- the SDK builds a structured
    # output model from `-> str` and then a (Image, str) tuple fails
    # pydantic validation; without it the tuple unfolds into
    # image + text content, which is the documented behavior.
    res = _require_ok(_call("graph_export", {"graph": graph, "fmt": fmt,
                                             "dir": out_dir}))
    if fmt == "png" and res.get("png_base64"):
        import io
        png = base64.b64decode(res.pop("png_base64"))
        res["blank_check"] = _blank_stats(png)
        host_file = res.get("host_file")
        if dpi and dpi > 0 and host_file:
            try:
                from PIL import Image as PILImage
                im = PILImage.open(io.BytesIO(png))
                scale = dpi / 96.0                     # Origin renders at 96 dpi
                if scale > 1.05:
                    im = im.resize((int(im.width * scale),
                                    int(im.height * scale)),
                                   PILImage.LANCZOS)
                im.save(host_file, dpi=(dpi, dpi))
                res["size"] = __import__("os").path.getsize(host_file)
                res["dpi"] = dpi
                with open(host_file, "rb") as f:
                    png = f.read()
            except Exception as e:
                res["dpi_error"] = str(e)[:120]
        meta = json.dumps(res, ensure_ascii=False)
        return Image(data=png), meta
    return json.dumps(res, ensure_ascii=False)


@mcp.tool()
def graph_inspect(graph: str = None) -> str:
    """Read back graph geometry: axis ranges, axis titles, legend (deterministic verification)."""
    return json.dumps(_require_ok(_call("graph_inspect", {"graph": graph})),
                      ensure_ascii=False)


@mcp.tool()
def graph_plots(graph: str = None, with_color: bool = False) -> str:
    """List the dataplots of a graph's active layer: index + dataset name (optionally color). Use to verify plots actually exist after create/append/save+reopen."""
    return json.dumps(_require_ok(_call(
        "graph_plots", {"graph": graph, "with_color": with_color})),
        ensure_ascii=False)


@mcp.tool()
def worksheet_stats(book: str, max_rows: int = 200000) -> str:
    """Per-column stats (n, numeric vs text count, min/max/mean) read safely via COM -- use this instead of LabTalk `stat`, which can crash Origin on damaged projects."""
    return json.dumps(_require_ok(_call(
        "worksheet_stats", {"book": book, "max_rows": max_rows})),
        ensure_ascii=False)


@mcp.tool()
def labtalk(script: str, read: dict = None) -> str:
    """Execute raw LabTalk. Escape hatch for operations not covered by other tools. `read` maps variable names to "num"/"str" to read values back. Destructive commands need care: project is not autosaved."""
    return json.dumps(_require_ok(_call("labtalk",
                                        {"script": script,
                                         "read": read or {}})),
                      ensure_ascii=False)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
