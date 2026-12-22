# tests/test_mcp_stdio.py -- end-to-end MCP stdio handshake test.
# Connects to host/origin_mcp_server.py as an MCP client, lists tools,
# and calls origin_status + a full mini plotting flow.
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = "/Users/dfan/Codes/origin-vm-mcp"


async def main():
    params = StdioServerParameters(
        command=sys.executable,
        args=[REPO + "/host/origin_mcp_server.py"],
        env={"ORIGIN_VM_URL": "http://10.211.55.3:8765"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print("TOOLS(%d): %s" % (len(names), ", ".join(names)))
            # every documented tool must actually be registered (a bare
            # function without @mcp.tool() is invisible to agents -- the
            # legend_set regression of 2026-12-04)
            expected = {"origin_status", "project_new", "project_open",
                        "project_save", "project_inventory", "data_load",
                        "data_from_file", "worksheet_read", "worksheet_stats",
                        "graph_create", "graph_add_plot", "graph_style",
                        "publication_style",
                        "graph_export", "graph_plots", "graph_inspect",
                        "figure_audit", "legend_set", "heatmap", "heatmap_style", "fit_linear", "graph_merge",
                        "placeholder_panel", "page_delete", "labtalk"}
            missing = expected - set(names)
            assert not missing, "tools missing from registration: %s" % missing

            res = await session.call_tool("origin_status", {})
            print("STATUS:", res.content[0].text[:200])

            res = await session.call_tool("data_load", {
                "data": [[i, (i - 5) ** 2] for i in range(1, 10)],
                "column_names": ["x", "y"]})
            book = json.loads(res.content[0].text)["book"]
            print("BOOK:", book)

            res = await session.call_tool("graph_create", {
                "book": book, "ycols": [2], "xcol": 1,
                "plot_type": "linesym"})
            print("GRAPH:", res.content[0].text[:150])

            res = await session.call_tool("graph_style", {
                "x_title": "x", "y_title": "y", "legend_text": "parabola"})
            print("STYLE:", res.content[0].text[:200])

            res = await session.call_tool("graph_export", {
                "fmt": "png", "out_dir": "/Users/dfan/origin_figs"})
            kinds = [c.type for c in res.content]
            print("EXPORT content kinds:", kinds)
            meta = [c.text for c in res.content if c.type == "text"]
            if meta:
                print("EXPORT meta:", meta[0][:200])
            print("MCP_E2E_OK")


if __name__ == "__main__":
    asyncio.run(main())
