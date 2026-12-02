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
        "Drive Origin 2018 inside the Parallels Windows VM to create publication "
        "figures. Typical flow: origin_status -> data_load -> graph_create -> "
        "graph_style -> graph_export (returns the PNG so you can visually verify) "
        "-> project_save. Host paths under /Users/dfan are mapped to the VM "
        "automatically. LabTalk executed here is verified by readback, not by "
        "Execute()'s return value."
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
    """Open an existing Origin project (.opj/.opju). `path` may be a macOS path (/Users/dfan/...)."""
    return json.dumps(_require_ok(_call("project_open", {"path": path})),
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
    """Import a CSV/TXT/XLSX file into a new Origin worksheet. `path` may be a macOS path."""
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
                 plot_type: str = "scatter", colors: list = None) -> str:
    """Create a graph from worksheet `book`. `ycols` are Y column numbers (1-based); `plot_type` in {line, scatter, linesym, column, area}. `colors` (one per ycol, or a single spec) accepts NPG names (npg_red/...), palette indices, or [r,g,b]. Returns the graph page names."""
    return json.dumps(_require_ok(_call(
        "graph_create", {"book": book, "ycols": ycols or [2], "xcol": xcol,
                         "plot_type": plot_type, "colors": colors})),
        ensure_ascii=False)


@mcp.tool()
def graph_add_plot(book: str, graph: str, ycol: int, xcol: int = 1,
                   plot_type: str = "scatter", color=None) -> str:
    """Append a curve to an EXISTING graph layer. `color` is an NPG name (npg_red/npg_cyan/npg_teal/npg_navy/npg_orange/npg_grayblue/npg_mint/npg_crimson/npg_brown/npg_sand/black/gray), an index into that palette, or [r,g,b]."""
    return json.dumps(_require_ok(_call(
        "graph_add_plot", {"book": book, "graph": graph, "ycol": ycol,
                           "xcol": xcol, "plot_type": plot_type,
                           "color": color})), ensure_ascii=False)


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
                legend_text: str = None) -> str:
    """Style the active (or named) graph in ONE call: axis titles, axis ranges, legend. Every setting is verified by LabTalk readback and the readback values are returned."""
    params = {k: v for k, v in dict(
        graph=graph, x_title=x_title, y_title=y_title, x_from=x_from,
        x_to=x_to, y_from=y_from, y_to=y_to,
        legend_text=legend_text).items() if v is not None}
    return json.dumps(_require_ok(_call("graph_style", params)),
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
