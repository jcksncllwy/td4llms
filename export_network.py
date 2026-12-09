"""
export_network.py   Version 2026-12-08.32

Export a TouchDesigner network to JSON (plus a README and sidecar files) so an LLM
such as Claude Code or GitHub Copilot can read it, and so problems in the project
are documented in one place.

Run from a Text DAT (right-click > Run Script, or Cmd/Ctrl+R) that lives inside the
network you want to export. Running it from the Textport also works, but then the
start path falls back to the project root and the script cannot exclude itself.

Outputs, next to the .toe file:
    <project>_network_export.json            the network and all diagnostics
                                             (.jsonl with OUTPUT_FORMAT = 'jsonl': one node per line)
    <project>_network_export_files/          sidecar folder
        00_README.md                         how to read the export, outline, diagnostics summary
        01_index.json                        one entry per COMP: size, families, problems inside, where its detail is;
                                             plus a type census and the edges that cross between top-level COMPs
        02_connections.tsv                   the graph, one edge per line: kind, from, to, detail (grep-friendly)
        *__comp.json                         parts of a large export (see SPLIT_JSON_OVER_KB)
        *.txt / *.json                       large DAT text/tables and CHOP samples (not truncated)
    Each export first deletes the README and sidecar files the previous export left in the
    sidecar folder (only names this script generates), so the folder matches the JSON.
    <project> drops TouchDesigner's save number: show.7.toe exports as show_network_export.json.

Read-only: the script only reads the network. It never changes parameters, DATs,
storage or flags, and it does not clear errors.

Diagnostics (meta.diagnostics, one flat list, sorted by severity):
    error    TD-recorded errors / script errors, parameter expressions that fail to
             evaluate, Python syntax errors in script DATs
    warning  TD-recorded warnings, references to operators or parameters that do not
             exist, names in script DATs that are never assigned anywhere, DAT File
             parameters that point at a file that does not exist
    info     bypassed nodes, placeholder "..." statements, slow cooks
TouchDesigner's own errors and warnings stay on the node that raised them, so each one
also lists the wired nodes downstream (`downstream`), and those nodes get
`upstreamIssues`. Script errors on a callbacks DAT name the operators that use it
(`usedBy`). COMPs whose children are not exported report what is inside them
(`issuesInside`). Nodes that have never cooked are marked `neverCooked`: TouchDesigner
has not checked them, so their lack of errors means nothing. Their output is not read,
because reading it would cook them (and run their callbacks, for Script operators).
Anything the exporter itself could not read is listed separately in meta.exportIssues.

meta.changes compares this export with the previous one at the same location: nodes
added, removed, renamed (same type and position), changed (parameters, wiring, DAT
content, flags, comments, annotations...), and problems that are new or fixed. Live
data (cook times, CHOP samples, evaluated values) is ignored.

Options (edit below):
    START_PATH           op path to use as root; ".." = parent COMP (default), "/" = project root
    MAX_DEPTH            how many COMP levels to recurse into (0 = the root node only, 1 = root and its children)
    INCLUDE_DEFAULTS     include parameters that are at their default value
    INCLUDE_CHOP_SAMPLES snapshot current CHOP channel values
    INCLUDE_DAT_TABLES   include full cell data for table DATs
    MAX_DAT_CHARS        inline limit for DAT text; larger content -> sidecar file
    MAX_CHOP_SAMPLES     inline limit per CHOP channel; larger content -> sidecar file
    EVALUATE_PARS        also export evaluated values and detect broken expressions
    MAP_REFERENCES       record which nodes each node depends on (references) and the reverse (referencedBy)
    EXCLUDE_PATHS        glob patterns of operator paths to leave out (a stub is kept)
    INCLUDE_ONLY         glob patterns; when set, only matching subtrees get full detail
    SKIP_CLONE_CHILDREN  do not export the children of cloned COMPs (they mirror the master)
    SKIP_SYSTEM_COMPS    leave out TouchDesigner's own COMPs (SYSTEM_COMPS: /sys, /ui, /local); their size is counted
    WRITE_TIMESTAMPED_COPY also keep a dated copy of each export in a history folder
    INCLUDE_ANNOTATIONS  export annotations / comments / network boxes and the nodes they enclose
    COMPARE_WITH_PREVIOUS summarise what changed since the previous export (read before it is overwritten)
    WRITE_INDEX          write 01_index.json, a per-COMP map of the export
    SPLIT_JSON_OVER_KB   when the JSON is larger, move big COMP subtrees into part files (0 = never)
    SPLIT_PART_KB        a COMP subtree larger than this becomes its own part file
    READ_UNCOOKED_OUTPUT also read the output of nodes that have never cooked (cooks them)
    STRIP_SAVE_NUMBER    name the export after show.toe when TD has saved show.7.toe
    OUTPUT_MODE          'full', 'compact' (same content, fewer tokens) or 'summary' (structure and problems only)
    OUTPUT_FORMAT        'json' (nested) or 'jsonl' (one node per line, meta and graph on line 1)
    WRITE_GRAPH          add a top-level edge list of every wire and resolved reference
    WRITE_CONNECTIONS_TSV also write that edge list to 02_connections.tsv, one edge per line
"""

import json
import os
import re
import ast
import fnmatch
import difflib
import hashlib
import time
import builtins
import datetime

# -- Options -------------------------------------------------------------------
START_PATH            = ".."   # op path to use as root; ".." = parent COMP (the network level you're working in)
MAX_DEPTH             = 10     # 0 = the root node only, 1 = root and its children, ...
INCLUDE_DEFAULTS      = False  # set True to include pars at default value
INCLUDE_CHOP_SAMPLES  = True
INCLUDE_DAT_TABLES    = True
MAX_DAT_CHARS         = 4000   # DAT text larger than this -> sidecar .txt file
MAX_CHOP_SAMPLES      = 64     # CHOP channel longer than this -> sidecar .json file
EVALUATE_PARS         = True   # True = also export evaluated values and detect broken expressions.
                               # Side effect: TD may report a run error after the script finishes when
                               # an expression fails. False avoids that but cannot detect those failures.
EXCLUDE_PATHS         = []     # e.g. ['/project1/myComp/template_*']  (fnmatch; '*' crosses '/')
INCLUDE_ONLY          = []     # e.g. ['/project1/myComp*']  empty = everything gets full detail
ALSO_EXCLUDE_NAMES    = ['export_on_save']  # helper operators (by name) that should not appear in the export
SKIP_CLONE_CHILDREN   = True   # children of COMPs that clone a master are replicas; skip them
CHECK_SCRIPTS         = True   # static Python check of script DATs (syntax, never-assigned names)
SKIP_SYSTEM_COMPS     = True   # skip TouchDesigner's own COMPs listed in SYSTEM_COMPS (counted in meta, not exported)
SYSTEM_COMPS          = ['/sys', '/ui', '/local']  # /local holds TD's timeline, MIDI and variables; remove it
                               # from this list if you keep your own operators there
PROGRESS_EVERY        = 250    # print a progress line every N nodes (0 = off)
EXTRA_KNOWN_NAMES     = []     # names that exist in your callback namespaces but not in td/builtins (e.g. injected classes)
MAP_REFERENCES        = True   # map references: op('...'), parent()/parent.Shortcut, op./iop./ipar. shortcuts,
                               # OP parameters (Select CHOP 'chop', Render TOP 'camera', ...) and CHOP exports
WRITE_README          = True   # write 00_README.md into the sidecar folder
WRITE_TIMESTAMPED_COPY = False # also write <export>_<timestamp>.json into <export>_history/
STRIP_SAVE_NUMBER     = True   # name the export after show.toe even when TD has saved it as show.7.toe
SLOW_COOK_MS          = 2.0    # nodes whose last cpu+gpu cook exceeded this are listed as info
OUTLINE_MAX_LINES     = 2000   # cap on the README's network outline
COMPARE_WITH_PREVIOUS = True   # summarise what changed since the previous export (meta.changes, README)
MAX_CHANGES_LISTED    = 200    # cap per list in meta.changes
WRITE_INDEX           = True   # write 01_index.json: one entry per COMP with its size, problems and file
SPLIT_JSON_OVER_KB    = 1024   # split the export when the JSON would be larger than this (0 = never split)
SPLIT_PART_KB         = 256    # when splitting, each COMP subtree larger than this goes to its own file
INCLUDE_ANNOTATIONS   = True   # export annotations, comments and network boxes, and which nodes each encloses
READ_UNCOOKED_OUTPUT  = False  # True = also read output of never-cooked nodes. That makes TD cook them,
                               # which runs the callbacks of Script operators during the export.
INTERFACE_MAX_LINES   = 400    # cap on the README's list of custom parameters
OUTPUT_MODE           = 'full'  # 'full'    = everything (default)
                                # 'compact' = the same information in fewer tokens: no indentation, and
                                #             constant parameters as bare values ("tx": 0.5)
                                # 'summary' = structure and problems only: tree, wiring, flags, diagnostics and
                                #             the graph; no parameters, DAT content, CHOP samples or custom parameters
OUTPUT_FORMAT         = 'json'  # 'json'  = one nested JSON file
                                # 'jsonl' = one line per node (grep-friendly); line 1 holds meta and the graph
WRITE_GRAPH           = True    # add a top-level "graph": every wire and resolved reference as one edge list
WRITE_CONNECTIONS_TSV = True    # also write the graph as 02_connections.tsv (one edge per line, for grep)
# ------------------------------------------------------------------------------

SCRIPT_VERSION = "2026-12-08.32"
_SELF_MARKER = "EXPORT_NETWORK_SCRIPT_MARKER"   # lets the script recognise its own DAT when run via exec()

# Populated at export time; reset in the main block at the bottom.
_sidecar_dir   = None   # absolute path to the sidecar subfolder
_sidecar_files = []     # [{file, operator, type}, ...] -- included in meta
_export_issues = []     # problems the export script itself ran into
_diagnostics   = []     # project problems (see module docstring)
_diag_keys     = set() # de-duplication of diagnostics
_logged_eval   = set() # (path, par) pairs whose evaluation failure is already logged
_refs          = {}     # owner path -> {'resolved': [...], 'unresolved': [...]}
_ref_seen      = {}     # owner path -> set of de-duplication keys
_node_index    = {}     # path -> serialized node (full-detail nodes only)
_cook_samples  = []     # [{path, cpuCookTime, gpuCookTime, totalCooks}]
_annotated_by  = {}     # node path -> [{'annotation', 'title'}] from enclosing annotations
_never_cooked  = []     # paths of nodes TouchDesigner has never cooked (so never checked for errors)
_excluded      = []     # operator paths left out by EXCLUDE_PATHS
_node_count    = 0
_skipped_system = []
_skipped_system_nodes = [0]   # operators inside the skipped system COMPs (counted, not exported)
_t0            = 0.0
_self_path     = None
_once          = set()  # messages already logged once (avoids per-node spam)
_known_cache   = None   # builtins + TD globals, built lazily
_DUMP_KW       = {'indent': 2}   # how JSON is written; set from OUTPUT_MODE / OUTPUT_FORMAT at export time
_main_file     = None   # name of the main export file


# -- Logging helpers -----------------------------------------------------------

def _log_export_issue(operator, where, exc):
    """Record a failure of the export script itself (never silently swallowed)."""
    _export_issues.append({
        'path':  operator.path if operator is not None else None,
        'where': where,
        'error': f'{type(exc).__name__}: {exc}',
    })


def _log_once(key, operator, where, exc):
    if key in _once:
        return
    _once.add(key)
    _log_export_issue(operator, where, exc)


def _add_diag(severity, kind, path, message, **extra):
    """Record a project problem. Duplicates (same kind/path/message/extra) are dropped."""
    key = (severity, kind, path, message, tuple(sorted((k, str(v)) for k, v in extra.items())))
    if key in _diag_keys:
        return
    _diag_keys.add(key)
    entry = {'severity': severity, 'kind': kind, 'path': path}
    entry.update(extra)
    entry['message'] = message
    _diagnostics.append(entry)


def _matches(path, patterns):
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def _get_par(operator, name):
    """Return the Par named `name`, or None if the operator has no such parameter."""
    try:
        return getattr(operator.par, name)
    except Exception:
        return None


# -- Sidecar helpers -----------------------------------------------------------

_WINDOWS      = os.name == 'nt'
_WIN_MAX_PATH = 259   # longest path Windows accepts by default (MAX_PATH 260 includes the terminator)


def _fs(path):
    """
    The path to hand to a filesystem call. Windows rejects paths of 260+ characters unless long
    paths are enabled system-wide; the \\\\?\\ prefix lifts that limit for the call. Elsewhere,
    and for short paths, the path is returned unchanged.
    """
    if not _WINDOWS or len(path) <= _WIN_MAX_PATH or path.startswith('\\\\?\\'):
        return path
    full = os.path.abspath(path)
    if full.startswith('\\\\'):                    # UNC path \\server\share\...
        return '\\\\?\\UNC\\' + full[2:]
    return '\\\\?\\' + full


def _name_limit(folder):
    """Longest sidecar filename to use in `folder`."""
    limit = 180
    if _WINDOWS and folder:
        # Keep the whole path within MAX_PATH where possible, so Explorer, sync clients and other
        # tools can open the file. Deeper folders still work through _fs(), with names of 40+ chars.
        limit = min(limit, max(40, _WIN_MAX_PATH - len(folder) - 1))
    return limit


def _safe_filename(operator, suffix):
    """Generate a collision-free sidecar filename from the operator's full path."""
    name = operator.path.strip('/').replace('/', '__')
    limit = _name_limit(_sidecar_dir)
    if len(name) + len(suffix) > limit:
        # Operator paths can be very long (deep COMPs, a DAT named after its own text); shorten the
        # name and add a hash of the full path so names stay unique.
        keep = max(1, min(120, limit - len(suffix) - 12))
        name = name[:keep] + '__' + hashlib.sha1(operator.path.encode('utf-8')).hexdigest()[:10]
    return name + suffix


def _write_sidecar(filename, content, operator, content_type):
    """Write a string to the sidecar directory and register it in the manifest."""
    filepath = os.path.join(_sidecar_dir, filename)
    with open(_fs(filepath), 'w', encoding='utf-8') as f:
        if filepath.endswith('.txt'):
            f.write(f"# File: {filename}\n")
            f.write(f"# Operator: {operator.name}\n")
            f.write(f"# Path: {operator.path}\n")
            f.write(f"# {'─' * 60}\n\n")
        f.write(content)
    _sidecar_files.append({
        'file':     filename,
        'operator': operator.path,
        'type':     content_type,
    })
    return filename


_RE_OWN_OUTPUT = re.compile(r'^(00_README\.md|01_index\.json|02_connections\.tsv|.+__(text\.txt|table\.json|chop\.json|comp\.json))$')


def _clear_old_outputs(folder):
    """
    Delete the files a previous export wrote into the sidecar folder, so the folder only ever
    holds the current export. Only names this script generates are touched; anything else
    in the folder is left alone.
    """
    removed = 0
    try:
        names = os.listdir(_fs(folder))
    except Exception as e:
        _log_export_issue(None, 'listing the sidecar folder', e)
        return 0
    for name in names:
        path = os.path.join(folder, name)
        if _RE_OWN_OUTPUT.match(name) and os.path.isfile(_fs(path)):
            try:
                os.remove(_fs(path))
                removed += 1
            except Exception as e:
                _log_export_issue(None, f'removing old sidecar {name}', e)
    return removed


def _sidecar_note(filename, description):
    """Standard LLM-readable note pointing to a sidecar file."""
    return (
        f'{description} exceeds the inline size threshold and has been written '
        f'to the sidecar file "{filename}" inside the export subfolder. '
        f'Open that file to read the full content.'
    )


# -- Value conversion and parameters -------------------------------------------

def _safe(v, _depth=0):
    """
    Convert TD-specific types (Par, ParGroup, OPs, callables) to JSON-serializable
    values. Depth-limited so a self-referencing object cannot recurse forever.
    """
    if _depth > 4:
        return f'<{type(v).__name__}: nesting too deep>'
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    tname = type(v).__name__
    if tname == 'Par':
        # An expression that returns a parameter object: report its reference and value
        try:
            return {'par': f'{v.owner.path}[{v.name}]', 'value': _safe(v.eval(), _depth + 1)}
        except Exception:
            return f'<Par {v.name}>'
    if tname == 'ParGroup':
        return [_safe(p.eval(), _depth + 1) for p in v]
    if isinstance(v, (list, tuple)):
        return [_safe(x, _depth + 1) for x in v]
    if isinstance(v, dict):
        return {str(k): _safe(x, _depth + 1) for k, x in v.items()}
    if hasattr(v, 'path'):
        return v.path          # an OP reference
    try:
        return str(v)
    except Exception:
        return f'<{tname}: not convertible to text>'


_RE_NO_EVAL = re.compile(r'^ext\d+object$')


def _eval_into(entry, par):
    """
    Add the evaluated value to entry. If evaluation fails (a broken expression),
    keep the expression text already stored and record the failure as
    'evalError', so the cause stays visible to whoever reads the export.
    The stage that failed (eval vs. conversion) is recorded.
    """
    if not EVALUATE_PARS:
        return
    if _RE_NO_EVAL.match(par.name):
        # Evaluating an extension's Object expression constructs a new instance of the
        # extension class, which runs user code. Keep the export read-only: do not evaluate it.
        entry['evaluated'] = '<not evaluated: evaluating this would construct the extension object>'
        return
    stage = 'par.eval()'
    try:
        raw = par.eval()
        stage = f'converting {type(raw).__name__} result'
        entry['evaluated'] = _safe(raw)
    except Exception as e:
        entry['evalError'] = f'{type(e).__name__} during {stage}: {e}'
        expr = None
        try:
            expr = par.expr if par.mode == ParMode.EXPRESSION else (par.bindExpr if par.mode == ParMode.BIND else None)
        except Exception:
            pass
        cause = _expression_cause(par, expr) if stage == 'par.eval()' else None
        if cause:
            entry['cause'] = cause
        key = (par.owner.path, par.name)
        if key not in _logged_eval:
            _logged_eval.add(key)
            # A failing expression is a problem in the project (diagnostics), not a gap in the export.
            extra = {'parameter': par.name, 'expression': expr}
            if cause:
                extra['cause'] = cause
            _add_diag('error', 'broken-expression', par.owner.path,
                      cause or f'{type(e).__name__}: {e}', **extra)


def _expression_cause(par, expr):
    """
    par.eval() reports only 'Error in <op> parameter <par>'. Evaluating the same expression
    with OP.evalExpression() raises the underlying Python exception, which says what is wrong.
    Called only after par.eval() has already failed, so working expressions still run once.
    """
    if not expr:
        return None
    try:
        par.owner.evalExpression(expr)
    except Exception as e:
        return ' '.join(f'{type(e).__name__}: {e}'.split())
    return None


def _par_entry(par):
    """
    Serialize one parameter according to its mode:
      CONSTANT   -> val
      EXPRESSION -> expr (the expression text) + evaluated (current result)
      BIND       -> bindExpr + evaluated
      EXPORT     -> exportSource + evaluated
    """
    mode  = par.mode
    entry = {'mode': str(mode)}

    if mode == ParMode.EXPRESSION:
        entry['expr'] = par.expr
        _eval_into(entry, par)
        _par_refs(par, par.expr, 'expression')
    elif mode == ParMode.BIND:
        entry['bindExpr'] = par.bindExpr
        _eval_into(entry, par)
        _par_refs(par, par.bindExpr, 'bind')
    elif mode == ParMode.EXPORT:
        src = par.exportSource
        if src is not None:
            try:
                entry['exportSource'] = f"{src.owner.path}[{src.name}]"
            except Exception:
                entry['exportSource'] = str(src)
        _eval_into(entry, par)
        _export_ref(par)
    else:
        entry['val'] = _safe(par.val)

    return entry


def _par_refs(par, text, kind):
    if not MAP_REFERENCES:
        return
    try:
        _extract_refs(par.owner, text, f'par:{par.name}', kind)
    except Exception as e:
        _log_once(('refs', par.owner.path, par.name), par.owner, f'reference mapping for parameter {par.name}', e)


def _export_ref(par):
    """A parameter driven by a CHOP export depends on that CHOP."""
    if not MAP_REFERENCES:
        return
    try:
        src = par.exportOP
        if src is not None:
            chan = getattr(par.exportSource, 'name', None)
            _ref_resolved(par.owner, f'par:{par.name}', src.path, kind='export', channel=chan)
    except Exception as e:
        _log_once(('exportref', par.owner.path, par.name), par.owner, f'export source of parameter {par.name}', e)


def _op_par_refs(par, entry):
    """
    Parameters that hold operators (Select CHOP 'chop', Render TOP 'camera' and
    'geometry', a COMP's 'clone', a DAT Execute's 'dat', ...). Constant values are
    plain paths or patterns, resolved with evalOPs(), which only looks them up.
    Expressions are resolved the same way only when EVALUATE_PARS already
    evaluated them without an error, so nothing is evaluated that was not before.
    Defaults (a Render TOP's camera 'cam1') give edges but never warnings.
    """
    if not MAP_REFERENCES:
        return
    mode = par.mode
    if mode == ParMode.CONSTANT:
        written = par.val
        if not isinstance(written, str) or not written.strip():
            return
    elif mode in (ParMode.EXPRESSION, ParMode.BIND):
        if not EVALUATE_PARS or entry is None or 'evalError' in entry or 'error' in entry:
            return
        written = None
    else:
        return
    via = f'par:{par.name}'
    if written is not None and any(c in written for c in '*?['):
        # evalOPs() expands a pattern to every matching operator of any type (a Render TOP's
        # default geometry '*' matches every sibling), so record the pattern, not the matches.
        if not par.isDefault:
            entry_ = _refs.setdefault(par.owner.path, {'resolved': [], 'unresolved': []})
            entry_.setdefault('patterns', []).append({'pattern': written, 'via': via, 'kind': 'opParameter'})
        return
    try:
        targets = par.evalOPs()
    except Exception as e:
        _log_once(('oppar', par.owner.path, par.name), par.owner, f'operators in parameter {par.name}', e)
        return
    for t in targets or []:
        if t is not None and hasattr(t, 'path') and t.path != par.owner.path:
            _ref_resolved(par.owner, via, t.path, kind='opParameter')
    if not targets and written is not None and not par.isDefault:
        _ref_unresolved(par.owner, via, f"{par.name} = '{written}'", 'operator not found',
                        lookup=written.split()[0] if written.split() else written, kind='opParameter',
                        parameter=par.name)


def serialize_parameters(operator):
    """
    Return a dict of all parameter values, organised by page.
    Each par includes its evaluated value, raw value/expression, and mode.
    """
    pages  = {}
    errors = []
    try:
        for page in operator.pages:
            pars = {}
            for par in page.pars:
                try:
                    # Skip read-only UI built-ins that aren't useful to an LLM
                    if par.name in ('panelw', 'panelh', 'winopen', 'winw', 'winh',
                                    'winx', 'winy', 'winborderless'):
                        continue

                    is_op = par.isOP and not par.hidden
                    if not INCLUDE_DEFAULTS and par.isDefault:
                        if is_op:
                            _op_par_refs(par, None)
                        continue

                    pars[par.name] = _par_entry(par)
                    if is_op:
                        _op_par_refs(par, pars[par.name])
                    if OUTPUT_MODE == 'compact' and set(pars[par.name]) == {'mode', 'val'}:
                        pars[par.name] = pars[par.name]['val']   # constant: the bare value

                except Exception as e:
                    pars[par.name] = {'error': str(e)}
                    _log_export_issue(operator, f'parameter {par.name}', e)

            if pars:
                pages[page.name] = pars

    except Exception as e:
        errors.append(f'pages: {e}')
        _log_export_issue(operator, 'parameter pages', e)

    result = {}
    if pages:
        result['pages'] = pages
    if errors:
        result['paramErrors'] = errors
    return result


# -- Custom parameter definitions -----------------------------------------------

_NUMERIC_STYLES = {'Float', 'Int', 'XY', 'XYZ', 'XYZW', 'UV', 'UVW', 'WH', 'RGB', 'RGBA'}
_MENU_STYLES    = {'Menu', 'StrMenu'}


def _one(values):
    """(1.0, 1.0, 1.0) -> 1.0; differing values stay a list."""
    vals = [_safe(v) for v in values]
    return vals[0] if len(vals) == 1 or all(v == vals[0] for v in vals) else vals


def _custom_group(g):
    """One custom parameter (or vector of parameters, e.g. an XYZ) as its definition plus value."""
    pars = list(g)
    style = g.style
    d = {'label': g.label, 'style': style}
    if len(pars) > 1:
        d['size'] = len(pars)
        d['values'] = {}
        for p in pars:
            d['values'][p.name] = _par_entry(p)
    else:
        d.update(_par_entry(pars[0]))
    if all(p.isDefault for p in pars):
        d['atDefault'] = True
    if style not in ('Pulse', 'Momentary', 'Header'):
        d['default'] = _one(g.default)
    dexpr = [e for e in (g.defaultExpr or ()) if e]
    if dexpr:
        d['defaultExpr'] = _one(g.defaultExpr)
    if style in _NUMERIC_STYLES:
        num = int if style == 'Int' else (lambda v: v)
        rng = {'min': _one([num(v) for v in g.min]), 'max': _one([num(v) for v in g.max])}
        cmin, cmax = _one(g.clampMin), _one(g.clampMax)
        if cmin:
            rng['clampMin'] = cmin
        if cmax:
            rng['clampMax'] = cmax
        nmin, nmax = _one([num(v) for v in g.normMin]), _one([num(v) for v in g.normMax])
        if (nmin, nmax) != (rng['min'], rng['max']):
            rng['sliderMin'], rng['sliderMax'] = nmin, nmax
        d['range'] = rng
    if style in _MENU_STYLES:
        src = [x for x in (g.menuSource or ()) if x]
        if src:
            d['menuSource'] = src[0]
        names = (g.menuNames or [None])[0]
        labels = (g.menuLabels or [None])[0]
        if names:
            d['menu'] = [{'name': n, 'label': l} if l and l != n else {'name': n}
                         for n, l in zip(names, labels or names)]
    if g.help:
        d['help'] = g.help
    if g.enableExpr:
        d['enableExpr'] = g.enableExpr
    if not all(g.enable):
        d['enabled'] = False
    if any(g.readOnly):
        d['readOnly'] = True
    if g.bindRange:
        d['bindRange'] = True
    seq = g.sequence
    if seq is not None:
        if style == 'Sequence':
            d['sequence'] = {'name': seq.name, 'blocks': seq.numBlocks}
            d.pop('val', None)
            d.pop('default', None)
        else:
            d['sequence'] = {'name': seq.name, 'block': g.sequenceIndex}
    for p in pars:
        if p.isOP:
            _op_par_refs(p, d['values'][p.name] if len(pars) > 1 else d)
    return d


def serialize_custom_pars(operator):
    """
    Custom parameters by page, in the order the parameter dialog shows them. All of
    them are listed, also those at their default: together they are the component's
    interface (what it exposes for others to set).
    """
    pages = {}
    try:
        page_order = [p.name for p in operator.customPages]
    except Exception:
        page_order = []
    groups = []
    for g in operator.customParGroups:
        try:
            groups.append((g.page.name if g.page is not None else '', g.order, g))
        except Exception as e:
            _log_export_issue(operator, f'custom parameter {getattr(g, "name", "?")}', e)
    rank = {n: i for i, n in enumerate(page_order)}
    for page, _, g in sorted(groups, key=lambda x: (rank.get(x[0], len(rank)), x[1])):
        try:
            pages.setdefault(page, {})[g.name] = _custom_group(g)
        except Exception as e:
            pages.setdefault(page, {})[g.name] = {'error': str(e)}
            _log_export_issue(operator, f'custom parameter {g.name}', e)
    return pages


# -- Reference mapping ---------------------------------------------------------

_RE_COMMENT_LINE = re.compile(r'^\s*#.*$', re.M)
_RE_OP_CALL      = re.compile(r"""(?<![\w.])op\(\s*(['"])([^'"\n]+?)\1\s*\)(?:\.par\.([A-Za-z_]\w*))?""")
_RE_PARENT_PAR   = re.compile(r"""(?<![\w.])parent\(\s*(\d*)\s*\)\.par\.([A-Za-z_]\w*)""")
_RE_OP_SHORTCUT  = re.compile(r"""(?<![\w.])op\.([A-Za-z]\w*)(?![\w(]|\s+\()(?:\.par\.([A-Za-z_]\w*))?""")
_RE_IPAR         = re.compile(r"""(?<![\w.])ipar\.([A-Za-z_]\w*)\.([A-Za-z_]\w*)""")
_RE_IOP          = re.compile(r"""(?<![\w.])iop\.([A-Za-z_]\w*)(?![\w(])(?:\.par\.([A-Za-z_]\w*))?""")
_RE_PARENT_SC    = re.compile(r"""(?<![\w.])parent\.([A-Za-z_]\w*)(?![\w(])(?:\.par\.([A-Za-z_]\w*))?""")


def _has_par(operator, name):
    return _get_par(operator, name) is not None


def _resolve_op(owner, ref):
    """Resolve an op('...') path as TouchDesigner would from `owner` (siblings, then children)."""
    if ref.startswith('/'):
        return op(ref)
    for base in (owner.parent(), owner):
        if base is None:
            continue
        try:
            found = base.op(ref)
        except Exception:
            found = None
        if found is not None:
            return found
    return None


def _ref_resolved(owner, via, to, target_par=None, kind=None, channel=None):
    """Record that `owner` depends on operator `to` (optionally its parameter `target_par`)."""
    entry = _refs.setdefault(owner.path, {'resolved': [], 'unresolved': []})
    seen  = _ref_seen.setdefault(owner.path, set())
    key = ('r', to, via, target_par)
    if key in seen:
        return
    seen.add(key)
    item = {'to': to, 'via': via}
    if kind:
        item['kind'] = kind
    if target_par:
        item['targetPar'] = target_par
    if channel:
        item['channel'] = channel
    entry['resolved'].append(item)


def _ref_unresolved(owner, via, written, reason, lookup=None, kind=None, parameter=None):
    """Record a reference that does not resolve, and report it as a diagnostic."""
    entry = _refs.setdefault(owner.path, {'resolved': [], 'unresolved': []})
    seen  = _ref_seen.setdefault(owner.path, set())
    is_script = (via == 'script')
    key = ('u', written, via)
    if key in seen:
        return
    seen.add(key)
    item = {'reference': written, 'via': via, 'reason': reason}
    if kind:
        item['kind'] = kind
    entry['unresolved'].append(item)
    extra = {'via': via}
    if lookup:
        extra['lookup'] = lookup
    if parameter:
        extra['parameter'] = parameter
    _add_diag('info' if is_script else 'warning', 'unresolved-reference', owner.path,
              f'{written}: {reason}' + (' (static check of a script; may be created at runtime)' if is_script else ''),
              **extra)


def _parent_by_shortcut(owner, name):
    """parent.Name: the nearest ancestor (not the operator itself) whose Parent Shortcut is Name."""
    comp = owner.parent()
    while comp is not None:
        sc = _get_par(comp, 'parentshortcut')
        try:
            if sc is not None and sc.eval() == name:
                return comp
        except Exception:
            pass
        comp = comp.parent()
    return None


def _extract_refs(owner, text, via, kind=None):
    """
    Statically find references to other operators/parameters in an expression or
    script, resolve them against the live network, and record what resolves and
    what does not. Heuristic: only plain string paths are understood; computed
    paths such as op('a' + name) are not followed. Shortcuts (parent.X, iop.X,
    ipar.X) are resolved from `owner`, as TouchDesigner would.
    """
    if not text or not isinstance(text, str):
        return
    src = _RE_COMMENT_LINE.sub('', text)

    def resolved(to, target_par=None):
        _ref_resolved(owner, via, to, target_par, kind)

    def unresolved(written, reason, lookup=None):
        _ref_unresolved(owner, via, written, reason, lookup, kind)

    def with_par(target, written, par_name):
        if par_name and not _has_par(target, par_name):
            unresolved(written, f'parameter "{par_name}" not found on {target.path}')
            resolved(target.path)
        else:
            resolved(target.path, par_name)

    for m in _RE_OP_CALL.finditer(src):
        ref, par_name = m.group(2), m.group(3)
        if any(c in ref for c in '*?['):
            continue
        written = f"op('{ref}')" + (f'.par.{par_name}' if par_name else '')
        try:
            target = _resolve_op(owner, ref)
        except Exception as e:
            _log_once(('resolve', owner.path), owner, 'resolving op() references', e)
            continue
        if target is None:
            unresolved(written, 'operator not found', lookup=ref)
            continue
        if par_name and not _has_par(target, par_name):
            unresolved(written, f'parameter "{par_name}" not found on {target.path}')
            resolved(target.path)
        else:
            resolved(target.path, par_name)

    for m in _RE_PARENT_PAR.finditer(src):
        levels, par_name = int(m.group(1) or 1), m.group(2)
        written = f"parent({levels if levels != 1 else ''}).par.{par_name}"
        target = owner
        try:
            for _ in range(levels):
                target = target.parent() if target is not None else None
        except Exception:
            target = None
        if target is None:
            unresolved(written, 'no such parent')
        elif not _has_par(target, par_name):
            unresolved(written, f'parameter "{par_name}" not found on {target.path}')
            resolved(target.path)
        else:
            resolved(target.path, par_name)

    for m in _RE_OP_SHORTCUT.finditer(src):
        name, par_name = m.group(1), m.group(2)
        if name.startswith('_'):
            continue
        written = f'op.{name}' + (f'.par.{par_name}' if par_name else '')
        try:
            target = getattr(op, name)
        except Exception:
            target = None
        if target is None or not hasattr(target, 'path'):
            unresolved(written, 'global operator shortcut not found')
        else:
            with_par(target, written, par_name)

    for m in _RE_PARENT_SC.finditer(src):
        name, par_name = m.group(1), m.group(2)
        written = f'parent.{name}' + (f'.par.{par_name}' if par_name else '')
        try:
            target = _parent_by_shortcut(owner, name)
        except Exception as e:
            _log_once(('parentsc', owner.path), owner, 'resolving parent shortcuts', e)
            continue
        if target is None:
            unresolved(written, f'no ancestor has the Parent Shortcut "{name}"')
        else:
            with_par(target, written, par_name)

    for m in _RE_IOP.finditer(src):
        name, par_name = m.group(1), m.group(2)
        written = f'iop.{name}' + (f'.par.{par_name}' if par_name else '')
        try:
            target = getattr(owner.iop, name)
        except Exception:
            target = None
        if target is None or not hasattr(target, 'path'):
            unresolved(written, 'internal operator shortcut not found from here')
        else:
            with_par(target, written, par_name)

    for m in _RE_IPAR.finditer(src):
        comp_name, par_name = m.group(1), m.group(2)
        written = f'ipar.{comp_name}.{par_name}'
        try:
            coll = getattr(owner.ipar, comp_name)
        except Exception:
            unresolved(written, f'ipar.{comp_name} not found from here')
            continue
        try:
            getattr(coll, par_name)
        except Exception:
            unresolved(written, f'parameter "{par_name}" not found on ipar.{comp_name}')
            continue
        try:
            resolved(getattr(owner.iop, comp_name).path, par_name)
        except Exception:
            pass


def _enrich_unresolved():
    """
    For each unresolved op('name') reference, look for operators elsewhere in the
    export with that exact name (the path is probably wrong relative to the caller)
    or a similar name (a likely typo or rename).
    """
    names = {}
    for path in _node_index:
        names.setdefault(path.rsplit('/', 1)[-1], []).append(path)
    for d in _diagnostics:
        if d['kind'] != 'unresolved-reference' or not d.get('lookup'):
            continue
        base = d['lookup'].rstrip('/').rsplit('/', 1)[-1]
        if not base or base in ('.', '..'):
            continue
        exact = names.get(base, [])
        if exact:
            d['sameNameElsewhere'] = exact[:5]
            d['message'] += ' An operator with this name exists elsewhere; the relative path may be wrong from this location.'
            if d['severity'] == 'info':
                d['severity'] = 'warning'
        else:
            close = difflib.get_close_matches(base, list(names), n=3, cutoff=0.6)
            if close:
                d['similarNames'] = [p for c in close for p in names[c][:2]]


def _attach_references_and_backrefs():
    """Put each node's references on it, and add the reverse index (referencedBy)."""
    for path, refs in _refs.items():
        node = _node_index.get(path)
        if node is None:
            continue
        block = {}
        if refs['resolved']:
            block['resolved'] = refs['resolved']
        if refs['unresolved']:
            block['unresolved'] = refs['unresolved']
        if refs.get('patterns'):
            block['patterns'] = refs['patterns']
        if block:
            node['references'] = block
    back = {}
    for path, refs in _refs.items():
        for r in refs['resolved']:
            item = {'from': path, 'via': r['via']}
            for k in ('kind', 'targetPar', 'channel'):
                if r.get(k):
                    item[k] = r[k]
            back.setdefault(r['to'], []).append(item)
    for to, sources in back.items():
        node = _node_index.get(to)
        if node is None:
            continue
        dedup, seen = [], set()
        for s in sources:
            k = (s['from'], s['via'], s.get('targetPar'))
            if k not in seen and s['from'] != to:
                seen.add(k)
                dedup.append(s)
        if dedup:
            node['referencedBy'] = dedup


# -- Static check of script DATs ------------------------------------------------

_TD_FIXED_GLOBALS = {
    'op', 'ops', 'me', 'parent', 'project', 'app', 'ui', 'root', 'mod', 'ext', 'tdu',
    'iop', 'ipar', 'absTime', 'var', 'run', 'runs', 'monitors', 'debug', 'td',
    'ParMode', 'Par', 'ParGroup', 'tdPython', 'sysinfo', 'args', 'scriptOp',
    '__name__', '__file__', '__doc__', '__builtins__', '__package__', '__spec__',
}


def _known_names():
    global _known_cache
    if _known_cache is None:
        names = set(dir(builtins)) | _TD_FIXED_GLOBALS | set(EXTRA_KNOWN_NAMES)
        try:
            import td
            names |= set(dir(td))
        except Exception:
            pass
        # Script DATs run with more than td provides: enums such as CookLevel, typing names, and modules
        # like math and re. TouchDesigner keeps that set in __main__.tdMasterBuiltins (undocumented);
        # its source module tdutils.TDDefinitions is the fallback.
        try:
            import sys as _sys
            master = getattr(_sys.modules.get('__main__'), 'tdMasterBuiltins', None)
            if isinstance(master, dict) and master:
                names |= set(master)
            else:
                defs = _sys.modules.get('tdutils.TDDefinitions')
                if defs is not None:
                    names |= {k for k in vars(defs) if not k.startswith('_')}
        except Exception:
            pass
        _known_cache = names
    return _known_cache


def _is_probably_python(operator):
    """Heuristic: is this text DAT Python source (callbacks, execute DATs, .py files)?"""
    t = (operator.type or '').lower()
    n = operator.name.lower()
    try:
        if 'TDExtension' in operator.tags:
            return True
    except Exception:
        pass
    if 'execute' in t or t in ('script', 'python'):
        return True
    if operator.name.endswith('Ext') or operator.name.endswith('ext_'):
        return True
    if any(h in n for h in ('callback', 'script', 'module', 'parexec', 'chopexec',
                            'datexec', 'opexec', 'panelexec', 'execute')):
        return True
    fp = _get_par(operator, 'file')
    if fp is not None:
        try:
            s = str(fp.expr if fp.mode == ParMode.EXPRESSION else fp.val)
            if '.py' in s.lower():
                return True
        except Exception:
            pass
    lang = _get_par(operator, 'language')
    if lang is not None:
        try:
            if str(lang.val).lower() == 'python':
                return True
        except Exception:
            pass
    return False


def _check_python(text):
    """
    Static, read-only check of Python source. Returns a dict that is empty when
    nothing was found. Never executes the code.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return {'syntaxError': {
            'line':    e.lineno,
            'column':  e.offset,
            'message': e.msg,
            'source':  (e.text or '').rstrip(),
        }}
    except Exception as e:
        return {'checkFailed': f'{type(e).__name__}: {e}'}

    defined, loads, star_import = set(), [], False
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            if isinstance(n.ctx, ast.Load):
                loads.append((n.id, n.lineno))
            else:
                defined.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(n.name)
        elif isinstance(n, ast.arg):
            defined.add(n.arg)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                if a.name == '*':
                    star_import = True
                else:
                    defined.add((a.asname or a.name).split('.')[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            defined.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            defined.update(n.names)
        else:
            # match statements (Python 3.10+)
            for attr in ('name', 'rest'):
                if type(n).__name__ in ('MatchAs', 'MatchStar', 'MatchMapping') and isinstance(getattr(n, attr, None), str):
                    defined.add(getattr(n, attr))

    result = {}

    if not star_import:
        known, missing = _known_names(), {}
        for name, line in loads:
            if name not in defined and name not in known:
                entry = missing.setdefault(name, {'name': name, 'lines': []})
                if len(entry['lines']) < 10:
                    entry['lines'].append(line)
        if missing:
            result['possiblyUndefinedNames'] = list(missing.values())[:30]
            result['possiblyUndefinedNote'] = (
                'Names that are read but never assigned, defined, imported or passed as an '
                'argument anywhere in this DAT and are not Python builtins or TouchDesigner '
                'globals. A likely NameError when that line runs. Heuristic, not a full scope analysis.'
            )

    placeholders = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and n.value.value is Ellipsis:
            placeholders.append(n.lineno)
        for field in ('body', 'orelse', 'finalbody'):
            stmts = getattr(n, field, None)
            if isinstance(stmts, list) and len(stmts) > 1:
                for s in stmts:
                    if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
                        placeholders.append(s.lineno)
    if placeholders:
        result['ellipsisPlaceholders'] = sorted(set(placeholders))

    return result


def _blank_docstrings(text):
    """Blank out docstring/bare-string statements so examples inside them are not treated as code references."""
    try:
        tree = ast.parse(text)
    except Exception:
        return text
    lines = text.split('\n')
    for n in ast.walk(tree):
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            for i in range(n.lineno - 1, (n.end_lineno or n.lineno)):
                if 0 <= i < len(lines):
                    lines[i] = ''
    return '\n'.join(lines)


def _check_script_dat(operator, node):
    """Run the static check and reference mapping on a Python-looking text DAT."""
    text = operator.text or ''
    if not text.strip() or not _is_probably_python(operator):
        return
    if MAP_REFERENCES:
        try:
            _extract_refs(operator, _blank_docstrings(text), 'script')
        except Exception as e:
            _log_once(('refs', operator.path, 'script'), operator, 'reference mapping for script', e)
    if not CHECK_SCRIPTS:
        return
    res = _check_python(text)
    if not res:
        return
    node['scriptCheck'] = res
    p = operator.path
    if 'syntaxError' in res:
        se = res['syntaxError']
        _add_diag('error', 'syntax-error', p, f"line {se['line']}: {se['message']}", source=se['source'])
    for item in res.get('possiblyUndefinedNames', []):
        _add_diag('warning', 'possibly-undefined-name', p,
                  f'"{item["name"]}" is read but never assigned in this DAT', lines=item['lines'])
    if res.get('ellipsisPlaceholders'):
        _add_diag('info', 'ellipsis-placeholder', p,
                  'placeholder "..." statement(s); the code may be unfinished',
                  lines=res['ellipsisPlaceholders'])
    if 'checkFailed' in res:
        _log_export_issue(operator, 'static script check', Exception(res['checkFailed']))


# -- Content serializers --------------------------------------------------------

def serialize_dat(operator):
    """
    Return text or table contents for DAT operators.
    Content exceeding MAX_DAT_CHARS is written to a sidecar file instead.
    """
    result = {}
    try:
        if operator.isTable:
            if INCLUDE_DAT_TABLES:
                rows = []
                for r in range(operator.numRows):
                    rows.append([operator[r, c].val for c in range(operator.numCols)])
                table_str = json.dumps(rows, default=str)
                result['contentHash'] = hashlib.sha1(table_str.encode('utf-8')).hexdigest()[:12]
                if len(table_str) > MAX_DAT_CHARS:
                    filename = _safe_filename(operator, '__table.json')
                    _write_sidecar(filename, table_str, operator, 'dat_table')
                    result['sidecarFile'] = filename
                    result['sidecarNote'] = _sidecar_note(
                        filename,
                        f'Table data ({operator.numRows} rows x {operator.numCols} cols)',
                    )
                else:
                    result['table'] = rows
                result['numRows'] = operator.numRows
                result['numCols'] = operator.numCols
            else:
                result['numRows'] = operator.numRows
                result['numCols'] = operator.numCols
        else:
            text = operator.text or ''
            result['contentHash'] = hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]
            if len(text) > MAX_DAT_CHARS:
                filename = _safe_filename(operator, '__text.txt')
                _write_sidecar(filename, text, operator, 'dat_text')
                result['sidecarFile'] = filename
                result['sidecarNote'] = _sidecar_note(
                    filename,
                    f'DAT text content ({len(text):,} chars)',
                )
                result['fullLength'] = len(text)
            else:
                result['text'] = text
    except Exception as e:
        result['datError'] = str(e)
        _log_export_issue(operator, 'DAT content', e)
    return result


def serialize_chop(operator):
    """
    Snapshot current CHOP channel values.
    Channels exceeding MAX_CHOP_SAMPLES are written to a sidecar file instead.
    """
    result = {}
    try:
        inline_channels = {}
        needs_sidecar   = {}

        for chan in operator.chans():
            samples = list(chan.vals)
            if MAX_CHOP_SAMPLES and len(samples) > MAX_CHOP_SAMPLES:
                needs_sidecar[chan.name] = samples
            else:
                inline_channels[chan.name] = {'samples': samples}

        if needs_sidecar:
            filename = _safe_filename(operator, '__chop.json')
            _write_sidecar(
                filename,
                json.dumps(needs_sidecar, default=str),
                operator,
                'chop_samples',
            )
            long_names = list(needs_sidecar.keys())
            result['sidecarFile'] = filename
            result['sidecarNote'] = _sidecar_note(
                filename,
                f'CHOP channel(s) {long_names} (each >{MAX_CHOP_SAMPLES} samples)',
            )

        if inline_channels:
            result['channels'] = inline_channels

        if inline_channels or needs_sidecar:
            result['numSamples'] = operator.numSamples
            result['rate']       = operator.rate

    except Exception as e:
        result['chopError'] = str(e)
        _log_export_issue(operator, 'CHOP data', e)
    return result


def serialize_connections(operator):
    """
    Return input and output wire data with connector indices.
    Inputs: what feeds into each input connector.
    Outputs: what each output connector fans out to.
    """
    result = {}

    try:
        inputs = []
        for conn in operator.inputConnectors:
            for src in conn.connections:
                inputs.append({
                    'toIndex':   conn.index,
                    'fromPath':  src.owner.path,
                    'fromIndex': src.index,
                })
        if inputs:
            result['inputs'] = inputs
    except Exception as e:
        result['inputError'] = str(e)
        _log_export_issue(operator, 'input connections', e)

    try:
        outputs = []
        for conn in operator.outputConnectors:
            for dst in conn.connections:
                outputs.append({
                    'fromIndex': conn.index,
                    'toPath':    dst.owner.path,
                    'toIndex':   dst.index,
                })
        if outputs:
            result['outputs'] = outputs
    except Exception as e:
        result['outputError'] = str(e)
        _log_export_issue(operator, 'output connections', e)

    if operator.isCOMP:
        # Which In / Out operator inside the COMP stands behind each of its connectors.
        for key, conns, attr in (('inputConnectorOps', operator.inputConnectors, 'inOP'),
                                 ('outputConnectorOps', operator.outputConnectors, 'outOP')):
            try:
                found = []
                for conn in conns:
                    inner = getattr(conn, attr, None)
                    if inner is not None:
                        found.append({'index': conn.index, 'op': inner.path})
                if found:
                    result[key] = found
            except Exception as e:
                _log_once(('connector ops', operator.path, key), operator, 'reading ' + key, e)

    return result


# -- Operator metadata ----------------------------------------------------------

_SEVERITY_FOR_KIND = {
    'errors':       ('error',   'td-error'),
    'scriptErrors': ('error',   'td-script-error'),
    'warnings':     ('warning', 'td-warning'),
}


def _collect_op_issues(operator):
    """
    Read the errors / warnings / script errors TD has recorded on this operator.
    Non-recursive (recurse=False), so each message is attributed to the node that
    raised it. Read-only: nothing is cleared.
    """
    result = {}
    for kind in ('errors', 'warnings', 'scriptErrors'):
        try:
            msg = getattr(operator, kind)()
        except Exception as e:
            _log_export_issue(operator, f'reading {kind}()', e)
            continue
        msg = str(msg).strip() if msg else ''
        if msg:
            result[kind] = msg
            severity, diag_kind = _SEVERITY_FOR_KIND[kind]
            _add_diag(severity, diag_kind, operator.path, msg)
    return result


def _can_report_cook(operator):
    """Families whose cook state says whether TD has checked them. COMPs and plain text/table DATs are left out."""
    fam = operator.family
    if fam == 'COMP':
        return False
    if fam == 'DAT' and operator.type in ('text', 'table'):
        return False
    return True


_RE_ISSUE_LINE = re.compile(r'^(/[^:\n]*):\s*(Error|Warning)?', re.M)


def _issues_inside(operator, node, why):
    """
    Errors and warnings TD has recorded inside a COMP whose children are not exported
    (depth limit, clone, EXCLUDE_PATHS). Read with recurse=True; the COMP's own
    messages are left out, because they are already in `issues`.
    """
    counts = {'errors': 0, 'warnings': 0, 'scriptErrors': 0}
    where, first = [], None
    for kind in counts:
        try:
            text = getattr(operator, kind)(recurse=True) or ''
        except Exception as e:
            _log_once(('inside', kind), operator, f'reading {kind}(recurse=True)', e)
            continue
        starts = [m for m in _RE_ISSUE_LINE.finditer(text) if m.group(1) != operator.path]
        for m in starts:
            counts[kind] += 1
            if m.group(1) not in where:
                where.append(m.group(1))
            if first is None:
                end = text.find('\n/', m.end())
                first = text[m.start(): end if end != -1 else None].strip()
    total = sum(counts.values())
    if not total:
        return
    block = {'reason': why}
    block.update({k: v for k, v in counts.items() if v})
    block['nodes'] = where[:10]
    if len(where) > 10:
        block['moreNodes'] = len(where) - 10
    block['first'] = _short(first or '', 300)
    node['issuesInside'] = block
    severity = 'error' if counts['errors'] or counts['scriptErrors'] else 'warning'
    parts = [f"{v} {k[:-1] if v == 1 else k}" for k, v in counts.items() if v]
    _add_diag(severity, 'issues-inside-unexported', operator.path,
              f"{', '.join(parts)} inside this COMP, whose children are not exported ({why}). First: {_short(first or '', 160)}")


def _par_text(operator, name):
    p = _get_par(operator, name)
    if p is None:
        return ''
    try:
        v = p.eval()
    except Exception:
        v = p.val
    return v if isinstance(v, str) else ('' if v is None else str(v))


def _annotation_info(a):
    """One Annotate COMP (annotation, comment or network box) as the note it is."""
    info = {'name': a.name, 'path': a.path, 'mode': _par_text(a, 'Mode') or 'annotate'}
    title = _par_text(a, 'Titletext').strip()
    tp = _get_par(a, 'Titletext')
    if info['mode'] == 'comment' or (tp is not None and tp.isDefault):
        title = ''   # comments have no title bar; an untouched title is TouchDesigner's placeholder
    body = _par_text(a, 'Bodytext').strip()
    if title:
        info['title'] = title
    if body:
        if len(body) > MAX_DAT_CHARS:
            info['body'] = body[:MAX_DAT_CHARS]
            info['bodyTruncated'] = len(body)
        else:
            info['body'] = body
    try:
        info['box'] = {'x': a.x, 'y': a.y, 'width': a.width, 'height': a.height}
    except Exception:
        info['box'] = {'x': a.nodeX, 'y': a.nodeY, 'width': a.nodeWidth, 'height': a.nodeHeight}
    try:
        enclosed = sorted(o.path for o in a.enclosedOPs if o.type != 'annotate')
    except Exception as e:
        _log_once(('enclosed', a.path), a, 'reading enclosedOPs', e)
        enclosed = []
    if enclosed:
        info['encloses'] = enclosed
        label = title or (body.split('\n', 1)[0][:60] if body else a.name)
        for p in enclosed:
            _annotated_by.setdefault(p, []).append({'annotation': a.path, 'title': label})
    try:
        within = sorted(o.path for o in a.enclosedBy if o.type == 'annotate')
        if within:
            info['within'] = within
    except Exception:
        pass
    try:
        if a.utility:
            info['utility'] = True
    except Exception:
        pass
    return info


def _collect_annotations(comp, node):
    """
    Annotations live as Annotate COMPs inside the network. Ones made in the network
    editor are utility operators, which COMP.children leaves out, so look them up
    with includeUtility. They are reported on the COMP that contains them, not as
    child nodes (their internals are TouchDesigner's own).
    """
    try:
        found = comp.findChildren(type=annotateCOMP, depth=1, includeUtility=True)
    except Exception as e:
        _log_once(('annotations', comp.path), comp, 'finding annotations', e)
        return
    notes = []
    for a in sorted(found, key=lambda o: (-o.nodeY, o.nodeX, o.name)):
        if EXCLUDE_PATHS and _matches(a.path, EXCLUDE_PATHS):
            continue
        try:
            notes.append(_annotation_info(a))
        except Exception as e:
            _log_export_issue(a, 'annotation', e)
    if notes:
        node['annotations'] = notes


def _attach_annotations():
    for path, notes in _annotated_by.items():
        n = _node_index.get(path)
        if n is not None:
            n['annotatedBy'] = notes


def _inner_input(comp_path, index):
    """
    The In operator inside a COMP that receives the wire on input connector `index`,
    when the COMP's inside was exported; otherwise None (the trace then passes
    through the COMP as a whole).
    """
    n = _node_index.get(comp_path)
    if not n or not n.get('inputConnectorOps'):
        return None
    for e in n['inputConnectorOps']:
        if e.get('index') == index and e.get('op') in _node_index:
            return e['op']
    return None


def _attach_issue_context():
    """
    TD errors/warnings stay on the node that raised them; nodes downstream look clean
    but get no usable input. Follow output wires from each such node and record the
    impact both ways. Also name the operators that use a DAT with a script error.
    """
    sources = [p for p, n in _node_index.items()
               if n.get('issues', {}).get('errors') or n.get('issues', {}).get('warnings')]
    for src in sources:
        sev = 'error' if _node_index[src]['issues'].get('errors') else 'warning'
        seen, frontier, reached, entered, passed = {src}, [src], [], set(), []
        dist = 0
        while frontier and len(reached) < 200:
            dist += 1
            nxt = []
            for p in frontier:
                if p != src and p in entered:
                    continue   # a COMP entered through an In operator: its outputs are reached from its Out operators
                for o in _node_index.get(p, {}).get('outputs', []):
                    q = o.get('toPath')
                    if q and q not in seen and q in _node_index:
                        seen.add(q)
                        reached.append((q, dist))
                        inner = _inner_input(q, o.get('toIndex'))
                        if inner is not None:
                            entered.add(q)
                            if inner not in seen:
                                seen.add(inner)
                                reached.append((inner, dist))   # same wire as the COMP's connector
                                nxt.append(inner)
                        else:
                            nxt.append(q)
                            qn = _node_index[q]
                            if qn.get('family') == 'COMP' and qn.get('outputs') and not qn.get('children'):
                                passed.append(q)   # inside not exported: all its outputs are assumed affected
            frontier = nxt
        if not reached:
            continue
        for q, d in reached:
            ups = _node_index[q].setdefault('upstreamIssues', [])
            if len(ups) < 5:
                ups.append({'from': src, 'severity': sev, 'distance': d})
        for diag in _diagnostics:
            if diag['path'] == src and diag['kind'] in ('td-error', 'td-warning'):
                diag['downstream'] = [q for q, _ in reached[:20]]
                if len(reached) > 20:
                    diag['moreDownstream'] = len(reached) - 20
                if passed:
                    diag['passedThroughComps'] = passed[:10]
    for n in _node_index.values():
        if n.get('upstreamIssues'):
            n['upstreamIssues'].sort(key=lambda u: (u['distance'], u['from']))
    for diag in _diagnostics:
        if diag['kind'] != 'td-script-error':
            continue
        users = [b['from'] for b in _node_index.get(diag['path'], {}).get('referencedBy', [])]
        if users:
            diag['usedBy'] = sorted(set(users))[:10]


_RE_URL = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*://')


def _external_file(operator):
    """Where a DAT's text lives on disk (its File parameter), so edits can target the real file."""
    fp = _get_par(operator, 'file')
    if fp is None or fp.isDefault:
        return None
    entry = _par_entry(fp)
    info = {}
    path = entry.get('evaluated', entry.get('val'))
    if isinstance(path, str) and _RE_URL.match(path):
        # TouchDesigner loads http(s) URLs into a DAT; there is no file on disk to resolve or check.
        info['file'] = path
        info['url']  = path
    elif isinstance(path, str) and path:
        absolute = path if os.path.isabs(path) else os.path.join(project.folder, path)
        info['file']         = path
        info['resolvedPath'] = absolute
        info['existsOnDisk'] = os.path.isfile(_fs(absolute))
        if not info['existsOnDisk']:
            # TouchDesigner records no error or warning for this, so the export is the only place it shows up.
            _add_diag('warning', 'missing-file', operator.path,
                      f'the File parameter points at {absolute}, which does not exist', file=path)
    if 'expr' in entry:
        info['expr'] = entry['expr']
    if 'evalError' in entry:
        info['evalError'] = entry['evalError']
    sync = _get_par(operator, 'syncfile')
    if sync is not None:
        try:
            info['syncFile'] = bool(sync.eval())
        except Exception:
            pass
    return info or None


def _plain(par):
    """A parameter's text or constant value without evaluating it."""
    try:
        if par.mode == ParMode.EXPRESSION:
            return par.expr
        return par.val
    except Exception:
        return None


_RE_EXT_OBJECT = re.compile(r'^ext(\d+)object$')


def _existing_par(operator, name):
    """A parameter by exact name, read through pars() so a missing sequence block is never created."""
    found = operator.pars(name)
    return found[0] if found else None


def _extension_info(operator):
    """Extensions on a COMP: object expression, name, promotion, and member names."""
    exts = []
    # The extension parameters are a sequence. Reading operator.par.ext<N>object for a block that
    # does not exist yet makes TouchDesigner create blocks 0..N (and they are saved with the .toe),
    # so never probe by index. operator.pars() returns only the blocks that already exist.
    # (The sequence's block count is not used as a bound: it read 0 on a COMP whose ext0object was filled in.)
    blocks = []
    for p in operator.pars('ext*object'):
        m = _RE_EXT_OBJECT.match(p.name)
        if m:
            blocks.append((int(m.group(1)), p))
    for i, obj_par in sorted(blocks, key=lambda b: b[0]):
        name_par = _existing_par(operator, f'ext{i}name')
        obj  = _plain(obj_par)
        name = _plain(name_par) if name_par is not None else None
        prom = _existing_par(operator, f'ext{i}promote')
        if not obj and not name:
            continue
        item = {'index': i}
        if obj:
            item['object'] = obj
        if name:
            item['name'] = name
        if prom is not None:
            try:
                item['promote'] = bool(prom.val)
            except Exception:
                pass
        lookup = name
        if not lookup and isinstance(obj, str):
            # Name is optional; lookups then use the class name, so infer it from "...module.ClassName(me)"
            m = re.search(r'([A-Za-z_]\w*)\s*\([^()]*\)\s*$', obj)
            if m:
                lookup = m.group(1)
                item['nameInferredFromObject'] = lookup
        if lookup:
            try:
                inst = getattr(operator.ext, str(lookup))
                cls  = type(inst)
                methods, attrs = set(), set()
                for n in dir(cls):
                    if n.startswith('_'):
                        continue
                    (methods if callable(getattr(cls, n, None)) else attrs).add(n)
                attrs |= {k for k in vars(inst) if not k.startswith('_')}
                item['methods']    = sorted(methods)[:200]
                item['attributes'] = sorted(attrs)[:200]
                if item.get('promote'):
                    item['promotedNames'] = sorted(n for n in (methods | attrs) if n[:1].isupper())[:200]
            except Exception as e:
                item['membersUnavailable'] = f'{type(e).__name__}: {e}'
        exts.append(item)
    return exts


def _output_info(operator):
    """What the node outputs: resolution/format for TOPs, channel layout for CHOPs, counts for SOPs/POPs/table DATs."""
    fam, info = operator.family, {}

    def grab(label, attr, call=False):
        try:
            v = getattr(operator, attr)
            if call:
                v = v()   # POP counts are methods (they download the count from the GPU)
        except Exception:
            return
        if v is not None:
            info[label] = _safe(v)

    if fam == 'TOP':
        for label, attr in (('width', 'width'), ('height', 'height'), ('pixelFormat', 'pixelFormat'), ('gpuMemory', 'gpuMemory')):
            grab(label, attr)
    elif fam == 'CHOP':
        for label, attr in (('numChans', 'numChans'), ('numSamples', 'numSamples'), ('rate', 'rate')):
            grab(label, attr)
    elif fam == 'SOP':
        # SOPs expose counts as attributes; the vertex count is called numVertices
        for label, attr in (('numPoints', 'numPoints'), ('numPrims', 'numPrims'), ('numVerts', 'numVertices')):
            grab(label, attr)
    elif fam == 'POP':
        for label, attr in (('numPoints', 'numPoints'), ('numPrims', 'numPrims'), ('numVerts', 'numVerts')):
            grab(label, attr, call=True)
    elif fam == 'DAT':
        try:
            if operator.isTable:
                info['numRows'], info['numCols'] = operator.numRows, operator.numCols
        except Exception:
            pass
    return info


def _storage_info(operator):
    st = operator.storage
    if not st:
        return None
    out = {}
    for k in list(st.keys())[:50]:
        v = st[k]
        try:
            txt = json.dumps(_safe(v), default=str)
        except Exception:
            txt = str(type(v))
        out[str(k)] = {'type': type(v).__name__, 'preview': txt if len(txt) <= 300 else txt[:300] + '…(truncated)'}
    return out


def _note_cook(operator):
    try:
        cpu = getattr(operator, 'cpuCookTime', None)
        gpu = getattr(operator, 'gpuCookTime', None)
        total = getattr(operator, 'totalCooks', None)
    except Exception as e:
        _log_once('cook', operator, 'reading cook times', e)
        return
    if cpu is None and gpu is None:
        return
    _cook_samples.append({
        'path': operator.path,
        'cpuCookTime': cpu,
        'gpuCookTime': gpu,
        'totalCooks': total,
    })


def serialize_op(operator, depth=0, within_match=False):
    """Recursively serialize an operator and its children."""
    if depth > MAX_DEPTH:
        return None

    path = operator.path
    if _self_path is not None and path == _self_path:
        return None
    if operator.name in ALSO_EXCLUDE_NAMES:
        return None
    # When run via exec() there is no `me` DAT, so recognise the exporter's own DAT by its source text.
    if _self_path is None and operator.family == 'DAT':
        try:
            if not operator.isTable and _SELF_MARKER in (operator.text or ''):
                return None
        except Exception:
            pass

    node = {
        'path':   path,
        'name':   operator.name,
        'type':   operator.type,
        'family': operator.family,
    }
    try:
        node['opId'] = operator.id   # stable while TouchDesigner runs (survives renames and moves); not across reopening
    except Exception:
        pass

    if EXCLUDE_PATHS and _matches(path, EXCLUDE_PATHS):
        _excluded.append(path)
        node['excluded'] = 'matched EXCLUDE_PATHS'
        if operator.isCOMP:
            _issues_inside(operator, node, 'excluded by EXCLUDE_PATHS')
        return node

    full = True
    if INCLUDE_ONLY:
        full = within_match or _matches(path, INCLUDE_ONLY)

    global _node_count
    _node_count += 1
    if PROGRESS_EVERY and _node_count % PROGRESS_EVERY == 0:
        print(f"  ...{_node_count} nodes ({time.time() - _t0:.0f}s) at {path}")

    if full:
        _node_index[path] = node
        _serialize_detail(operator, node)

    # Recurse into children (COMPs only)
    try:
        if operator.isCOMP:
            clone_src = node.get('cloneSource')
            if SKIP_CLONE_CHILDREN and clone_src and operator.children:
                node['childrenOmitted'] = f'clone of {clone_src}; its children replicate the master and are not exported'
                _issues_inside(operator, node, f'clone of {clone_src}')
            elif depth >= MAX_DEPTH and operator.children:
                node['childrenOmitted'] = f'MAX_DEPTH ({MAX_DEPTH}) reached; {len(operator.children)} child operator(s) not exported'
                _issues_inside(operator, node, f'MAX_DEPTH {MAX_DEPTH}')
            else:
                if INCLUDE_ANNOTATIONS and full:
                    _collect_annotations(operator, node)
                children = []
                for child in sorted(operator.children, key=lambda c: c.name):
                    if SKIP_SYSTEM_COMPS and child.path in SYSTEM_COMPS:
                        _skipped_system.append(child.path)
                        try:
                            _skipped_system_nodes[0] += 1 + len(child.findChildren())
                        except Exception as e:
                            _log_export_issue(child, 'counting a skipped system COMP', e)
                        continue
                    if child.type == 'annotate':
                        continue   # reported in `annotations` on this COMP
                    child_data = serialize_op(child, depth + 1, within_match=bool(INCLUDE_ONLY) and full)
                    if child_data:
                        children.append(child_data)
                if children:
                    node['children'] = children
    except Exception as e:
        _log_export_issue(operator, 'children', e)

    if not full and 'children' not in node:
        return None
    return node


def _serialize_detail(operator, node):
    """Everything about one operator except its children."""
    # Never cooked: read before anything that could make it cook (e.g. reading DAT text)
    try:
        if _can_report_cook(operator) and getattr(operator, 'totalCooks', None) == 0:
            node['neverCooked'] = True
            _never_cooked.append(operator.path)
    except Exception as e:
        _log_once('nevercooked', operator, 'reading totalCooks', e)

    # Errors / warnings TD has recorded on this operator
    issues = _collect_op_issues(operator)
    if issues:
        node['issues'] = issues

    # Node flags
    try:
        flags = {}
        if hasattr(operator, 'bypass') and operator.bypass:
            flags['bypass'] = True
            _add_diag('info', 'bypassed', operator.path, 'node is bypassed')
        if hasattr(operator, 'lock') and operator.lock:
            flags['lock'] = True
        if operator.family in ('SOP', 'POP') or (operator.family == 'COMP' and operator.type == 'geo'):
            # render/display flags only mean something on geometry; elsewhere they are noise
            if hasattr(operator, 'render') and not operator.render:
                flags['renderOff'] = True
            if hasattr(operator, 'display') and not operator.display:
                flags['displayOff'] = True
        if flags:
            node['flags'] = flags
    except Exception as e:
        _log_export_issue(operator, 'flags', e)

    # UI position (helpful for understanding network layout)
    try:
        node['nodePos'] = [operator.nodeX, operator.nodeY]
    except Exception as e:
        _log_export_issue(operator, 'nodePos', e)

    # Tags, comment, docking
    try:
        if operator.tags:
            node['tags'] = sorted(operator.tags)
        if operator.comment:
            node['comment'] = operator.comment
        if operator.docked:
            node['docked'] = [d.path for d in operator.docked]
        if operator.dock is not None:
            node['dockedTo'] = operator.dock.path
    except Exception as e:
        _log_export_issue(operator, 'tags/comment/docking', e)

    # Clone source (COMPs)
    try:
        if operator.isCOMP:
            cp = _get_par(operator, 'clone')
            if cp is not None and not cp.isDefault:
                src = cp.eval()
                if src is not None and hasattr(src, 'path'):
                    node['cloneSource'] = src.path
    except Exception as e:
        _log_export_issue(operator, 'clone source', e)

    # Extensions (COMPs)
    try:
        if operator.isCOMP:
            exts = _extension_info(operator)
            if exts:
                node['extensions'] = exts
    except Exception as e:
        _log_export_issue(operator, 'extensions', e)

    # Where a DAT's text lives on disk
    try:
        if operator.family == 'DAT':
            ext_file = _external_file(operator)
            if ext_file:
                node['externalFile'] = ext_file
    except Exception as e:
        _log_export_issue(operator, 'external file', e)

    # A node that has never cooked would be cooked by reading its output (channels, DAT
    # text, resolution), running its callbacks if it is a Script operator. Leave it alone.
    unread = bool(node.get('neverCooked')) and not READ_UNCOOKED_OUTPUT
    if unread:
        node['outputNotRead'] = ('never cooked: reading its output would make TouchDesigner cook it, '
                                 'so output, DAT content and CHOP data are left out')

    # What the node outputs
    try:
        out = None if unread else _output_info(operator)
        if out:
            node['output'] = out
    except Exception as e:
        _log_export_issue(operator, 'output metadata', e)

    # Parameters
    node.update(serialize_parameters(operator))

    # Wires
    node.update(serialize_connections(operator))

    # Family-specific content
    try:
        if operator.family == 'DAT' and not unread:
            if OUTPUT_MODE != 'summary':
                dat_data = serialize_dat(operator)
                if dat_data:
                    node['datContent'] = dat_data
            if not operator.isTable:
                _check_script_dat(operator, node)
    except Exception as e:
        _log_export_issue(operator, 'DAT content', e)

    try:
        if operator.family == 'CHOP' and INCLUDE_CHOP_SAMPLES and not unread and OUTPUT_MODE != 'summary':
            chop_data = serialize_chop(operator)
            if chop_data:
                node['chopData'] = chop_data
    except Exception as e:
        _log_export_issue(operator, 'CHOP data', e)

    # Custom parameters: the operator's interface, by page, with full definitions
    try:
        custom = serialize_custom_pars(operator)
        if custom:
            node['customPars'] = custom
    except Exception as e:
        _log_export_issue(operator, 'custom parameters', e)

    # Persistent storage (keys, types and short previews only)
    try:
        st = _storage_info(operator)
        if st:
            node['storage'] = st
    except Exception as e:
        _log_export_issue(operator, 'storage', e)

    # Cook statistics (kept out of the nodes so exports diff cleanly; summarised in meta)
    _note_cook(operator)


# -- README --------------------------------------------------------------------

def _short(msg, n=240):
    msg = ' '.join(str(msg).split())
    return msg if len(msg) <= n else msg[:n - 1] + '…'


def _walk(node):
    if node is None:
        return
    yield node
    for c in node.get('children', []):
        yield from _walk(c)


def _read_jsonl(path):
    """Rebuild {meta, graph, network} from an OUTPUT_FORMAT 'jsonl' export."""
    with open(_fs(path), encoding='utf-8') as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    if not lines:
        raise ValueError('empty file')
    head = json.loads(lines[0])
    nodes = [json.loads(ln) for ln in lines[1:]]
    by_path = {n['path']: n for n in nodes}
    for n in nodes:
        kids = n.pop('childPaths', None)
        if kids:
            n['children'] = [by_path[k] for k in kids if k in by_path]
    root = head.get('meta', {}).get('rootPath')
    data = {k: v for k, v in head.items() if k != 'jsonl'}
    data['network'] = by_path.get(root) if root else (nodes[0] if nodes else None)
    return data


def _load_previous(json_path, sidecar_dir):
    """
    Read the previous export before this one overwrites it (and before the sidecar
    folder is cleaned), reassembling a split export. `json_path` is the .json name;
    a .jsonl export beside it is read instead when it is newer. Returns (data, problem).
    """
    jsonl_path = os.path.splitext(json_path)[0] + '.jsonl'
    found = [p for p in (json_path, jsonl_path) if os.path.isfile(_fs(p))]
    if not found:
        return None, 'no previous export'
    newest = max(found, key=lambda p: os.path.getmtime(_fs(p)))
    try:
        if newest.endswith('.jsonl'):
            data = _read_jsonl(newest)
        else:
            with open(_fs(newest), encoding='utf-8') as f:
                data = json.load(f)
    except Exception as e:
        return None, f'previous export could not be read ({type(e).__name__}: {e})'

    def fill(node):
        if node.get('detailFile'):
            try:
                with open(_fs(os.path.join(sidecar_dir, node['detailFile'])), encoding='utf-8') as f:
                    node = json.load(f)['node']
            except Exception:
                return node
        if node.get('children'):
            node = dict(node)
            node['children'] = [fill(c) for c in node['children']]
        return node

    if data.get('network'):
        data['network'] = fill(data['network'])
    return data, None


_VOLATILE_DIAG_KINDS = {'slow-cook'}
_compare_light = False   # set by _compare_exports when either export is a 'summary'


def _par_sig(entry):
    """What a parameter is set to, ignoring its evaluated value (which can change every frame)."""
    if not isinstance(entry, dict):   # OUTPUT_MODE 'compact' stores a constant as its bare value
        return f"val:{json.dumps(entry, sort_keys=True, default=str)}"
    for k in ('expr', 'bindExpr', 'exportSource', 'val', 'error'):
        if k in entry:
            return f"{k}:{json.dumps(entry[k], sort_keys=True, default=str)}"
    return json.dumps({k: v for k, v in entry.items() if k not in ('evaluated', 'evalError', 'cause')}, sort_keys=True, default=str)


def _node_sig(n):
    """The parts of a node that describe the network itself (not live data or derived facts)."""
    sig = {'type': n.get('type'), 'pars': {}, 'custom': {}}
    for page, pars in (n.get('pages') or {}).items():
        for name, e in pars.items():
            sig['pars'][name] = _par_sig(e)
    for page, groups in (n.get('customPars') or {}).items():
        for name, g in groups.items():
            if not isinstance(g, dict):
                continue
            d = {k: v for k, v in g.items() if k not in ('values', 'evaluated', 'evalError', 'cause', 'atDefault',
                                                         'expr', 'bindExpr', 'exportSource', 'val', 'mode')}
            d['page'] = page
            if g.get('values'):
                d['values'] = {k: _par_sig(v) for k, v in g['values'].items()}
            else:
                d['value'] = _par_sig({k: v for k, v in g.items() if k in ('expr', 'bindExpr', 'exportSource', 'val')})
            sig['custom'][name] = d
    sig['inputs'] = sorted((i.get('toIndex'), i.get('fromPath'), i.get('fromIndex')) for i in n.get('inputs', []))
    dc = n.get('datContent') or {}
    if dc.get('contentHash'):
        sig['content'] = dc['contentHash']
    elif 'text' in dc:     # exports before .28 have no hash: hash the inline content the same way
        sig['content'] = hashlib.sha1(str(dc['text']).encode('utf-8')).hexdigest()[:12]
    elif 'table' in dc:
        sig['content'] = hashlib.sha1(json.dumps(dc['table'], default=str).encode('utf-8')).hexdigest()[:12]
    else:
        sig['content'] = None
    sig['flags'] = n.get('flags') or {}
    sig['comment'] = n.get('comment')
    sig['tags'] = n.get('tags')
    sig['ext'] = [str(e.get('name') or e.get('object')) for e in n.get('extensions', [])]
    sig['file'] = (n.get('externalFile') or {}).get('file') or (n.get('externalFile') or {}).get('url')
    sig['notes'] = {a.get('path', a.get('name')): {'title': a.get('title'), 'body': a.get('body'), 'mode': a.get('mode'),
                                                  'encloses': a.get('encloses', [])} for a in n.get('annotations', [])}
    sig['id'] = n.get('opId')
    sig['pos'] = n.get('nodePos')
    if _compare_light:   # one side is a 'summary' export: compare only what both sides have
        sig.update(pars={}, custom={}, content=None, ext=[], pos=None)
    return sig


def _short_sig(v):
    if isinstance(v, str):
        for pre in ('expr:', 'bindExpr:', 'exportSource:', 'val:', 'error:'):
            if v.startswith(pre):
                v = ('expr ' if pre in ('expr:', 'bindExpr:') else '') + v[len(pre):]
                break
    return _short(str(v), 80)


def _diff_nodes(old, new):
    """List of short descriptions of what changed between two signatures of one node."""
    what = []
    if old['type'] != new['type']:
        what.append(f"type {old['type']} -> {new['type']}")
    for key, label in (('pars', 'par'), ('custom', 'custom par')):
        o, n = old[key], new[key]
        for name in sorted(set(o) | set(n)):
            if name not in o:
                what.append(f"{label} {name} set: {_short_sig(n[name])}" if key == 'pars' else f"{label} {name} added")
            elif name not in n:
                what.append(f"{label} {name} back to default" if key == 'pars' else f"{label} {name} removed")
            elif o[name] != n[name]:
                if key == 'pars':
                    what.append(f"{label} {name}: {_short_sig(o[name])} -> {_short_sig(n[name])}")
                else:
                    diff = sorted(k for k in set(o[name]) | set(n[name]) if o[name].get(k) != n[name].get(k))
                    if diff == ['value']:
                        what.append(f"{label} {name}: {_short_sig(o[name]['value'])} -> {_short_sig(n[name]['value'])}")
                    elif diff == ['values']:
                        ov, nv = o[name]['values'], n[name]['values']
                        what.append(f"{label} {name}: " + ', '.join(f"{k} {_short_sig(ov.get(k))} -> {_short_sig(nv.get(k))}"
                                                                  for k in sorted(set(ov) | set(nv)) if ov.get(k) != nv.get(k)))
                    else:
                        what.append(f"{label} {name} definition changed ({', '.join(diff)})")
    if old['inputs'] != new['inputs']:
        what.append('wiring: ' + ', '.join(p.rsplit('/', 1)[-1] for _, p, _ in old['inputs']) + ' -> '
                    + ', '.join(p.rsplit('/', 1)[-1] for _, p, _ in new['inputs']))
    if old['content'] != new['content'] and (old['content'] or new['content']):
        what.append('DAT content changed')
    for key, label in (('flags', 'flags'), ('comment', 'comment'), ('tags', 'tags'), ('ext', 'extensions'), ('file', 'file')):
        if old[key] != new[key]:
            what.append(f'{label} changed')
    on, nn = old['notes'], new['notes']
    for k in sorted(set(on) | set(nn)):
        title = (nn.get(k) or on.get(k) or {}).get('title') or k.rsplit('/', 1)[-1]
        if k not in on:
            what.append(f'annotation "{title}" added')
        elif k not in nn:
            what.append(f'annotation "{title}" removed')
        elif on[k] != nn[k]:
            what.append(f'annotation "{title}": ' + ', '.join(f for f in ('title', 'body', 'mode', 'encloses') if on[k].get(f) != nn[k].get(f)) + ' changed')
    return what


def _compare_exports(prev, network, diagnostics):
    """Summarise what changed since `prev` (a loaded previous export)."""
    pm = prev.get('meta', {})
    out = {'comparedWith': {'exportedAt': pm.get('exportedAt'), 'scriptVersion': pm.get('scriptVersion')}}
    if pm.get('rootPath') != (network['path'] if network else None):
        out['note'] = (f"not compared: the previous export started at {pm.get('rootPath')}, this one at "
                       f"{network['path'] if network else None}")
        return out
    global _compare_light
    prev_mode = (pm.get('options') or {}).get('outputMode', 'full')
    _compare_light = 'summary' in (prev_mode, OUTPUT_MODE)
    if _compare_light:
        out['modeNote'] = (f"the previous export used OUTPUT_MODE '{prev_mode}' and this one '{OUTPUT_MODE}', so parameters, "
                           'custom parameters, DAT content, extensions and positions were not compared')
    old = {n['path']: n for n in _walk(prev.get('network')) if not n.get('excluded') and not n.get('detailFile')}
    new = {n['path']: n for n in _walk(network) if not n.get('excluded')}
    old_sig = {p: _node_sig(n) for p, n in old.items()}
    new_sig = {p: _node_sig(n) for p, n in new.items()}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    renamed = []
    same_process = pm.get('tdProcess') == os.getpid()
    if same_process:
        # Same TouchDesigner session: operator ids identify a node across renames and moves.
        by_id = {new_sig[a]['id']: a for a in added if new_sig[a].get('id') is not None}
        for r in list(removed):
            a = by_id.get(old_sig[r].get('id'))
            if a is not None and old_sig[r]['type'] == new_sig[a]['type']:
                renamed.append({'from': r, 'to': a, 'how': 'same operator id'})
                removed.remove(r)
                added.remove(a)
    else:
        # Different session (ids are reassigned): only an otherwise identical node at the same spot counts.
        def same(x, y):
            return {k: v for k, v in x.items() if k != 'id'} == {k: v for k, v in y.items() if k != 'id'}
        for r in list(removed):
            cands = [a for a in added if r.rsplit('/', 1)[0] == a.rsplit('/', 1)[0] and same(old_sig[r], new_sig[a])]
            if len(cands) == 1:
                renamed.append({'from': r, 'to': cands[0], 'how': 'identical node at the same position'})
                removed.remove(r)
                added.remove(cands[0])
    pairs = [(p, p) for p in sorted(set(old) & set(new))] + [(x['from'], x['to']) for x in renamed]
    changed, moved = [], 0
    for op_, np_ in pairs:
        what = _diff_nodes(old_sig[op_], new_sig[np_])
        if what:
            changed.append({'path': np_, 'changes': what})
        elif old_sig[op_]['pos'] != new_sig[np_]['pos']:
            moved += 1

    def dkey(d):
        return (d.get('severity'), d.get('kind'), d.get('path'), d.get('parameter'), ' '.join(str(d.get('message', '')).split()))
    oldd = {dkey(d): d for d in pm.get('diagnostics', []) or [] if d.get('kind') not in _VOLATILE_DIAG_KINDS}
    newd = {dkey(d): d for d in diagnostics if d.get('kind') not in _VOLATILE_DIAG_KINDS}
    slim = lambda d: {k: d[k] for k in ('severity', 'kind', 'path', 'parameter', 'message') if k in d}
    new_problems = [slim(newd[k]) for k in newd if k not in oldd]
    fixed = [slim(oldd[k]) for k in oldd if k not in newd]

    cap = MAX_CHANGES_LISTED
    out['summary'] = {'added': len(added), 'removed': len(removed), 'renamed': len(renamed), 'changed': len(changed),
                      'movedOnly': moved, 'newProblems': len(new_problems), 'fixedProblems': len(fixed)}
    for key, items in (('added', added), ('removed', removed), ('renamed', renamed), ('changed', changed),
                       ('newProblems', new_problems), ('fixedProblems', fixed)):
        if items:
            out[key] = items[:cap]
            if len(items) > cap:
                out[key + 'More'] = len(items) - cap
    if pm.get('scriptVersion') != SCRIPT_VERSION:
        out['versionNote'] = (f"the previous export was made by export_network.py {pm.get('scriptVersion')}; "
                              'differences in what the two versions record can show up as changes')
    out['ignored'] = 'cook times, CHOP samples, evaluated values, output metadata and slow-cook notes (they vary between exports)'
    return out


class _PathOnly:
    """Stands in for an operator where only the path is needed (file naming)."""
    def __init__(self, path):
        self.path = path


def _plan_split(network, limit_bytes):
    """
    Decide which COMP subtrees go to part files, deepest first, so that no part (and
    not the main file) holds a COMP subtree over limit_bytes. Sizes are measured
    the way the file is written. Returns {path: filename}; nothing is changed yet.
    """
    parts = {}

    def size(node, is_root):
        own = {k: v for k, v in node.items() if k != 'children'}
        total = len(json.dumps(own, default=str, **_DUMP_KW))
        for c in node.get('children', []):
            total += size(c, False)
        if not is_root and node.get('family') == 'COMP' and node.get('children') and total > limit_bytes:
            parts[node['path']] = _safe_filename(_PathOnly(node['path']), '__comp.json')
            return 300   # what the stub left in its place costs
        return total

    if network:
        size(network, True)
    return parts


def _apply_split(network, parts):
    """Replace each planned COMP with a stub and return [(filename, node)] to write."""
    out = []

    def visit(node):
        kids = node.get('children', [])
        for i, c in enumerate(kids):
            visit(c)
            if c['path'] in parts:
                stub = {k: c[k] for k in ('path', 'name', 'type', 'family') if k in c}
                stub['detailFile'] = parts[c['path']]
                _full_parts[c['path']] = c
                stub['nodesInside'] = sum(1 for _ in _walk_full(c)) - 1
                kids[i] = stub
                out.append((parts[c['path']], c))

    if network:
        visit(network)
    return out


_full_parts = {}   # path -> full node of a COMP moved to a part file (for walking the whole tree)


def _walk_full(node):
    """Like _walk, but follows stubs into the parts they stand for."""
    if node is None:
        return
    if node.get('detailFile') and node['path'] in _full_parts:
        node = _full_parts[node['path']]
    yield node
    for c in node.get('children', []):
        yield from _walk_full(c)


def _ancestors(path):
    out, p = [path], path
    while p not in ('', '/'):
        p = p.rsplit('/', 1)[0] or '/'
        out.append(p)
    return out


def _build_index(meta, network, parts, main_file, graph=None):
    """One entry per COMP: what is inside it and where to read it."""
    comps = [n for n in _walk(network) if n.get('family') == 'COMP' or n is network]
    by_path = {n['path']: {'path': n['path'], 'type': n.get('type'), 'depth': 0,
                           'children': len(n.get('children', [])), 'nodes': 0,
                           'errors': 0, 'warnings': 0, 'info': 0} for n in comps}
    root_depth = network['path'].rstrip('/').count('/') if network else 0
    for n in comps:
        e = by_path[n['path']]
        e['depth'] = n['path'].rstrip('/').count('/') - root_depth
        below = [x for x in _walk(n) if x is not n]
        e['nodes'] = len(below)
        fams = {}
        for x in below:
            fams[x.get('family') or '?'] = fams.get(x.get('family') or '?', 0) + 1
        if fams:
            e['families'] = dict(sorted(fams.items(), key=lambda kv: (-kv[1], kv[0])))
        if n.get('annotations'):
            e['notes'] = len(n['annotations'])
        if n.get('customPars'):
            e['customPars'] = sum(len(g) for g in n['customPars'].values())
        if n.get('extensions'):
            e['extensions'] = [str(x.get('name') or x.get('object')) for x in n['extensions']]
        for k in ('cloneSource', 'childrenOmitted', 'excluded'):
            if n.get(k):
                e[k] = n[k]
        if n.get('issuesInside'):
            e['issuesInside'] = {k: v for k, v in n['issuesInside'].items() if k in ('errors', 'warnings', 'scriptErrors')}
        if n.get('comment'):
            e['comment'] = _short(' '.join(n['comment'].split()), 120)
    for d in meta.get('diagnostics', []) or []:
        for a in _ancestors(d['path']):
            if a in by_path:
                by_path[a][{'error': 'errors', 'warning': 'warnings'}.get(d['severity'], 'info')] += 1
    # which file holds each COMP's own entry: the nearest split ancestor (or itself)
    for path, e in by_path.items():
        e['file'] = main_file
        for a in _ancestors(path):
            if a in parts:
                e['file'] = parts[a]
                break
        if path in parts:
            e['detailFile'] = parts[path]
    ch = meta.get('changes') or {}
    touched = list(ch.get('added', [])) + list(ch.get('removed', [])) + [c['path'] for c in ch.get('changed', [])] \
        + [r['to'] for r in ch.get('renamed', [])]
    for p in touched:
        for a in _ancestors(p)[1:]:
            if a in by_path:
                by_path[a]['changes'] = by_path[a].get('changes', 0) + 1
    entries = [by_path[n['path']] for n in comps]
    for e in entries:
        for k in ('errors', 'warnings', 'info'):
            if not e[k]:
                del e[k]

    all_nodes = list(_walk(network))
    census = {}
    for x in all_nodes:
        k = f"{x.get('type')}/{x.get('family')}"
        census[k] = census.get(k, 0) + 1
    totals = {'exportedNodes': len(all_nodes)}
    sys_skipped = (meta.get('stats') or {}).get('systemNodesSkipped')
    if sys_skipped is not None:
        totals['systemNodesSkipped'] = sys_skipped
        totals['systemComps'] = meta.get('skippedSystemComps')

    # Edges whose two ends sit in different top-level COMPs (a node directly in the root counts as the root's own).
    cross = []
    if graph and network:
        rp = network['path'].rstrip('/')
        top_comps = {c['path'] for c in network.get('children', []) if c.get('family') == 'COMP'}

        def area(p):
            if not p.startswith(rp + '/'):
                return network['path'] if p == network['path'] else None
            top = rp + '/' + p[len(rp) + 1:].split('/', 1)[0]
            return top if top in top_comps else network['path']
        for kind, a, b, detail in graph['edges']:
            aa, ab = area(a), area(b)
            if aa and ab and aa != ab:
                cross.append([kind, a, b, detail])

    out = {
        'about': ('Map of this export, one entry per COMP. "nodes" counts every exported node below it; '
                  'errors/warnings/info count meta.diagnostics at or below it. "file" is where the COMP\'s node is; '
                  'a COMP with "detailFile" was moved to that file and the main tree keeps only a stub. '
                  'Use it to decide what to open; the JSON has the detail. "families" counts the exported nodes below '
                  'each COMP by family; "typeCensus" counts the whole export by type/family; "totals" also counts '
                  'the operators inside the skipped TouchDesigner system COMPs.'),
        'exportedAt': meta.get('exportedAt'),
        'scriptVersion': meta.get('scriptVersion'),
        'root': network['path'] if network else None,
        'mainFile': main_file,
        'parts': sorted(set(parts.values())),
        'diagnosticSummary': meta.get('diagnosticSummary'),
        'totals': totals,
        'typeCensus': dict(sorted(census.items(), key=lambda kv: (-kv[1], kv[0]))),
        'comps': entries,
    }
    if graph is not None:
        out['crossComp'] = {
            'about': ('Graph edges, [kind, from, to, detail] as in the main "graph", whose ends are in different '
                      'top-level COMPs of the root. A node directly in the root counts as the root\'s own. '
                      'These are the places where one part of the project depends on another.'),
            'edges': cross,
        }
    return out


def _outline(node, indent, lines):
    if len(lines) >= OUTLINE_MAX_LINES:
        return
    bits = []
    if 'issues' in node:
        bits.append('[!] has TD errors/warnings')
    if node.get('flags', {}).get('bypass'):
        bits.append('bypassed')
    if node.get('cloneSource'):
        bits.append(f"clone of {node['cloneSource'].rsplit('/', 1)[-1]}")
    if node.get('extensions'):
        bits.append('ext: ' + ', '.join(str(e.get('name') or e.get('object')) for e in node['extensions']))
    if node.get('externalFile', {}).get('file'):
        bits.append('file: ' + os.path.basename(node['externalFile']['file']))
    elif node.get('externalFile'):
        bits.append('File par broken')
    if node.get('scriptCheck'):
        bits.append('[!] script check found problems')
    if node.get('excluded'):
        bits.append('excluded')
    if node.get('comment'):
        bits.append('comment: "' + _short(' '.join(node['comment'].split()), 80) + '"')
    if node.get('annotations'):
        bits.append(f"{len(node['annotations'])} note(s) inside")
    ins = node.get('inputs')
    if ins:
        bits.append('← ' + ', '.join(i['fromPath'].rsplit('/', 1)[-1] for i in ins[:6]))
    line = f"{'  ' * indent}- {node['name']} ({node['type']})"
    if bits:
        line += '  — ' + '; '.join(bits)
    lines.append(line)
    for c in node.get('children', []):
        _outline(c, indent + 1, lines)


def _iface_line(name, g):
    """One README line for a custom parameter: `Speed` Float [0!..10] default 1 = 2.5 (help)."""
    if 'error' in g:
        return f'`{name}`: could not be read ({_short(g["error"], 80)})'
    bits = [f'`{name}`']
    if g.get('label') and g['label'] != name:
        bits.append(f'"{g["label"]}"')
    bits.append(g.get('style', '?') + (f'×{g["size"]}' if g.get('size') else ''))
    r = g.get('range')
    if r:
        lo = f"{r['min']}{'!' if r.get('clampMin') else ''}"
        hi = f"{r['max']}{'!' if r.get('clampMax') else ''}"
        bits.append(f'[{lo}..{hi}]')
    if g.get('menu'):
        bits.append('{' + ', '.join(m['name'] for m in g['menu'][:12]) + (', …' if len(g['menu']) > 12 else '') + '}')
    elif g.get('menuSource'):
        bits.append(f"menu from `{g['menuSource']}`")
    if 'default' in g and g['default'] not in ('', None):
        bits.append(f"default {g['default']}")
    def cur(e):
        if 'expr' in e:
            return f"expr `{_short(e['expr'], 60)}`"
        if 'bindExpr' in e:
            return f"bound to `{_short(e['bindExpr'], 60)}`"
        if 'exportSource' in e:
            return f"exported from {e['exportSource']}"
        return repr(e.get('val'))
    if not g.get('atDefault') and g.get('style') not in ('Pulse', 'Momentary', 'Header'):
        if g.get('values'):
            bits.append('= ' + ', '.join(cur(e) for e in g['values'].values()))
        else:
            bits.append('= ' + cur(g))
    if g.get('sequence'):
        sq = g['sequence']
        bits.append(f"{sq['blocks']} block(s)" if 'blocks' in sq else f"block {sq['block']} of `{sq['name']}`")
    if g.get('enableExpr'):
        bits.append(f"enabled when `{_short(g['enableExpr'], 60)}`")
    if g.get('readOnly'):
        bits.append('read-only')
    line = ' '.join(bits)
    if g.get('help'):
        line += f' — {_short(g["help"], 100)}'
    return line


def _build_readme(meta, network):
    L = []
    diags = meta.get('diagnostics', [])
    summary = meta.get('diagnosticSummary', {})
    L.append(f"# TouchDesigner network export: {meta['projectName']}")
    L.append('')
    L.append(f"Exported {meta['exportedAt']} from TouchDesigner {meta['tdVersion']} (build {meta['tdBuild']}) "
             f"by export_network.py {meta['scriptVersion']}. Root operator: `{network['path'] if network else '(nothing exported)'}`.")
    L.append('')
    L.append('This export is a read-only snapshot. Nothing in the project was modified to produce it.')
    L.append('')
    L.append('## What is in this export')
    L.append('')
    if OUTPUT_FORMAT == 'jsonl':
        L.append(f"- `{_main_file}`: one JSON object per line. Line 1 holds `meta` (with all diagnostics in `meta.diagnostics`)"
                 + (" and `graph`" if meta.get('graphEdges') else '') + "; every other line is one node, with `childPaths` "
                 "naming its children. Search it by path: `grep '\"path\": \"/project1/geo1\"'`.")
    else:
        L.append(f"- `{_main_file}`: the whole network (`network`) and all diagnostics (`meta.diagnostics`)"
                 + ("; `graph` lists every wire and reference as one edge list" if meta.get('graphEdges') else '') + '.')
    if OUTPUT_MODE != 'full':
        L.append(f"- Made with OUTPUT_MODE `{OUTPUT_MODE}`: " + (
            'constant parameters are bare values (`"tx": 0.5`); the JSON has no indentation.' if OUTPUT_MODE == 'compact' else
            'structure and problems only. Parameters, DAT content, CHOP samples and custom parameters are left out; '
            'the diagnostics were still made from the full detail. Export again with `full` to see the values.'))
    L.append('- This file: orientation, a summary of the diagnostics, and an outline of the network.')
    if meta.get('index'):
        L.append('- `01_index.json` (this folder): one entry per COMP with its node count, the problems at or below it, '
                 'notes, custom parameters, its families and the file that holds it, plus a census of the whole export by type and '
                 'the connections that cross between top-level COMPs (`crossComp`). For a large project, read it first and open only what you need.')
    if meta.get('connectionsFile'):
        L.append('- `02_connections.tsv` (this folder): the `graph` as one edge per line (kind, from, to, detail). '
                 'Grep it for an operator path to see everything wired to or referencing it.')
    if meta.get('split'):
        L.append(f"- The export was split: {len(meta['split']['parts'])} large COMP subtree(s) are in `*__comp.json` files in this "
                 'folder. In the main JSON each is a stub with `detailFile`. The outline below shows the whole network.')
    L.append('- Other files in this folder: full text of large DATs and full channel data of long CHOPs. Each is named in the JSON '
             'by a `sidecarFile` key on the node it belongs to, and listed at the end of this file.')
    L.append('')
    L.append('## Suggested reading order')
    L.append('')
    L.append('1. The diagnostics below, then `meta.diagnostics` in the JSON for full messages.')
    L.append('2. The outline, to find the operators involved.')
    L.append('3. The JSON node for each operator of interest (search for its `path`).')
    L.append('4. For a DAT that has `externalFile`, edit the file on disk (`resolvedPath`), not the DAT text. '
             'If `externalFile` has `url`, the DAT is loaded from that address; change it at its source. '
             'A DAT without `externalFile` exists only inside the .toe.')
    L.append('')
    ch = meta.get('changes')
    if ch:
        L.append('## Changes since the last export')
        L.append('')
        if ch.get('summary'):
            sm = ch['summary']
            when = (ch.get('comparedWith') or {}).get('exportedAt')
            L.append(f"Compared with the export of {when}: {sm['added']} added, {sm['removed']} removed, "
                     f"{sm['renamed']} renamed, {sm['changed']} changed, {sm['movedOnly']} only moved; "
                     f"{sm['newProblems']} new problem(s), {sm['fixedProblems']} fixed. Details in `meta.changes`.")
            L.append('')
            if ch.get('versionNote'):
                L.append(f"Note: {ch['versionNote']}.")
                L.append('')
            rows = []
            rows += [f"- added `{p}`" for p in ch.get('added', [])[:15]]
            rows += [f"- removed `{p}`" for p in ch.get('removed', [])[:15]]
            rows += [(f"- renamed `{r['from']}` → `{r['to'].rsplit('/', 1)[-1]}`" if r['from'].rsplit('/', 1)[0] == r['to'].rsplit('/', 1)[0]
                      else f"- moved `{r['from']}` → `{r['to']}`") for r in ch.get('renamed', [])[:15]]
            for c in ch.get('changed', [])[:25]:
                rows.append(f"- `{c['path']}`: " + '; '.join(_short(x, 120) for x in c['changes'][:4])
                            + (f"; … {len(c['changes']) - 4} more" if len(c['changes']) > 4 else ''))
            rows += [f"- new {d['severity']} `{d['kind']}` at `{d['path']}`: {_short(d['message'], 140)}" for d in ch.get('newProblems', [])[:15]]
            rows += [f"- fixed {d['severity']} `{d['kind']}` at `{d['path']}`" for d in ch.get('fixedProblems', [])[:15]]
            L.extend(rows or ['- nothing changed in the network.'])
        else:
            L.append(f"Not compared: {ch.get('note')}.")
        L.append('')

    L.append('## Diagnostics')
    L.append('')
    L.append(f"{summary.get('error', 0)} errors, {summary.get('warning', 0)} warnings, {summary.get('info', 0)} informational notes.")
    L.append('')
    for sev, title in (('error', 'Errors'), ('warning', 'Warnings')):
        items = [d for d in diags if d['severity'] == sev]
        if not items:
            continue
        L.append(f'### {title}')
        L.append('')
        for d in items[:60]:
            where = f"`{d['path']}`" + (f" · parameter `{d['parameter']}`" if d.get('parameter') else '')
            line = f"- `{d['kind']}` at {where}: {_short(d['message'])}"
            if d.get('usedBy'):
                line += ' Used by: ' + ', '.join(f'`{u}`' for u in d['usedBy'][:5]) + '.'
            if d.get('downstream'):
                n_down = len(d['downstream']) + d.get('moreDownstream', 0)
                _root = (network or {}).get('path', '').rstrip('/')
                _rel = (lambda u: u[len(_root) + 1:] if _root and u.startswith(_root + '/') else u)
                line += (f' Feeds {n_down} node(s) downstream, which get no valid input: '
                         + ', '.join(f'`{_rel(u)}`' for u in d['downstream'][:5])
                         + (', …' if n_down > 5 else '') + '.')
                if d.get('passedThroughComps'):
                    line += (' (Through ' + ', '.join(f'`{_rel(u)}`' for u in d['passedThroughComps'][:3])
                             + ', whose inside is not in this export, so every output of it is assumed affected.)')
            L.append(line)
        if len(items) > 60:
            L.append(f'- … {len(items) - 60} more in `meta.diagnostics`.')
        L.append('')
    infos = summary.get('info', 0)
    if infos:
        L.append(f'The {infos} informational notes (bypassed nodes, placeholder `...` statements, slow cooks, '
                 'unresolved references inside scripts) are in `meta.diagnostics` only.')
        L.append('')
    if meta.get('neverCooked'):
        nc = meta['neverCooked']
        L.append(f"### Never cooked\n\n{len(nc)} node(s) have never cooked, usually because nothing displays or uses them. "
                 'TouchDesigner checks a node for errors only when it cooks, so these may have problems this export cannot see '
                 '(marked `neverCooked` in the JSON): ' + ', '.join(f'`{p}`' for p in nc[:20]) + (', …' if len(nc) > 20 else '') + '.')
        L.append('')
    if meta.get('exportIssues'):
        L.append(f"### Exporter limitations\n\nThe exporter could not read {len(meta['exportIssues'])} item(s); see `meta.exportIssues`. "
                 'Those are gaps in this export, not necessarily problems in the project.')
        L.append('')

    entry_points = [n for n in _walk(network) if n.get('extensions') or n.get('externalFile')]
    if entry_points:
        L.append('## Extensions and external files')
        L.append('')
        for n in entry_points:
            bits = []
            if n.get('extensions'):
                bits.append('extensions: ' + ', '.join(str(e.get('name') or e.get('object')) for e in n['extensions']))
            ef = n.get('externalFile')
            if ef:
                if ef.get('url'):
                    bits.append('loaded from URL: ' + str(ef['url']))
                elif ef.get('resolvedPath'):
                    bits.append('file: ' + str(ef['resolvedPath'])
                                + (' (missing on disk)' if ef.get('existsOnDisk') is False else ''))
                else:
                    bits.append('File parameter is an expression that does not evaluate: ' + str(ef.get('expr')))
            L.append(f"- `{n['path']}`: " + '; '.join(bits))
        L.append('')

    noted = [n for n in _walk(network) if n.get('annotations')]
    if noted:
        L.append('## Notes in the network')
        L.append('')
        L.append('Annotations, comments and network boxes the authors left, by the COMP they sit in. They often explain '
                 'intent that the parameters do not. Full text and the nodes each one encloses are in `annotations`; '
                 'enclosed nodes have `annotatedBy`.')
        L.append('')
        for n in noted:
            L.append(f"- In `{n['path']}`:")
            for a in n['annotations']:
                head = f"**{a['title']}**" if a.get('title') else f"`{a['name']}`"
                line = f"  - {head} ({a['mode']})"
                if a.get('within'):
                    line += ' inside ' + ', '.join(f'`{w.rsplit("/", 1)[-1]}`' for w in a['within'])
                if a.get('encloses'):
                    names = [p.rsplit('/', 1)[-1] for p in a['encloses']]
                    line += ', around ' + ', '.join(f'`{x}`' for x in names[:8]) + (', …' if len(names) > 8 else '')
                if a.get('body'):
                    line += ': ' + _short(' '.join(a['body'].split()), 300)
                L.append(line)
        L.append('')

    iface = [n for n in _walk(network) if n.get('customPars')]
    if iface:
        L.append('## Component interfaces')
        L.append('')
        L.append('Custom parameters each component exposes, by page (full definitions in `customPars`). '
                 '`= value` is the current value; `[min..max]` is the range, `!` marking a clamped end.')
        L.append('')
        count = 0
        for n in iface:
            if count >= INTERFACE_MAX_LINES:
                L.append(f'- … truncated at {INTERFACE_MAX_LINES} parameters; see `customPars` in the JSON.')
                break
            L.append(f"- `{n['path']}`")
            for page, groups in n['customPars'].items():
                L.append(f'  - page **{page}**')
                for name, g in groups.items():
                    count += 1
                    L.append('    - ' + _iface_line(name, g))
        L.append('')

    L.append('## Network outline')
    L.append('')
    L.append('Indentation shows containment. `← name` lists what feeds the node (full wiring is in the JSON).')
    L.append('')
    lines = []
    if network:
        _outline(network, 0, lines)
    L.extend(lines)
    if len(lines) >= OUTLINE_MAX_LINES:
        L.append(f'- … outline truncated at {OUTLINE_MAX_LINES} lines; the JSON is complete.')
    L.append('')

    L.append('## JSON key guide')
    L.append('')
    L.append('Each node under `network` (children nest under `children`) can have:')
    L.append('')
    for k, v in (
        ('path / name / type / family', 'identity of the operator'),
        ('opId', 'TouchDesigner\'s operator id: stable across renames while TouchDesigner runs, not across reopening the project'),
        ('contentHash', 'on `datContent`: a short hash of the DAT text or table, to tell whether it changed'),
        ('detailFile / nodesInside', 'only in a split export: this COMP was moved to that file in the sidecar folder '
                                     '(the full node is under `node` there); `nodesInside` counts what it holds'),
        ('issues', 'errors, warnings and script errors recorded by TouchDesigner on this node (also in meta.diagnostics). '
                   'In `meta.diagnostics`, a TD error/warning lists the wired nodes it feeds (`downstream`), and a script '
                   'error on a DAT lists the operators that use that DAT (`usedBy`)'),
        ('upstreamIssues', 'nodes upstream (by wire) that have errors or warnings, nearest first: this node looks clean '
                           'but its input is broken. Fix the `from` node'),
        ('issuesInside', 'on a COMP whose children are not exported (depth limit, clone, excluded): counts of errors and '
                         'warnings TouchDesigner recorded inside it, the nodes involved and the first message'),
        ('neverCooked / outputNotRead', 'TouchDesigner has never cooked this node, so it has never checked it for errors. '
                                        'Its output is not read either, because reading it would cook the node'),
        ('flags', 'bypass, lock, renderOff, displayOff when set'),
        ('nodePos', 'position in the network editor'),
        ('tags, comment, docked, dockedTo', 'organisation metadata when present'),
        ('annotations', 'on a COMP: the annotations, comments and network boxes inside it, with `mode`, `title`, '
                        '`body`, `box` (network-editor units), `encloses` (paths of the nodes inside the box) and `within` '
                        '(annotations whose box contains this one). '
                        'Annotate COMPs are not listed as child nodes'),
        ('passedThroughComps', 'on a diagnostic: COMPs whose inside was not exported, so `downstream` assumes every output '
                               'of theirs is affected (it may list too much)'),
        ('inputConnectorOps / outputConnectorOps', 'on a COMP: the In / Out operator inside it behind each input / output connector'),
        ('annotatedBy', 'the annotations whose box encloses this node (path and title)'),
        ('cloneSource, childrenOmitted', 'this COMP clones a master; its children are not exported'),
        ('extensions', 'extension objects with method and attribute names'),
        ('externalFile', 'file on disk behind a DAT (resolvedPath, existsOnDisk, syncFile), or `url` when it loads from the web'),
        ('output', 'resolution/format (TOP), channel layout (CHOP), element counts (SOP/POP), table size (DAT)'),
        ('pages', 'parameters by page, only those not at their default (unless INCLUDE_DEFAULTS). Each has `mode`; '
                  '`val` for constants; `expr` or `bindExpr` for expressions/binds; `evaluated` for the current value; '
                  '`evalError` when an expression fails, with the underlying Python error in `cause`. '
                  "With OUTPUT_MODE 'compact' a constant is its bare value (`\"tx\": 0.5`)"),
        ('graph', 'top level, beside `meta` and `network`: every wire and resolved reference as rows of '
                  '`[kind, from, to, detail]`, pointing the way data flows. Kinds are `wire`, `into-comp`, `out-of-comp`, '
                  '`expression`, `bind`, `opParameter`, `export`. Use it to trace what feeds what without walking the tree'),
        ('inputs / outputs', 'wires with connector indices'),
        ('references', 'what this node depends on besides wires: `resolved` entries give `to` (target path), `via` '
                       '(`par:<name>` or `script`), `kind` (`expression`, `bind`, `opParameter` for parameters that name '
                       'operators, `export` for CHOP exports, with `channel`) and `targetPar` when a parameter is named; '
                       '`unresolved` lists references that point at nothing; `patterns` lists wildcard values such as `geo*` '
                       '(not expanded, because TouchDesigner filters the matches by type)'),
        ('referencedBy', 'the reverse: which nodes depend on this one, and how (same `via`/`kind`/`targetPar`). '
                         'Check it before renaming, moving or deleting a node'),
        ('datContent', 'DAT text or table, or a sidecarFile pointer'),
        ('scriptCheck', 'static Python findings: syntaxError, possiblyUndefinedNames, ellipsisPlaceholders'),
        ('chopData', 'snapshot of channel samples, or a sidecarFile pointer'),
        ('customPars', 'the component\'s interface: custom parameters by page, in dialog order, all of them '
                       '(also those at their default, marked `atDefault`). Each has `label`, `style` and its value '
                       '(as in `pages`; vectors such as XYZ have `size` and `values` per parameter), plus when they apply '
                       '`default`, `defaultExpr`, `range` (min/max, clampMin/clampMax, sliderMin/sliderMax), `menu` '
                       '(name/label) or `menuSource`, `help`, `enableExpr`, `enabled: false`, `readOnly`, `sequence`'),
        ('storage', 'operator storage keys with type and a short preview'),
    ):
        L.append(f'- `{k}`: {v}')
    L.append('')
    L.append('## Limits to keep in mind')
    L.append('')
    L.append('- CHOP samples, evaluated values and cook times are a snapshot taken at export time and change between exports.')
    L.append('- Reference mapping and the script check are static and heuristic. They read plain string paths only; '
             'computed paths, names created at runtime and code in other DATs can cause missing or false findings.')
    L.append('- Cook times (`cpuCookTime`, `gpuCookTime`) are the last measured cook as reported by TouchDesigner, in milliseconds.')
    L.append('- Reading a node\'s output (CHOP channels, DAT text, TOP resolution) makes TouchDesigner cook it if it is out of date. '
             'The export skips that for nodes that have never cooked, but nodes already cooking may cook once more while it runs.')
    L.append('')
    if meta.get('sidecarFiles'):
        L.append('## Sidecar files')
        L.append('')
        for sf in meta['sidecarFiles']:
            L.append(f"- `{sf['file']}` ({sf['type']}) for `{sf['operator']}`")
        L.append('')
    return '\n'.join(L)


# -- Relationship graph, summary mode, JSONL ------------------------------------

def _build_graph():
    """
    Every wire and resolved reference between exported nodes, as one edge list.
    Edges point the way data flows: from the node that provides to the node that uses it.
    """
    edges = set()
    for path, node in _node_index.items():
        for i in node.get('inputs', []):
            edges.add(('wire', i['fromPath'], path, f"{i.get('fromIndex')}->{i.get('toIndex')}"))
        for c in node.get('inputConnectorOps', []):
            edges.add(('into-comp', path, c['op'], f"input {c['index']}"))
        for c in node.get('outputConnectorOps', []):
            edges.add(('out-of-comp', c['op'], path, f"output {c['index']}"))
    for owner, refs in _refs.items():
        if owner not in _node_index:
            continue
        for r in refs['resolved']:
            if r['to'] == owner:
                continue
            detail = r['via']
            if r.get('targetPar'):
                detail += f" <- par {r['targetPar']}"
            if r.get('channel'):
                detail += f" <- channel {r['channel']}"
            edges.add((r.get('kind') or 'reference', r['to'], owner, detail))
    return {
        'about': ('Every wire and resolved reference, one edge per row: [kind, from, to, detail], pointing the way data '
                  'flows (from the node that provides to the node that uses it). Kinds: "wire" (detail: output '
                  'connector->input connector); "into-comp" / "out-of-comp" (a COMP connector and the In / Out operator '
                  'behind it); "expression", "bind", "opParameter", "export" and "reference" (detail: where the '
                  'reference is written, `par:<name>` or `script`).'),
        'columns': ['kind', 'from', 'to', 'detail'],
        'edges': [list(e) for e in sorted(edges, key=lambda e: (e[2], e[0], e[1], e[3]))],
    }


# Left out of each node in OUTPUT_MODE 'summary' (the diagnostics were still made from them).
_SUMMARY_DROP = {'pages', 'paramErrors', 'customPars', 'datContent', 'chopData', 'storage', 'extensions',
                 'nodePos', 'referencedBy', 'references'}


def _strip_summary(node):
    """A copy of the tree with only structure and problems (OUTPUT_MODE 'summary')."""
    if node is None:
        return None
    drop = set(_SUMMARY_DROP)
    if not WRITE_GRAPH:   # without the graph, keep each node's references
        drop -= {'references', 'referencedBy'}
    out = {k: v for k, v in node.items() if k not in drop and k != 'children'}
    refs = node.get('references') or {}
    if 'references' in drop and refs.get('unresolved'):
        out['references'] = {'unresolved': refs['unresolved']}   # broken references stay visible on the node
    if node.get('children'):
        out['children'] = [_strip_summary(c) for c in node['children']]
    return out


def _jsonl_lines(head, network):
    """Line 1: meta (and graph); then one line per node, children replaced by their paths."""
    lines = [json.dumps(dict(head, jsonl='line 1 is meta and graph; each other line is one node, '
                                         'children listed by path in childPaths'), default=str, **_DUMP_KW)]
    for n in _walk(network):
        flat = {k: v for k, v in n.items() if k != 'children'}
        if n.get('children'):
            flat['childPaths'] = [c['path'] for c in n['children']]
        lines.append(json.dumps(flat, default=str, **_DUMP_KW))
    return lines


# -- Main export ---------------------------------------------------------------

try:
    # Reset state from any previous run
    _export_issues = []
    _diagnostics   = []
    _diag_keys     = set()
    _logged_eval   = set()
    _refs          = {}
    _ref_seen      = {}
    _node_index    = {}
    _cook_samples  = []
    _never_cooked  = []
    _annotated_by  = {}
    _full_parts    = {}
    _excluded      = []
    _skipped_system = []
    _skipped_system_nodes = [0]
    _node_count    = 0
    _t0            = time.time()
    _once          = set()
    _sidecar_files = []
    _compare_light = False

    if OUTPUT_MODE not in ('full', 'compact', 'summary'):
        _log_export_issue(None, 'options', ValueError(f"OUTPUT_MODE {OUTPUT_MODE!r} is not 'full', 'compact' or 'summary'; used 'full'"))
        OUTPUT_MODE = 'full'
    if OUTPUT_FORMAT not in ('json', 'jsonl'):
        _log_export_issue(None, 'options', ValueError(f"OUTPUT_FORMAT {OUTPUT_FORMAT!r} is not 'json' or 'jsonl'; used 'json'"))
        OUTPUT_FORMAT = 'json'
    if OUTPUT_MODE == 'compact':
        _DUMP_KW = {'separators': (',', ':')}
    elif OUTPUT_FORMAT == 'jsonl':
        _DUMP_KW = {}
    else:
        _DUMP_KW = {'indent': 2}

    # Set up output paths
    _project_name  = os.path.splitext(project.name)[0]
    # TouchDesigner's incremental save renames show.toe -> show.1.toe -> show.2.toe; without
    # stripping the number every save would start a new export file and sidecar folder.
    _export_base   = re.sub(r'\.\d+$', '', _project_name) if STRIP_SAVE_NUMBER else _project_name
    _export_name   = f'{_export_base}_network_export'
    _main_file     = f'{_export_name}.{OUTPUT_FORMAT}'
    _export_dir    = project.folder
    _sidecar_dir   = os.path.join(_export_dir, _export_name + '_files')
    os.makedirs(_fs(_sidecar_dir), exist_ok=True)
    _prev, _prev_problem = (None, None)
    if COMPARE_WITH_PREVIOUS:   # must happen before the folder is cleaned and the JSON overwritten
        _prev, _prev_problem = _load_previous(os.path.join(_export_dir, f'{_export_name}.json'), _sidecar_dir)
    _stale_removed = _clear_old_outputs(_sidecar_dir)

    # Identify the script DAT. When run from the Textport, `me` is not a DAT
    # (it can be the root), so nothing is excluded and paths resolve from '/'.
    _script = me if (me is not None and getattr(me, 'family', None) == 'DAT') else None
    _self_path = _script.path if _script is not None else None

    # Resolve the root operator relative to the script DAT's parent COMP
    # (not relative to '/', which is what the Textport would do).
    if START_PATH.startswith('/'):
        root = op(START_PATH)
    elif _script is not None:
        base = _script.parent()
        if START_PATH in ('..', '.', ''):
            root = base
        else:
            root = base.op(START_PATH) if base is not None else None
    else:
        # Not run from a DAT (e.g. exec() in the Textport): use the network the
        # current pane is showing, else the project root.
        root = None
        try:
            root = ui.panes.current.owner
        except Exception:
            root = None
        if root is None:
            root = op('/')
    if root is None:
        root = op('/')

    print(f"Exporting from {root.path} (script DAT: {_self_path or 'none; run from the Textport'})")
    network = serialize_op(root)

    _attach_references_and_backrefs()
    _enrich_unresolved()
    _attach_issue_context()
    _attach_annotations()
    _graph = _build_graph() if WRITE_GRAPH else None

    # Diagnostics: worst first, then by path
    _order = {'error': 0, 'warning': 1, 'info': 2}
    _diagnostics.sort(key=lambda d: (_order[d['severity']], d['path'], d['kind']))
    _summary = {s: sum(1 for d in _diagnostics if d['severity'] == s) for s in ('error', 'warning', 'info')}

    # Slow cooks (info), from the last measured cook of each node
    _slowest = sorted(
        (c for c in _cook_samples if (c['cpuCookTime'] or 0) + (c['gpuCookTime'] or 0) > 0),
        key=lambda c: (c['cpuCookTime'] or 0) + (c['gpuCookTime'] or 0), reverse=True)[:10]
    for c in _slowest:
        total_ms = (c['cpuCookTime'] or 0) + (c['gpuCookTime'] or 0)
        if total_ms >= SLOW_COOK_MS:
            _add_diag('info', 'slow-cook', c['path'],
                      f"last cook took {total_ms:.2f} ms (cpu {c['cpuCookTime']}, gpu {c['gpuCookTime']})")
    _diagnostics.sort(key=lambda d: (_order[d['severity']], d['path'], d['kind']))
    _summary = {s: sum(1 for d in _diagnostics if d['severity'] == s) for s in ('error', 'warning', 'info')}

    _readme_name = '00_README.md'

    _changes = None
    if COMPARE_WITH_PREVIOUS:
        if _prev is not None:
            try:
                _changes = _compare_exports(_prev, network, _diagnostics)
            except Exception as e:
                _log_export_issue(root, 'comparing with the previous export', e)
                _changes = {'note': f'comparison failed: {type(e).__name__}: {e}'}
        else:
            _changes = {'note': _prev_problem}
        _prev = None   # free it

    data = {
        'meta': {
            'exportedAt':    datetime.datetime.now().isoformat(),
            'scriptVersion': SCRIPT_VERSION,
            'tdVersion':     str(app.version),
            'tdBuild':       str(app.build),
            'projectName':   _project_name,
            'projectFolder': _export_dir,
            'tdProcess':     os.getpid(),   # opId values only match between exports made by the same process
            'rootPath':      network['path'] if network else None,
            'stats': dict({'nodesVisited': _node_count, 'seconds': round(time.time() - _t0, 1)},
                          **({'systemNodesSkipped': _skipped_system_nodes[0]} if _skipped_system else {})),
            'skippedSystemComps': _skipped_system or None,
            'howToRead': (
                f'Start with {_export_name}_files/{_readme_name} if present: it summarises the diagnostics and '
                'outlines the network. Problems found in the project are in meta.diagnostics (severity, kind, path, message); '
                'problems the exporter itself had are in meta.exportIssues.'
                + (' This is a JSONL export: line 1 holds meta and graph, each other line one node (children by path in childPaths).'
                   if OUTPUT_FORMAT == 'jsonl' else '')
                + (" Made with OUTPUT_MODE 'summary': no parameters, DAT content, CHOP samples or custom parameters."
                   if OUTPUT_MODE == 'summary' else '')
                + (" Made with OUTPUT_MODE 'compact': constant parameters are bare values."
                   if OUTPUT_MODE == 'compact' else '')
            ),
            'outputMode':    OUTPUT_MODE,
            'graphEdges':    len(_graph['edges']) if _graph else None,
            'connectionsFile': f'{_export_name}_files/02_connections.tsv' if (_graph and WRITE_CONNECTIONS_TSV) else None,
            'readme':        f'{_export_name}_files/{_readme_name}' if WRITE_README else None,
            'diagnosticSummary': _summary,
            'changes': _changes,
            'neverCooked': _never_cooked,
            'diagnostics':   _diagnostics if _diagnostics else None,
            'exportIssues':  _export_issues if _export_issues else None,
            'performance': {
                'note': 'Last measured cook per node as reported by TouchDesigner (milliseconds). A snapshot; varies between exports.',
                'slowestNodes': _slowest,
            } if _slowest else None,
            'excludedPaths': _excluded[:200] if _excluded else None,
            'options': {
                'startPath':          START_PATH,
                'maxDepth':           MAX_DEPTH,
                'includeDefaults':    INCLUDE_DEFAULTS,
                'includeChopSamples': INCLUDE_CHOP_SAMPLES,
                'includeDatTables':   INCLUDE_DAT_TABLES,
                'maxDatChars':        MAX_DAT_CHARS,
                'maxChopSamples':     MAX_CHOP_SAMPLES,
                'evaluatePars':       EVALUATE_PARS,
                'excludePaths':       EXCLUDE_PATHS or None,
                'includeOnly':        INCLUDE_ONLY or None,
                'skipCloneChildren':  SKIP_CLONE_CHILDREN,
                'checkScripts':       CHECK_SCRIPTS,
                'mapReferences':      MAP_REFERENCES,
                'stripSaveNumber':    STRIP_SAVE_NUMBER,
                'outputMode':         OUTPUT_MODE,
                'outputFormat':       OUTPUT_FORMAT,
                'writeGraph':         WRITE_GRAPH,
                'writeConnectionsTsv': WRITE_CONNECTIONS_TSV if WRITE_GRAPH else None,
                'skipSystemComps':    SYSTEM_COMPS if SKIP_SYSTEM_COMPS else False,
            },
            'sidecarFolder': (_export_name + '_files') if _sidecar_files else None,
            'sidecarNote': (
                'Some large DAT or CHOP payloads were written as separate files '
                'in the sidecar folder rather than inlined here. Each affected node '
                'has a "sidecarFile" key naming the file and a "sidecarNote" key '
                'explaining its contents. The full manifest is in "sidecarFiles" below.'
            ) if _sidecar_files else None,
            'sidecarFiles': _sidecar_files if _sidecar_files else None,
        },
    }
    if _graph:
        data['graph'] = _graph
    _network_out = _strip_summary(network) if OUTPUT_MODE == 'summary' else network
    data['network'] = _network_out

    # Strip None values from meta (and from the options block) for cleanliness
    data['meta']['options'] = {k: v for k, v in data['meta']['options'].items() if v is not None}
    data['meta'] = {k: v for k, v in data['meta'].items() if v is not None}

    output_path = os.path.join(_export_dir, _main_file)
    json_str    = json.dumps(data, default=str, **_DUMP_KW)

    # Large exports: move big COMP subtrees into part files so no file is too big to read at once.
    # A JSONL export needs no split: every node is already its own line.
    _parts, _part_files = {}, []
    if OUTPUT_FORMAT == 'json' and SPLIT_JSON_OVER_KB and len(json_str) > SPLIT_JSON_OVER_KB * 1024:
        _parts = _plan_split(_network_out, SPLIT_PART_KB * 1024)
        if _parts:
            data['meta']['split'] = {
                'note': (f'The export was larger than {SPLIT_JSON_OVER_KB} KB, so COMP subtrees larger than '
                         f'{SPLIT_PART_KB} KB were moved into separate files in the sidecar folder. In the tree, '
                         'each moved COMP is a stub with "detailFile"; that file holds the full node under "node". '
                         'Diagnostics, references and the index stay complete in this file.'),
                'parts': sorted(set(_parts.values())),
            }
    _index = _build_index(data['meta'], network, _parts, _main_file, _graph) if (WRITE_INDEX and network) else None
    if _index is not None:
        data['meta']['index'] = f'{_export_name}_files/01_index.json'

    if WRITE_README:   # built from the whole tree, before any subtree is replaced by a stub
        with open(_fs(os.path.join(_sidecar_dir, _readme_name)), 'w', encoding='utf-8') as f:
            f.write(_build_readme(data['meta'], network))

    if _parts:
        for fname, node in _apply_split(_network_out, _parts):
            _part_files.append(fname)
            with open(_fs(os.path.join(_sidecar_dir, fname)), 'w', encoding='utf-8') as f:
                json.dump({'partOf': _main_file, 'path': node['path'], 'node': node}, f, default=str, **_DUMP_KW)
    if OUTPUT_FORMAT == 'jsonl':
        _head = {'meta': data['meta']}
        if _graph:
            _head['graph'] = _graph
        json_str = '\n'.join(_jsonl_lines(_head, _network_out)) + '\n'
    else:
        json_str = json.dumps(data, default=str, **_DUMP_KW)
    with open(_fs(output_path), 'w', encoding='utf-8') as f:
        f.write(json_str)
    # The other format's main file would now be stale next to this one: remove it (that exact name only).
    _other = os.path.join(_export_dir, f"{_export_name}.{'json' if OUTPUT_FORMAT == 'jsonl' else 'jsonl'}")
    if os.path.isfile(_fs(_other)):
        try:
            os.remove(_fs(_other))
        except Exception as e:
            _log_export_issue(None, f'removing {os.path.basename(_other)}', e)
    if _index is not None:
        with open(_fs(os.path.join(_sidecar_dir, '01_index.json')), 'w', encoding='utf-8') as f:
            json.dump(_index, f, indent=1, default=str)
    if _graph and WRITE_CONNECTIONS_TSV:
        def _tsv_cell(v):
            return ' '.join(str(v if v is not None else '').split())   # no tabs or line breaks inside a cell
        with open(_fs(os.path.join(_sidecar_dir, '02_connections.tsv')), 'w', encoding='utf-8') as f:
            f.write('\t'.join(_graph['columns']) + '\n')
            for e in _graph['edges']:
                f.write('\t'.join(_tsv_cell(x) for x in e) + '\n')

    if WRITE_TIMESTAMPED_COPY:
        _history_dir = os.path.join(_export_dir, _export_name + '_history')
        os.makedirs(_fs(_history_dir), exist_ok=True)
        _stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        with open(_fs(os.path.join(_history_dir, f'{_export_name}_{_stamp}.{OUTPUT_FORMAT}')), 'w', encoding='utf-8') as f:
            f.write(json_str)

    print(f"Exported network to: {output_path}")
    if _stale_removed:
        print(f"Removed {_stale_removed} file(s) left in the sidecar folder by the previous export")
    if WRITE_README:
        print(f"README: {os.path.join(_sidecar_dir, _readme_name)}")
    if _sidecar_files:
        print(f"Sidecar files ({len(_sidecar_files)}) written to: {_sidecar_dir}/")
        for sf in _sidecar_files:
            print(f"  {sf['file']}  ({sf['type']}  @  {sf['operator']})")
    print(f"Script version: {SCRIPT_VERSION}   ({_node_count} nodes in {time.time() - _t0:.1f}s)")
    print(f"Mode: {OUTPUT_MODE}, format: {OUTPUT_FORMAT}" + (f", graph: {len(_graph['edges'])} edges" if _graph else ''))
    print(f"Total JSON size: {len(json_str) / 1024:.1f} KB" + (f"  (split: {len(_part_files)} part file(s) in the sidecar folder)" if _part_files else ''))
    print(f"Diagnostics: {_summary['error']} errors, {_summary['warning']} warnings, "
          f"{_summary['info']} info  (see meta.diagnostics)")
    if _export_issues:
        print(f"Export script issues: {len(_export_issues)}  (see meta.exportIssues)")
    if any(d['kind'] == 'broken-expression' for d in _diagnostics):
        print("Note: some parameter expressions failed to evaluate (listed in meta.diagnostics as broken-expression).")
        print("      When started with Run Script (Cmd/Ctrl+R), TouchDesigner may report a run error after this script finishes; this is expected,")
        print("      and the export is complete. Set EVALUATE_PARS = False to suppress it.")
    print("Export complete.")
except Exception:
    import traceback
    print("EXPORT FAILED:\n" + traceback.format_exc())
