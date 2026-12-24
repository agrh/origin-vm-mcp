# origin-vm-mcp

**让 AI Agent 驱动 Windows 虚拟机里的 Origin（支持 2021+，实测 2026）——在 macOS 或 Linux 上——产出期刊级科研图，交付可继续编辑的 `.opju` 工程。**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Origin](https://img.shields.io/badge/Origin-2021%2B%20(2026%20tested)-blue)](https://www.originlab.com/)
![Python](https://img.shields.io/badge/Python-3.10%2B%20%7C%203.12%20guest-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/host-macOS%20%7C%20Linux-black?logo=apple&logoColor=white)
![Guest](https://img.shields.io/badge/guest-Windows%2011%20%2B%20Parallels-0078D4?logo=parallels&logoColor=white)
![Protocol](https://img.shields.io/badge/protocol-MCP-8A2BE2)
![Export](https://img.shields.io/badge/export-PNG%20600dpi%20%7C%20PDF%20%7C%20TIF-2EA043)
![Style](https://img.shields.io/badge/default%20style-NPG%20%2F%20Nature-E64B35)
![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)

**[中文](README.zh-CN.md) | [English](README.md)**

`origin-vm-mcp` 是一个 [MCP](https://modelcontextprotocol.io) 服务器，让 Claude Code、Codex、ZCode、OpenCode、DeepSeek Harness（或任何 MCP 客户端）驱动运行在 Windows Parallels 虚拟机里的 **OriginLab Origin** 绘图，而 Agent 工作在 macOS/Linux 上。数据经共享文件夹进入虚拟机，图像以**内嵌 PNG 形式返回给 Agent 目检**，每张图同时交付可继续编辑的 Origin 工程。

## 演示

![origin-vm-mcp demo GIF](docs/media/origin-vm-mcp-demo.gif)

*端到端演示（GIF 自动播放，源自 4K 原片）：一句指令让 Claude Code 驱动 Parallels
VM 里的 Origin——数据导入、group plot NPG 配色、600 dpi 导出、可编辑 `.opju`
保存回共享文件夹。高分辨率视频：
[4K UHD](docs/media/origin-vm-mcp-demo-4k.mp4)。*

---

为做计算模拟的同行打造（不限方法与领域）：第一性原理/机器学习势（parity、EOS、声子、RDF/MSD、应力–应变、NEB、GCMC 等温线、PXRD、能带/DOS）、分子动力学与光谱（瀑布堆叠谱）、化学反应动力学（误差棒曲线、Arrhenius 拟合）、统计采样（直方图/箱线图）、二维参数扫描（等高线/热图）……只要你要画"期刊要的图"，工具就是通用的——完整实战示例见 [examples/](examples/)。

---

## 为什么

Origin 能产出审稿人和合作者期待的期刊级、完全可编辑的图——当交付物是 `.opju` 工程时 matplotlib 无法替代。但 Origin 只能跑在 Windows 上，而且它的 COM 自动化接口出了名的脆弱（绑定会话、弹窗即挂、异步导入）。本项目把全部踩坑经验封装为：

- 一个**零依赖 guest 桥**（标准库 HTTP + pywin32），在 VM 内驯服 Origin；
- 一个**宿主侧 MCP 服务器**（单文件），任何 MCP 客户端都能启动；
- 以及一套**开箱即用的默认样式**（NPG / Nature 配色与期刊规范），用户随时可以覆盖。

## 架构

```
macOS / Linux 宿主                                Windows 虚拟机 (10.211.55.x)
┌────────────────────────────┐   HTTP (token)  ┌────────────────────────────────┐
│ MCP 客户端 (Claude Code,   │ ───────────────▶│ guest/origin_api.py            │
│ Codex, ZCode, OpenCode…)   │                 │  · 标准库 http.server, :8765   │
│        │ stdio             │ ◀───────────────│  · 进程级弹窗看门狗            │
│ host/origin_mcp_server.py  │   JSON + PNG    │  · 异步导入轮询                │
│  (mcp SDK, Python≥3.10)    │                 │  ── COM ──▶ Origin 2021+/2026  │
└────────────────────────────┘                 └────────────────────────────────┘
        数据与导出经 Parallels 共享文件夹（\\Mac\Home ↔ /Users/…）双向流转
```

设计决策与被迫如此处理的 Origin COM 疑难杂症记录在下方「排错速查」表格与「已验证 LabTalk 惯用法」章节中（ROT 型 COM、弹窗看门狗、异步 `impasc`、数据集名配色等）。

## 环境要求

| 组件 | 宿主（macOS/Linux） | 虚拟机（Windows） |
|---|---|---|
| Origin | — | **2021 或更新**（实测 2026 b10.3） |
| Python | ≥ 3.10，装 `mcp>=1.2,<2`、`pillow`、`numpy`、`pymupdf`（图件 QA，见 `requirements-figure-qa.txt`）；真 600 dpi PNG 还需 Poppler（`pdftoppm`） | 3.9–3.12（Windows-on-ARM 上原生 ARM64 体验极佳），装 `pywin32` |
| 虚拟化 | Parallels Desktop（任意版本） | 已装 Parallels Tools，用户已登录桌面会话 |
| 网络 | 宿主可达 guest（默认 `http://10.211.55.3:8765`） | TCP 8765 对宿主子网开放 |

> **为什么需要虚拟机？** Origin 的 COM 服务器只能运行在交互式 Windows 桌面会话中，无法跨操作系统访问。VM + guest 内 HTTP 桥是从 macOS/Linux 驱动它的唯一稳健方式。同一座桥在**不使用虚拟机**的纯 Windows 机器上也能工作（把宿主指向 `http://localhost:8765` 即可）。

## 用 AI Agent 安装（推荐）

整套安装都有脚本，最快的路径是**让你的编程 Agent 代劳**。
前提清单（诚实版）：

1. MacBook 已联网；
2. 已安装 [Parallels Desktop](https://www.parallels.com/) 和 Windows 11 虚拟机，Parallels Tools 已装、用户已登录桌面会话；
3. **虚拟机里已安装并激活 Origin 2021 或更新版本**；
4. 虚拟机与宿主都能访问互联网。

先安装任意一款编程 Agent（它们都能驱动下面的流程）：

| Agent | GitHub |
|---|---|
| Claude Code | https://github.com/anthropics/claude-code |
| OpenAI Codex CLI | https://github.com/openai/codex |
| OpenCode | https://github.com/sst/opencode |
| Gemini CLI | https://github.com/google-gemini/gemini-cli |
| ZCode / DeepSeek Harness | 国内发行的 MCP 客户端；任何支持 stdio MCP 的客户端均可 |

然后把这段 prompt 粘贴给 Agent（把 `<VM 名>` 换成你的虚拟机名）：

```text
请按照 https://github.com/agrh/origin-vm-mcp 的 README 安装 origin-vm-mcp：

1. 宿主侧：克隆仓库到 ~/Codes/origin-vm-mcp，创建 Python 3.10+ venv，
   pip install "mcp>=1.2,<2" pillow numpy -r requirements-figure-qa.txt，并在 .api_token 生成一个 token。
2. 虚拟机侧：我的 Parallels 虚拟机名叫 "<VM 名>"（用 prlctl list --all 查询）。
   通过 `prlctl exec "<VM 名>" cmd /c ...` 把共享文件夹里的 guest/install.ps1 与
   guest/origin_api.py 复制进虚拟机，并以管理员 PowerShell 运行 install.ps1
   （环境变量 ORIGIN_API_TOKEN 设为我的 token）。脚本会自动找到最新版 Origin、
   按需安装 Python 与 pywin32、为 Parallels 子网放行 TCP 8765、注册 OriginAPI
   登录任务。
3. 回读 guest IP 与 token，然后把本客户端配置为通过 stdio 启动
   host/origin_mcp_server.py（环境变量 ORIGIN_VM_URL 指向我的 guest IP）。
4. 用 host/origin_vm.py doctor 做端到端验证并画一张小测试图，
   如实报告任何失败。
```

如果你更喜欢亲自动手，下面是完整的手动流程。

## Quick start（手动安装）

### 1. 虚拟机侧（Windows）——一条命令

把本仓库放进虚拟机可见的位置（或经 Parallels 共享文件夹暴露），然后在**管理员 PowerShell** 里：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File guest\install.ps1
```

安装脚本会：
1. 找到已安装的最新版 Origin（要求 2021+）；
2. 按需静默安装 Python 3.12（Windows-on-ARM 上为原生 ARM64，无仿真）；
3. pip 安装 `pywin32` + `pillow`；
4. 生成并保存 API token（也可用环境变量 `ORIGIN_API_TOKEN` 传入）；
5. 在 Windows 防火墙为 Parallels 子网放行 TCP 8765；
6. 注册**登录计划任务** `OriginAPI`，以 `pythonw` 无窗口方式在交互会话内运行桥服务——Origin 的 COM 服务器无法跨越会话边界，必须如此。

脚本最后会打印 guest IP、端口与 token。可重复执行（幂等）。

### 2. 宿主侧（macOS/Linux）

```bash
git clone https://github.com/agrh/origin-vm-mcp.git
cd origin-vm-mcp
python3 -m venv .venv
.venv/bin/pip install "mcp>=1.2,<2" pillow numpy -r requirements-figure-qa.txt
brew install poppler    # pdftoppm：把矢量 PDF 栅格化成真 600 dpi PNG
python3 -c 'import secrets;print(secrets.token_hex(16))' > .api_token
# 把同一个 token 放进虚拟机（guest\install.ps1 或 C:\OriginProbe\api_token）
```

自检：

```bash
curl -s -H "Authorization: Bearer $(cat .api_token)" http://10.211.55.3:8765/health
# {"status": "ok", "origin_running": true, ...}
```

### 3. 接入你的 MCP 客户端

**Claude Code**

```bash
claude mcp add origin-plot -s user -- \
  /path/to/origin-vm-mcp/.venv/bin/python \
  /path/to/origin-vm-mcp/host/origin_mcp_server.py
```

**Codex**（`~/.codex/config.toml`）

```toml
[mcp_servers.origin-plot]
command = "/path/to/origin-vm-mcp/.venv/bin/python"
args = ["/path/to/origin-vm-mcp/host/origin_mcp_server.py"]
startup_timeout_sec = 60
```

**ZCode**（`~/.zcode/cli/config.json`）

```json
{
  "mcp": {
    "servers": {
      "origin-plot": {
        "type": "stdio",
        "command": "/path/to/origin-vm-mcp/.venv/bin/python",
        "args": ["/path/to/origin-vm-mcp/host/origin_mcp_server.py"],
        "env": { "ORIGIN_VM_URL": "http://10.211.55.3:8765" },
        "timeoutMs": 60000
      }
    }
  }
}
```

**OpenCode**（`opencode.jsonc`）

```jsonc
{ "mcp": { "origin-plot": {
    "type": "local",
    "command": ["/path/to/origin-vm-mcp/.venv/bin/python",
                "/path/to/origin-vm-mcp/host/origin_mcp_server.py"] } } }
```

**DeepSeek Harness** — 在 `cordis.patch.yml` 注册同一 stdio 命令，设置 `failOnStartupError: false`、`toolCallTimeoutMs: 300000`。

宿主服务器读取 `ORIGIN_VM_URL`（默认 `http://10.211.55.3:8765`）与 `ORIGIN_API_TOKEN`（或仓库旁的 `.api_token` 文件）。

## Agent 可用的工具

| 工具 | 用途 |
|---|---|
| `origin_status` | Origin 版本/构建、活动窗口、已装版本、近期弹窗 |
| `project_new` / `project_open` / `project_save` | 工程生命周期（`.opju`）；`project_open` 走原生 argv 启动路径，并**校验打开的确实是所请求的文件**（会话恢复抢局自动重试），未完成时返回 `{"status": "opening"}`，重调同一工具继续轮询（macOS 路径自动映射进 VM） |
| `project_inventory` | 列出工作簿与图页 |
| `data_load` | 用二维数组建工作表（PutWorksheet 通路） |
| `data_from_file` | 导入 CSV/TXT（含空白分隔的 `.dat`），带行数完整轮询；**拒绝错列数（ragged）CSV**（错位列会静默画出空白/平线图），混合文本/数字列与"引号内含换行"（impasc 会截断）给警告 |
| `worksheet_read` | 回读数据用于校验 |
| `worksheet_stats` | 列级统计（n/数值/文本/min/max/mean），走 COM 读取——损坏工程上安全（LabTalk `stat` 会崩 Origin） |
| `graph_create` | 绘制列；`plot_type` line/scatter/linesym/column/area/histogram/box/waterfall/bar/stackarea/stackbar；`errcol` 给曲线加 Y 误差棒；`symbol_shape`（形状名 / 代码 0-7 / `"auto"` = 每条曲线自动分配不同形状）+ `symbol_size`（pt）；请求 colors 或符号时多曲线改走逐线绘制路径（逐线样式生效） |
| `graph_add_plot` | 向已有图页追加曲线（`errcol`、`symbol_shape`、`symbol_size` 同样支持） |
| `heatmap` | 二维场图：等高线/热图——直接传二维网格数组，或传工作表的 x/y/z 三列（二维参数扫描的常见输出）。文本 X/Y 列会成为分类轴（精确网格单元）；`label` 设置图上标注的数据标识（如 `"Z"`），`template` 选择 Origin 图模板（如 `Heat_Map_With_Labels` 生成带数值标注的热图） |
| `heatmap_style` | 设置热图/等高线样式：`palette`（.pal 文件）、`zmin`/`zmax`、显式色带边界 `levels`（非线性色标，如 matplotlib TwoSlopeNorm）、单元格标注 `label_form`/`label_size`，以及 Origin `Spectrum1` 色标控制（标题、字号/小数位、自定义刻度、色条宽度/间距/位置）；全部回读校验 |
| `fit_linear` | 闭式线性回归（返回 slope/intercept/r²/n，可用 `x_from`/`x_to` 限定区间，如 Arrhenius 高温段）；`draw_to` 把拟合线画进已有图页（≥5 行补齐书，避免保存后不渲染） |
| `fit_curve` | 基于 Origin NLF 引擎的非线性最小二乘：gauss/lorentz/voigt/lognormal/sine、expdec1/expdec2/expgrow1、boltzmann/logistic/hill、allometric1（Freundlich 等温线）。返回参数值 + 标准误差 + r²/adj_r²/ssr/dof/rmse 与 `converged`（未收敛的参数不可作为结果报告）；`p0` 按规范参数名给初值，`errcol` 仪器加权，`x_from`/`x_to` 限定拟合窗口，`draw_to` 把拟合曲线画成深红线 |
| `graph_style` | 四边框（`frame="box"`，默认）、轴标题、范围、图例——每项设置都经 **LabTalk 回读验证** |
| `publication_style` | 一次调用完成期刊风格：轴标题/刻度/图例字号、主次刻度间隔、逐曲线线宽（**单位 point**，内部换算为 Origin `set -w` 单位）、四边框（`box=0` 去除边框）、`tick_dir`（in/out/both）、`font`（字族——走数字字体 ID，2026 上 `font$` 字符串只写不可读）、可选 `page_width_cm`/`page_height_cm`（解除 `page.kar` 比例锁定并在 printer dots 下设置 `page.width/height`）；全部回读校验 |
| `graph_export` | PNG 内嵌返回 + pdf/tif；**真 600 dpi**（Origin 导出矢量 PDF，宿主机用 `pdftoppm` 栅格化）；`out_dir` 必须在 `/Users/<user>` 下；`blank_check` 之外新增**最终 PDF 碰撞审计**（文字/文字、文字/曲线、文字/边框、越界）。失败默认阻止交付并写 overlay PDF；`allow_failed_audit=True` 仅用于调试 |
| `figure_audit` | 用 vendored Apache-2.0 检查器审计任意最终 PDF；可写 overlay；strict 模式把 WARN 也视为阻断 |
| `graph_export_all` | 批量预览：把当前工程的所有图页导出到 `out_dir`（逐图 JSON：ok/size/`blank_check`，不内嵌图片）；交付图仍走 `graph_export` 的审计闸门 |
| `graph_plots` | 列出图页的 dataplot（序号+数据集名）——建图/追加/保存重开后的在图校验 |
| `legend_set` | 经重生成通道重建图例（每行都有 swatch）：列标签、1/2 列配对（`\l(n) %(n)` 自动标签）、附加注记行、数据坐标定位 |
| `graph_inspect` | 轴/标题/图例/四边框状态/图层几何的确定性回读 |
| `graph_merge`、`placeholder_panel`、`page_delete` | 合成图与整理；`graph_merge(rows, cols, gap_mm=4)` 使用 Origin 的 `row`/`col` + 毫米间距选项，并回读验证图层不相叠/不相贴 |
| `labtalk` | 逃生舱，`read` 映射用于已验证回读 |

### 用户控制与默认值

配色默认使用 **NPG / Nature 色板**（`npg_red #E64B35, npg_cyan #4DBBD5, npg_teal #00A087, npg_navy #3C5488, …`），但**最终决定权在用户**：任何绘图工具都可传 `colors=["npg_navy","npg_orange"]`、色板名、索引或 `[r,g,b]`。字体/字号/线宽继承 Origin 模板——如需期刊主题可在 Origin 中事后套用。

导出默认 **600 dpi PNG**：Origin 先导出矢量 PDF，宿主机再用 `pdftoppm` 栅格化，像素是真正的 600 dpi（不是位图放大）。`dpi=0` 保留原生，或选 `pdf`/`tif`。

线宽统一用 **point** 传（`width=` / `line_width_pt=`），内部按 `500 × pt` 换算成 Origin 的 `set -w` 单位（在 Origin 2026 上按 `layer.plotN.line.width` 回读与导出 PDF 描边宽度重新标定：`w=700 → 1.4 pt → 1.44 pt` 描边）。

## 实战示例

`examples/` 是覆盖主要模拟图族的**合成**数据自包含演示（parity、EOS、声子、
RDF、MSD、NEB、等温线、PXRD、训练损失、选择性、动力学/Arrhenius 拟合、
瀑布叠谱、直方图/箱线采样、二维扫描）：

```bash
python examples/make_demo_data.py                # 生成合成 CSV（numpy）
python examples/plot_demo.py                     # 对全部数据集驱动 Origin
python examples/plot_demo.py --only eos,kinetics # 或只跑子集
```

每个配方都是基于公共工具的短函数（`data_from_file` -> `graph_create`/`heatmap`/
`fit_linear` -> `graph_style` -> `graph_export` -> `project_save`）——复制一份
改成你自己的数据即可。图片输出在 `examples/figures/<name>/`，工程在
`examples/figures/demo.opju`。

## 排错速查

| 症状 | 原因 | 修复 |
|---|---|---|
| `VM (…8765) unreachable` | VM 暂停 / 网卡断开 / 桥未启动 | `prlctl resume "<vm>"`；`prlctl set "<vm>" --device-connect net0`；`schtasks /run /tn OriginAPI` |
| COM 调用超时、`worker_busy_s` 增长 | 模态对话框阻塞 Origin | 看门狗自动关闭；看 `/health` 的 `dialogs_recent`；重跑 `host/origin_vm.py deploy` 重启桥 |
| 曲线黑色/颜色错误 | 早于 2026-11-29 的版本 | 升级到 ≥ `e733ebe`（显式数据集名配色） |
| CSV 导入后曲线平/截断 | 导入未完成即绘图 | 升级到 ≥ `e733ebe`（行数轮询） |
| `merge_graph` 失败（>4 页） | Origin X-Function 限制 | 单页导出回退（驱动自动处理） |
| 结构图位置空白 | 文本对象 COM 不可达 | 有意占位——在 Word/PPT 中拼装 |

## 已知限制

- Origin COM 绑定交互会话：桥必须运行在已登录的桌面会话内（计划任务已处理）。RDP/注销会中断。
- 部分构建上**追加**曲线的逐曲线配色不可靠（首曲线总是正确）；全数字 `data_load` 通路的配色可靠。
- 子文件夹内的图页可能无法用短名寻址（`/Folder1/` 下的 `Graph7`）——保持图页在工程根目录。
- LabTalk 弹窗会永久挂起 COM；看门狗会关闭它们，但请避免产生弹窗的命令（`type -n`、交互式 X-Function）。

## 仓库结构

```
guest/    VM 侧桥：origin_api.py（标准库 HTTP + pywin32）、install.ps1
host/     MCP 服务器（origin_mcp_server.py）+ origin_vm.py 助手（doctor/up/deploy）
examples/ 覆盖全部图族的合成示例数据 + 演示驱动（make_demo_data.py、plot_demo.py）
skill/    origin-plot agent skill（使用工作流 + MLIP 图族配方）
tests/    MCP stdio 端到端测试、离线单元测试（含 figure QA）、18 用例健壮性套件
docs/     SETUP 手册、各客户端配置
```

## 许可证

MIT — 见 [LICENSE](LICENSE)。OriginLab Origin 为商业软件需单独授权；本项目与 OriginLab 无隶属关系。
