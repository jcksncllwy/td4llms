# TouchDesigner network export: example

Exported 2026-12-08T16:32:12.791040 from TouchDesigner 099 (build 2025.33550) by export_network.py 2026-12-08.32. Root operator: `/project1`.

This export is a read-only snapshot. Nothing in the project was modified to produce it.

## What is in this export

- `example_network_export.json`: the whole network (`network`) and all diagnostics (`meta.diagnostics`); `graph` lists every wire and reference as one edge list.
- This file: orientation, a summary of the diagnostics, and an outline of the network.
- `01_index.json` (this folder): one entry per COMP with its node count, the problems at or below it, notes, custom parameters, its families and the file that holds it, plus a census of the whole export by type and the connections that cross between top-level COMPs (`crossComp`). For a large project, read it first and open only what you need.
- `02_connections.tsv` (this folder): the `graph` as one edge per line (kind, from, to, detail). Grep it for an operator path to see everything wired to or referencing it.
- Other files in this folder: full text of large DATs and full channel data of long CHOPs. Each is named in the JSON by a `sidecarFile` key on the node it belongs to, and listed at the end of this file.

## Suggested reading order

1. The diagnostics below, then `meta.diagnostics` in the JSON for full messages.
2. The outline, to find the operators involved.
3. The JSON node for each operator of interest (search for its `path`).
4. For a DAT that has `externalFile`, edit the file on disk (`resolvedPath`), not the DAT text. If `externalFile` has `url`, the DAT is loaded from that address; change it at its source. A DAT without `externalFile` exists only inside the .toe.

## Changes since the last export

Not compared: no previous export.

## Diagnostics

0 errors, 0 warnings, 2 informational notes.

The 2 informational notes (bypassed nodes, placeholder `...` statements, slow cooks, unresolved references inside scripts) are in `meta.diagnostics` only.

## Network outline

Indentation shows containment. `← name` lists what feeds the node (full wiring is in the JSON).

- project1 (container)
  - chopto1 (chopto)
  - displace1 (displace)  — ← moviefilein1, chopto1
  - geo1 (geo)  — ← displace1
    - box1 (box)
    - in1 (in)
    - out1 (out)  — ← in1
    - phong1 (phong)
    - texture1 (texture)  — ← box1
  - moviefilein1 (moviefilein)
  - noise1 (noise)
  - out1 (out)  — ← geo1

## JSON key guide

Each node under `network` (children nest under `children`) can have:

- `path / name / type / family`: identity of the operator
- `opId`: TouchDesigner's operator id: stable across renames while TouchDesigner runs, not across reopening the project
- `contentHash`: on `datContent`: a short hash of the DAT text or table, to tell whether it changed
- `detailFile / nodesInside`: only in a split export: this COMP was moved to that file in the sidecar folder (the full node is under `node` there); `nodesInside` counts what it holds
- `issues`: errors, warnings and script errors recorded by TouchDesigner on this node (also in meta.diagnostics). In `meta.diagnostics`, a TD error/warning lists the wired nodes it feeds (`downstream`), and a script error on a DAT lists the operators that use that DAT (`usedBy`)
- `upstreamIssues`: nodes upstream (by wire) that have errors or warnings, nearest first: this node looks clean but its input is broken. Fix the `from` node
- `issuesInside`: on a COMP whose children are not exported (depth limit, clone, excluded): counts of errors and warnings TouchDesigner recorded inside it, the nodes involved and the first message
- `neverCooked / outputNotRead`: TouchDesigner has never cooked this node, so it has never checked it for errors. Its output is not read either, because reading it would cook the node
- `flags`: bypass, lock, renderOff, displayOff when set
- `nodePos`: position in the network editor
- `tags, comment, docked, dockedTo`: organisation metadata when present
- `annotations`: on a COMP: the annotations, comments and network boxes inside it, with `mode`, `title`, `body`, `box` (network-editor units), `encloses` (paths of the nodes inside the box) and `within` (annotations whose box contains this one). Annotate COMPs are not listed as child nodes
- `passedThroughComps`: on a diagnostic: COMPs whose inside was not exported, so `downstream` assumes every output of theirs is affected (it may list too much)
- `inputConnectorOps / outputConnectorOps`: on a COMP: the In / Out operator inside it behind each input / output connector
- `annotatedBy`: the annotations whose box encloses this node (path and title)
- `cloneSource, childrenOmitted`: this COMP clones a master; its children are not exported
- `extensions`: extension objects with method and attribute names
- `externalFile`: file on disk behind a DAT (resolvedPath, existsOnDisk, syncFile), or `url` when it loads from the web
- `output`: resolution/format (TOP), channel layout (CHOP), element counts (SOP/POP), table size (DAT)
- `pages`: parameters by page, only those not at their default (unless INCLUDE_DEFAULTS). Each has `mode`; `val` for constants; `expr` or `bindExpr` for expressions/binds; `evaluated` for the current value; `evalError` when an expression fails, with the underlying Python error in `cause`. With OUTPUT_MODE 'compact' a constant is its bare value (`"tx": 0.5`)
- `graph`: top level, beside `meta` and `network`: every wire and resolved reference as rows of `[kind, from, to, detail]`, pointing the way data flows. Kinds are `wire`, `into-comp`, `out-of-comp`, `expression`, `bind`, `opParameter`, `export`. Use it to trace what feeds what without walking the tree
- `inputs / outputs`: wires with connector indices
- `references`: what this node depends on besides wires: `resolved` entries give `to` (target path), `via` (`par:<name>` or `script`), `kind` (`expression`, `bind`, `opParameter` for parameters that name operators, `export` for CHOP exports, with `channel`) and `targetPar` when a parameter is named; `unresolved` lists references that point at nothing; `patterns` lists wildcard values such as `geo*` (not expanded, because TouchDesigner filters the matches by type)
- `referencedBy`: the reverse: which nodes depend on this one, and how (same `via`/`kind`/`targetPar`). Check it before renaming, moving or deleting a node
- `datContent`: DAT text or table, or a sidecarFile pointer
- `scriptCheck`: static Python findings: syntaxError, possiblyUndefinedNames, ellipsisPlaceholders
- `chopData`: snapshot of channel samples, or a sidecarFile pointer
- `customPars`: the component's interface: custom parameters by page, in dialog order, all of them (also those at their default, marked `atDefault`). Each has `label`, `style` and its value (as in `pages`; vectors such as XYZ have `size` and `values` per parameter), plus when they apply `default`, `defaultExpr`, `range` (min/max, clampMin/clampMax, sliderMin/sliderMax), `menu` (name/label) or `menuSource`, `help`, `enableExpr`, `enabled: false`, `readOnly`, `sequence`
- `storage`: operator storage keys with type and a short preview

## Limits to keep in mind

- CHOP samples, evaluated values and cook times are a snapshot taken at export time and change between exports.
- Reference mapping and the script check are static and heuristic. They read plain string paths only; computed paths, names created at runtime and code in other DATs can cause missing or false findings.
- Cook times (`cpuCookTime`, `gpuCookTime`) are the last measured cook as reported by TouchDesigner, in milliseconds.
- Reading a node's output (CHOP channels, DAT text, TOP resolution) makes TouchDesigner cook it if it is out of date. The export skips that for nodes that have never cooked, but nodes already cooking may cook once more while it runs.

## Sidecar files

- `project1__noise1__chop.json` (chop_samples) for `/project1/noise1`
