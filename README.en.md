# BC-autocad — AutoCAD MCP Server · BC v1.1.0

[![Release](https://img.shields.io/github/v/release/bucho0110/BC-autocad)](https://github.com/bucho0110/BC-autocad/releases/latest)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6)](#installation)
[![AutoCAD 2021+](https://img.shields.io/badge/AutoCAD-2021%2B-E51050)](#installation)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)](https://www.python.org/downloads/)
[![MCP server](https://img.shields.io/badge/MCP-server-1F6FEB)](https://modelcontextprotocol.io)
[![License: BUCHO Free-of-Charge Public License](https://img.shields.io/badge/license-BUCHO%20Free--of--Charge-lightgrey)](LICENSE)

[한국어](README.md) | **English**

A Windows **AutoCAD MCP** (Model Context Protocol) server that lets AI coding agents — **Claude Code, Antigravity, and Codex** — create, edit, and inspect **DWG** drawings in **AutoCAD** through natural language, using ready-made MCP tools and **AutoLISP**.
It also ships **94 BC commands** that run directly inside AutoCAD without AI, covering **civil engineering** drafting (elevations, terrain, profiles, cross-sections, coordinates, stations, slopes, river sections) and general CAD work (quantities and areas, CAD table ↔ Excel, drawing cleanup, text editing, rebar schedules and checks, layers, a calculator, multi-drawing import, batch plotting, title-block text ↔ Excel).

> The full manual is in Korean ([README.md](README.md)). This page is a summary for English readers. The BC command dialogs and messages are in Korean.

- **70 MCP tools** · **94 BC commands**
- Requirements: Windows · AutoCAD 2021 or later (tested on 2023) · Python 3.10+
- License: BUCHO Free-of-Charge Public License ([LICENSE](LICENSE), Korean and English). Free to use, copy, modify, and redistribute (with the full Korean and English license text, the attribution notice, and a notice of any changes), including for business or organizational work and for paid deliverables made with it. Selling the software or a modified version, distributing either as part of a paid product, or offering paid products or services whose primary value is its functionality requires permission from BUCHO.
- Questions and requests: [Issues](https://github.com/bucho0110/BC-autocad/issues)

> If you find BC-autocad useful in your work, please consider starring this repository. It helps other users discover the project.

## Quick install: ask your AI agent

1. Install Python 3.10 or later (tested on 3.14). On the first installer screen, check **"Add python.exe to PATH"**. Keep the default "tcl/tk and IDLE" option; the BC command dialogs need it.
2. Start AutoCAD and open a drawing.
3. Ask your AI agent (Claude Code, Antigravity, or Codex). Git is not required:
   > Download https://github.com/bucho0110/BC-autocad as a ZIP and install it following the README.
4. When it finishes, restart both AutoCAD and the AI agent.

Chat-only services (claude.ai web, Claude mobile app, ChatGPT, Gemini) cannot download or run installers on your PC, so this method does not work there.

## Examples

Ask the agent the way you would ask a colleague. The agent draws in AutoCAD with the MCP tools and checks the result with a screen capture.

### Example 1: Retaining wall standard section

> Draw an inverted-T retaining wall standard section in a new drawing. Wall height 4.0 m, top thickness 0.3 m, bottom thickness 0.5 m, footing width 3.0 m (toe 0.8 m), footing thickness 0.6 m. Include concrete outlines, dimensions, backfill hatch, main bars (D19@200) and distribution bars for wall and footing, and rebar labels. Choose the remaining values yourself and tell me what you assumed. Capture the screen to check when done.

Result: [`examples/retaining_wall_section.dwg`](examples/retaining_wall_section.dwg)

![Example: inverted-T retaining wall section](examples/retaining_wall_section.png)

### Example 2: River cross-sections from HEC-RAS results

With HEC-RAS steady-flow results for a fictional river (24 sections, 100 m spacing) in a `HEC-RAS` subfolder of the working folder:

> Draw the cross-sections from the river data in the HEC-RAS folder, and add the design flood level and EL scales.

The agent read the `.p01.hdf` result file, drew all 24 sections with one BC command (`BCDCS`), added elevation (EL) scales (`BCDCEM`) and flood-level marks (`BCHWLM`), and checked for overlapping text (none in 702 labels).
Result: [`examples/river_hecras_sections.dwg`](examples/river_hecras_sections.dwg)

<p><img src="examples/river_hecras_sections_all.png" width="60%" alt="All cross-sections"> <img src="examples/river_hecras_sections_detail.png" width="38%" alt="Cross-section detail"></p>

### Why an MCP server?

- Without MCP, an AI can still script AutoCAD, but it has to rediscover the connection and fix errors every time, which is slow and inconsistent.
- MCP gives the AI ready-made tools. Drawing, querying, and screen capture each take one call, and failures come back with a reason.
- BC commands finish multi-step jobs (rebar schedules, profiles, parcel areas) in one call, with the calculation rules built in, so results are consistent.

## Installation

1. Download the ZIP (**Code → Download ZIP**, or the latest [release](https://github.com/bucho0110/BC-autocad/releases)) and extract it anywhere.
2. **Start AutoCAD and open a drawing.**
3. Double-click **`install.cmd`**. It stops with a message if Python is missing or older than 3.10, or if the running AutoCAD is 2020 or older.
4. When the console shows `끝.` ("done"), press any key to close it.
5. **Restart AutoCAD.** Type `BCHELP` on the command line; the command list dialog should open.
6. Restart your AI agent and ask it to "ping bc-autocad".

`install.cmd` (same as `python install\install.py --all`):
- creates a dedicated virtual environment in `%LOCALAPPDATA%\bc-autocad\venv` and installs the dependencies (`mcp`, `pywin32`, `Pillow`, `pypdf`, `fonttools`);
- creates the AutoCAD plug-in bundle so the BC commands load automatically;
- adds the package path to AutoCAD's trusted paths (TRUSTEDPATHS);
- detects and registers installed AI agents (below), backing up any config file before modifying it.

AI agents installing on a user's behalf: if Python 3.10+ is missing, do not install it yourself — tell the user to install it from python.org with "Add python.exe to PATH" and stop. Download the ZIP instead of `git clone`, and run `python install\install.py --all` instead of `install.cmd` (`install.cmd` waits for a key press at the end).

To update, close AutoCAD and your AI agent, delete the old folder, extract the new version, run `install.cmd` again, and restart both. Settings and logs in `%LOCALAPPDATA%\bc-autocad\` are kept.

## Supported AI agents

This is a **local** MCP server that runs on your PC, so it works with local coding agents rather than web or mobile chat apps.

| Vendor | ✅ Works (auto-registered by the installer) | ❌ Does not work |
|---|---|---|
| Anthropic | **Claude Code** (CLI, VS Code extension) | claude.ai web, Claude mobile app |
| Google | **Antigravity** (CLI `agy`, desktop app) | Gemini web and mobile |
| OpenAI | **Codex** (CLI, VS Code extension, desktop app; connection not yet tested) | ChatGPT (web, desktop, and mobile chat apps) |

- As an exception, Claude Desktop also supports local MCP servers, but the installer does not register it automatically.
- The Codex desktop app (a coding agent) works; the ChatGPT desktop app (a chat app) does not, even though both use the same ChatGPT account.
- Check the connection: ask the agent to "ping bc-autocad". A working setup returns `{"ok":true,"dwg":"<drawing>","version":"<AutoCAD version>"}`. If not, ask for `health_check`.
- Use one agent at a time on the same AutoCAD. If AutoCAD is busy with a user command, the server refuses the request instead of interfering; press Esc first.

## BC commands (94)

Run them on the AutoCAD command line with the `BC` prefix (`BCFE`, `BCRET`, `BCMPL`) to avoid colliding with existing shortcuts. Short names (`FE`) can be enabled in `BCHELP`, and `BCOFF` turns them off and restores your original shortcuts. AI agents use them through `skill_list`, `skill_open`, and `skill_run`.

| Group | Category | Commands |
|---|---|---|
| Civil | Elevation (EL) | FE, FW, FEL, CEE, GEL, SLEL, IEL, FPEL, DTIN, TTP |
| Civil | Terrain | CCON (contours from spot heights), WCZ, DCON, CMOB, DSEL, GRP (profile from terrain), CFM (sections from terrain), QCAR (parcel acquisition areas) |
| Civil | Profiles & sections | DRP (profile from an Excel table), DCS, DLS (vertical curves), GSE, CFB, EWT |
| Civil | Coordinates | XY, ZBC, WCD, CEX, RCE, CIM |
| Civil | Alignment & stations | DCP, DCEN, DSTA, STT, GST, DIBC, CST, NUST, MIP, HWLI |
| Civil | Slopes | DSLO, NSLO, DFB, SLL, SLT, CSS, CUT, DRRE |
| Civil | River sections | DCEM, DDGP, RCSE, CSAR, HWLM |
| Drawing | Quantities & tables | CL, QCL, TLAE, HAR, SEAT, DMT, CTE (CAD table → Excel), ETC (Excel → CAD table) |
| Drawing | Cleanup | DDE (duplicates), DOE (overlaps), JJJ, CPL, FTF (missing fonts) |
| Drawing | Editing | XYB, ART, CR, RET (rebar schedule from details), RCHK (rebar cross-check), ADD, CTS, INN, TTE |
| Drawing | Layers | LOL, LOF, LON, OLO, LFR, FRE, LTH, LLO, LUL, ULA, LOE, SCL, CCL |
| Drawing | Utilities | MUIN, CALC, MPL (batch plot) |
| Drawing | Title blocks | MPTE, EMTT, DTC |

Full descriptions are in [README.md §4](README.md#4-bc-명령-94개).

## MCP tools (70)

| Category | Tools |
|---|---|
| Connection & help | `ping`, `get_cad_info`, `health_check`, `guide` |
| Documents | `list_documents`, `activate_document`, `open_drawing`, `save_drawing`, `close_drawing`, `new_drawing`, `get_drawing_info` |
| Layers & text styles | `get_layers`, `set_layer`, `set_active_layer`, `get_text_styles`, `set_text_style` |
| Query | `get_entities`, `get_entity`, `count_entities`, `find_entities`, `get_entities_by_handles`, `find_text` |
| Precise query (read-only) | `get_geometry`, `get_xrefs`, `get_layouts`, `find_text_overlaps` |
| Drawing | `create_line`, `create_polyline`, `create_rectangle`, `create_circle`, `create_arc`, `create_ellipse`, `create_text`, `create_mtext`, `create_hatch`, `create_dimension`, `create_leader`, `create_line_batch` |
| Blocks | `get_blocks`, `create_block`, `insert_block`, `get_block_attributes`, `set_block_attribute` |
| Editing | `modify_entity`, `delete_entity`, `move_entity`, `copy_entity`, `rotate_entity`, `scale_entity`, `mirror_entity`, `offset_entity`, `array_linear`, `array_polar` |
| Batch editing | `delete_entities`, `move_entities`, `copy_entities` |
| Undo | `undo`, `redo` |
| LISP & commands | `run_lisp`, `send_command`, `cancel_command` |
| View & capture | `capture_view`, `zoom_extents`, `zoom_window`, `regen` |
| Background drawing | `build_drawing_background` (creates a new DWG with headless AutoCAD Core Console and a PNG preview, without touching your open AutoCAD) |
| BC commands | `skill_list`, `skill_open`, `skill_run` |
| Bug report | `bug_report` (collects versions, settings, error text, and recent logs; masks user folder paths, user and computer names, and drawing file names, and collects no drawing content) |

Each drawing or editing call is one UNDO step. IntelliCAD-based CAD (`Icad.Application`) can use the MCP tools by setting `BC_CAD_PROGID=Icad.Application` (tested on one IntelliCAD-based product); BC commands and `build_drawing_background` are AutoCAD-only.

## Troubleshooting

| Symptom | What to do |
|---|---|
| Installer says Python is not installed | Install Python with "Add python.exe to PATH"; `python --version` must work in `cmd`. |
| `BCFE` is an unknown command | Make sure `install.cmd` finished, then fully restart AutoCAD. Check that `APPAUTOLOAD` is not 0. |
| Command-line messages are garbled or loading hangs | Check that `LISPSYS` is `1`. With `0` (legacy LISP engine), AutoCAD cannot read the UTF-8 `.lsp` files; set it to `1` and restart AutoCAD. MCP use is not affected. |
| Korean text shows as `?` | Text style issue, not data loss. Assign a Korean font (e.g. Malgun Gothic) with `STYLE`. |
| `bc-autocad` missing in `/mcp` | Restart the agent. If you installed the agent later, run `install.cmd` again. |
| Server cannot find a running AutoCAD | Start AutoCAD. Run both AutoCAD and the agent as a standard user (not one as administrator). |

To report a problem, open an [Issue](https://github.com/bucho0110/BC-autocad/issues). If you use an AI agent, ask it to run `bug_report` (or "make a BC-autocad bug report"), review the output, and attach it.

## Glama listing

BC-autocad is listed on [Glama](https://glama.ai/mcp/servers/bucho0110/BC-autocad), an MCP server directory. Before installing, you can browse all 70 MCP tools and their parameters and check Glama's inspection scores.
Glama's [MCP Inspector](https://glama.ai/mcp/inspector) can connect to the server, list its tools, and run the few tools that do not need AutoCAD, such as `guide` and `skill_list`. The drawing tools require a running AutoCAD instance on Windows, so install BC-autocad locally to use them.

## Development

File layout, tests, and AutoCAD verification notes: [docs/개발노트.md](docs/개발노트.md) (Korean).
