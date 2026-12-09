# TD4LLMs

Export your TouchDesigner network to JSON so LLMs can understand your project.

TD4LLMs serializes your entire TD network — operators, parameters, connections, and hierarchy — into a structured JSON file. Feed it to Claude, ChatGPT, or any LLM to get help debugging, documenting, or extending your TouchDesigner projects.

## Why?

TouchDesigner's `.toe` files are binary — LLMs can't read them. TD4LLMs bridges that gap by exporting a complete, human-readable representation of your network that gives an LLM full context about your project's structure.

## Quick Start

1. Paste `export_network.py` into a Text DAT named `export_network`, inside the COMP you want to export.
2. Run it: right-click the DAT and choose **Run Script**, or select it and press Cmd/Ctrl+R.
3. Next to your `.toe` file you'll find `<project>_network_export.json` and a `<project>_network_export_files/` folder. Start with `00_README.md` in that folder.
4. Point your LLM at those files, or paste the JSON into the conversation.

The script only reads the network. It never changes parameters, DATs, storage or flags.

To re-export on every save, paste `export_on_save.py` into an Execute DAT named `export_on_save` beside the exporter, and turn on its project-save callback.

## What Gets Exported

- **Operator tree** — paths, types, families, wiring (including which In/Out op sits behind each COMP connector), flags and node positions, recursing into COMPs (`MAX_DEPTH`, default 10)
- **Parameters** — non-default values, expressions, binds and exports, and custom parameters with their pages
- **DATs and CHOPs** — DAT text and tables, and CHOP channel samples. Large ones go to sidecar files rather than being truncated.
- **Diagnostics** — one list sorted by severity:
  - TouchDesigner's errors and warnings, with the wired nodes downstream of each, across COMP boundaries
  - parameter expressions that fail
  - references to operators or parameters that don't exist
  - Python syntax errors and never-assigned names in script DATs
  - missing files, bypassed nodes and slow cooks
  - nodes that have never cooked
- **Relationship graph** — a top-level `graph` listing every wire and resolved reference as `[kind, from, to, detail]` rows, so the flow can be traced without walking the tree
- **References** — what each node depends on (`op(...)`, `parent.Shortcut`, OP parameters, CHOP exports) and what depends on it
- **Annotations** — comments and network boxes, and which nodes each one encloses
- **Changes since the previous export** — nodes added, removed, renamed or changed, and problems that are new or fixed
- **For large projects** — `01_index.json` maps each COMP (size, families, problems inside). It also has a count of the whole export by operator type, and the connections that cross between top-level COMPs. `02_connections.tsv` lists the graph one edge per line, for grep. A JSON over 1 MB is split into per-COMP part files.

## Example

[`example_network_export.json`](example_network_export.json) and its [`example_network_export_files/`](example_network_export_files/) folder are an export of TouchDesigner's default new project, saved as `example.toe`, with the default options. Start with [`00_README.md`](example_network_export_files/00_README.md), as an LLM would. `projectFolder` has been replaced with a placeholder.

## Configuration

The options are at the top of `export_network.py`, each with a comment. The main ones:

- **`START_PATH`** — the root to export: `".."` is the COMP holding the script (default), `"/"` is the whole project
- **`MAX_DEPTH`** — how many COMP levels to recurse into (default 10)
- **`EXCLUDE_PATHS` / `INCLUDE_ONLY`** — glob patterns that leave subtrees out, or limit full detail to some
- **`SKIP_SYSTEM_COMPS` / `SYSTEM_COMPS`** — leave out TouchDesigner's own COMPs (default `/sys`, `/ui` and `/local`); the export still counts the operators in them. `/local` holds TD's timeline, MIDI and variables, so take it out of the list only if you keep your own operators there
- **`INCLUDE_DEFAULTS`** — also export parameters at their default value
- **`COMPARE_WITH_PREVIOUS`** — summarise changes since the last export
- **`OUTPUT_MODE`** — `full` (default); `compact`, the same information in fewer tokens (no indentation, constant parameters as bare values); or `summary`, structure and problems only (no parameters, DAT content or CHOP samples)
- **`OUTPUT_FORMAT`** — `json` (default), or `jsonl` with one node per line, which is easy to grep. Line 1 holds `meta` and `graph`.
- **`WRITE_GRAPH`** — add the top-level relationship graph (default on)
- **`WRITE_CONNECTIONS_TSV`** — also write the graph to `02_connections.tsv` (default on)

## Generate Network Overview

Turn your export into a markdown overview that Claude Code (or any LLM) can use as context:

```bash
# Generate TD_NETWORK.md (default output). For show.toe the export is show_network_export.json
python generate_network_summary.py show_network_export.json

# Also add a reference in CLAUDE.md so Claude Code picks it up
python generate_network_summary.py show_network_export.json --update-claude-md
```

This writes `TD_NETWORK.md` with the operator tree, signal flows, key parameters, and family reference. The `--update-claude-md` flag adds a one-liner to your `CLAUDE.md` pointing to it.

### Options

```bash
# Print to stdout instead of a file
python generate_network_summary.py show_network_export.json --stdout

# Custom output path
python generate_network_summary.py show_network_export.json -o my_network.md

# Control tree depth (default: 3 levels)
python generate_network_summary.py show_network_export.json --tree-depth 4

# Limit parameter entries (default: 20)
python generate_network_summary.py show_network_export.json --max-params 10

# Use a custom template
python generate_network_summary.py show_network_export.json --template my_template.md
```

### Custom Templates

Create a markdown file with these placeholders:

- `{overview}` -- operator counts, families, common types
- `{diagnostics}` -- errors and warnings the export found (current format only)
- `{tree}` -- indented operator tree
- `{containers}` -- top-level container summary
- `{signal_flows}` -- signal flow hub analysis
- `{parameters}` -- key non-default parameters
- `{family_reference}` -- operator family descriptions

### Programmatic Usage

```python
from generate_network_summary import generate, update_claude_md

md = generate('show_network_export.json', tree_depth=4, max_params=10)
with open('TD_NETWORK.md', 'w') as f:
    f.write(md)

# Optionally add reference to CLAUDE.md
update_claude_md()
```

## Requirements

- TouchDesigner 099 for `export_network.py` (tested on 2025.33230, 2025.33500 and 2025.33550, macOS)
- Python 3.6+ for `generate_network_summary.py` (no external dependencies)

## License

MIT
