"""Resolve Cpyte names and types, validate operations, and annotate the AST.

This stage runs after parsing and before LLVM lowering. It manages scopes and
imports, checks declarations and expressions, and reports source diagnostics
without generating machine code.
"""

import functools
import hashlib
import os
import re
import subprocess
import sys
import tempfile

# The LSP re-analyzes the edited document on every keystroke (debounced), while
# imported modules rarely change. Cache a semantically stamped imported AST by
# file version so repeat analyses replay only the cheap symbol registration.
# Bounded to avoid growing without limit in long editor sessions.
_IMPORTED_AST_CACHE: dict[tuple, list] = {}
_IMPORTED_AST_CACHE_LIMIT = 256

# Directory indexes for CPM package lookups, keyed by (path, mtime_ns) so a
# new install/edit invalidates them automatically without a full workspace scan.
_DIR_INDEX_CACHE: dict[tuple, object] = {}
_DIR_INDEX_CACHE_LIMIT = 128


def _dir_entries(path):
    """Cached ``sorted(os.listdir(path))`` keyed by directory mtime."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_mtime_ns)
    cached = _DIR_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        entries = sorted(os.listdir(path))
    except OSError:
        entries = []
    if len(_DIR_INDEX_CACHE) >= _DIR_INDEX_CACHE_LIMIT:
        _DIR_INDEX_CACHE.clear()
    _DIR_INDEX_CACHE[key] = entries
    return entries


def _package_submodule_index(version_dir):
    """Map ``<stem>.cpy`` basenames to paths under ``version_dir`` (cached)."""
    try:
        st = os.stat(version_dir)
    except OSError:
        return {}
    key = ("submodules", version_dir, st.st_mtime_ns)
    cached = _DIR_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    found = {}
    for rootd, _dirs, files in os.walk(version_dir):
        for fname in files:
            if fname.endswith(".cpy"):
                found.setdefault(fname[:-4], []).append(os.path.join(rootd, fname))
    if len(_DIR_INDEX_CACHE) >= _DIR_INDEX_CACHE_LIMIT:
        _DIR_INDEX_CACHE.clear()
    _DIR_INDEX_CACHE[key] = found
    return found


@functools.lru_cache(maxsize=1)
def _get_multiarch():
    for cc in ("cc", "gcc", "clang"):
        try:
            r = subprocess.run(
                [cc, "-print-multiarch"], capture_output=True, text=True, timeout=5
            )
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


@functools.lru_cache(maxsize=1)
def _get_sdk_paths():
    """Auto-discover system include/SDK roots across macOS, Linux and Windows."""
    paths = []

    if sys.platform == "darwin":
        try:
            sdk = subprocess.run(
                ["xcrun", "--show-sdk-path"], capture_output=True, text=True, timeout=5
            )
            if sdk.returncode == 0 and sdk.stdout.strip():
                paths.append(sdk.stdout.strip())
        except (OSError, subprocess.TimeoutExpired):
            pass
        for base in (
            "/Library/Developer/CommandLineTools/SDKs",
            "/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs",
        ):
            if os.path.isdir(base):
                for entry in sorted(os.listdir(base), reverse=True):
                    full = os.path.join(base, entry)
                    if (
                        os.path.isdir(full)
                        and entry.startswith("MacOSX")
                        and full not in paths
                    ):
                        paths.append(full)
        for p in ("/usr/local/include", "/usr/include"):
            if os.path.isdir(p) and p not in paths:
                paths.append(p)

    elif sys.platform == "win32":
        roots = []
        windows_sdk = os.environ.get("WindowsSdkDir")
        if windows_sdk:
            roots.append(os.path.join(windows_sdk, "Include"))
        pf = os.environ.get("ProgramFiles(x86)") or os.environ.get("ProgramFiles")
        if pf:
            roots.append(os.path.join(pf, "Windows Kits", "10", "Include"))
            roots.append(os.path.join(pf, "Windows Kits", "8.1", "Include"))
        vctools = os.environ.get("VCToolsInstallDir")
        if vctools:
            roots.append(os.path.join(vctools, "include"))
        for root in roots:
            if not os.path.isdir(root):
                continue
            versioned = [
                d
                for d in sorted(os.listdir(root), reverse=True)
                if re.match(r"^\d+(\.\d+)+", d)
            ]
            candidates = (
                [os.path.join(root, d) for d in versioned] if versioned else [root]
            )
            for c in candidates:
                if os.path.isdir(c) and c not in paths:
                    paths.append(c)
        for p in ("C:/msys64/usr/include", "C:/msys2/usr/include"):
            if os.path.isdir(p) and p not in paths:
                paths.append(p)

    else:
        for p in ("/usr/local/include", "/usr/include"):
            if os.path.isdir(p) and p not in paths:
                paths.append(p)
        multiarch = _get_multiarch()
        if multiarch:
            cand = os.path.join("/usr/include", multiarch)
            if os.path.isdir(cand) and cand not in paths:
                paths.append(cand)

    return paths


from .astparse import (
    AddrOf,
    AsExpr,
    Assert,
    Assign,
    Attr,
    BinOp,
    BorrowExpr,
    Break,
    Call,
    CastExpr,
    CCode,
    ClassDef,
    Continue,
    DeferStmt,
    DelStmt,
    Deref,
    EnumDef,
    ExprStmt,
    FString,
    FuncDef,
    FuncPtrRef,
    If,
    IfExp,
    Import,
    Index,
    InlineAsm,
    Input,
    InputBig,
    InputStr,
    KeywordArg,
    ListLit,
    Llvm,
    MoveExpr,
    NewExpr,
    Number,
    ParseError,
    Print,
    ProtocolDef,
    Raise,
    Return,
    Signed67,
    SizeOf,
    String,
    StructDef,
    Switch,
    Try,
    TypeAlias,
    _TYPE_NAMES,
    UnaryOp,
    VarDecl,
    Variable,
    While,
    parse_file,
)
from .clib import (
    _framework_name_from_path,
    parse_c_source,
    parse_header_file,
    parse_llvm_ir_text,
    resolve_library,
)
from .fnptr import fn_type_str, is_fn_type, parse_fn_type_str
from .extension_hooks import (
    CompilerContext,
    DiagnosticSeverity,
    HookLoadError,
    HookLoader,
    get_global_hook_dispatcher,
    get_global_hook_registry,
)
from .int_types import (
    INT_TYPES,
    PTR_WIDTH_TYPES,
    WIDE_INT_TYPES,
    int_coercible,
)
from .lexar import Lexer, LexerError, TokenType, register_keywords
from .package_manifest import (
    ManifestParser,
    cpm_module_roots,
    get_global_registry,
    iter_cpm_version_dirs,
    package_name_from_import,
    sort_cpm_versions,
)

_ARRAY_SUFFIX_RE = re.compile(r"^(.*)\[\d*\]$")
_FIXED_ARRAY_RE = re.compile(r"^(.*?)\[(\d+)\]$")


def _array_back(t):
    """Element type of an array type `T[]` / `T[N]`, or None if not an array."""
    if not isinstance(t, str):
        return None
    m = _ARRAY_SUFFIX_RE.match(t)
    return m.group(1) if m else None


def _array_family(t):
    """Normalize `T[N]` to `T[]`. Both are `T*` at the LLVM level, so type
    compatibility checks treat a fixed-size array as an array of its element."""
    b = _array_back(t)
    return b + "[]" if b is not None else t


def _c(text, *styles):
    """Colorize `text` with ANSI codes when stdout is a terminal (and color is
    not disabled). Falls back to plain text for piped/non-tty output."""
    import os
    import sys

    if os.environ.get("NO_COLOR"):
        return text
    if os.environ.get("CLICOLOR") == "0" and not (
        os.environ.get("FORCE_COLOR") or os.environ.get("CLICOLOR_FORCE")
    ):
        return text
    forced = bool(os.environ.get("FORCE_COLOR")) or bool(
        os.environ.get("CLICOLOR_FORCE")
    )
    stream = sys.stderr if sys.stderr else sys.stdout
    if not forced and not getattr(stream, "isatty", lambda: False)():
        return text
    codes = {
        "bold": 1,
        "dim": 2,
        "italic": 3,
        "underline": 4,
        "black": 30,
        "red": 31,
        "green": 32,
        "yellow": 33,
        "blue": 34,
        "magenta": 35,
        "cyan": 36,
        "white": 37,
        "bright_red": 91,
        "bright_green": 92,
        "bright_yellow": 93,
        "bright_blue": 94,
        "bright_magenta": 95,
        "bright_cyan": 96,
        "bright_white": 97,
        "bright_black": 90,
    }
    parts = [str(codes[s]) for s in styles if s in codes]
    if not parts:
        return text
    return "\x1b[%sm%s\x1b[0m" % (";".join(parts), text)


class Diagnostic:
    __slots__ = ("code", "level", "message", "note", "span", "token")

    def __init__(
        self,
        message: str,
        token=None,
        note: str | None = None,
        level: str = "error",
        span: int = 0,
        code: str | None = None,
    ):
        self.message = message
        self.token = token
        self.note = note
        self.level = level
        # Length of the underlined region in characters (0 => single caret).
        self.span = span
        self.code = code


_LEVEL_COLORS = {
    "error": "bright_red",
    "strict-error": "magenta",
    "warning": "bright_yellow",
    "strict-warning": "yellow",
}
_LEVEL_LABEL = {
    "error": "error",
    "strict-error": "error",
    "warning": "warning",
    "strict-warning": "warning",
}


class Reporter:
    def __init__(self, source: str):
        self.source = source
        self.lines = source.split("\n")
        self.diagnostics: list[Diagnostic] = []
        self._error_count = 0
        self._warning_count = 0

    def _code(self, prefix: str, explicit: str | None) -> str:
        """Return an error/warning code. Explicit codes are used verbatim;
        otherwise a unique `E####` / `W####` is generated."""
        if explicit:
            return explicit
        if prefix == "E":
            self._error_count += 1
            return f"E{self._error_count:04d}"
        self._warning_count += 1
        return f"W{self._warning_count:04d}"

    def error(
        self,
        message: str,
        token=None,
        note: str | None = None,
        span: int = 0,
        code: str | None = None,
    ):
        self.diagnostics.append(
            Diagnostic(
                message,
                token,
                note,
                level="error",
                span=span,
                code=self._code("E", code),
            )
        )

    def strict_error(
        self, message: str, token=None, note: str | None = None, code: str | None = None
    ):
        self.diagnostics.append(
            Diagnostic(
                message,
                token,
                note,
                level="strict-error",
                code=self._code("E", code),
            )
        )

    def strict_warning(
        self, message: str, token=None, note: str | None = None, code: str | None = None
    ):
        self.diagnostics.append(
            Diagnostic(
                message,
                token,
                note,
                level="strict-warning",
                code=self._code("W", code),
            )
        )

    def warning(
        self,
        message: str,
        token=None,
        note: str | None = None,
        span: int = 0,
        code: str | None = None,
    ):
        self.diagnostics.append(
            Diagnostic(
                message,
                token,
                note,
                level="warning",
                span=span,
                code=self._code("W", code),
            )
        )

    def has_errors(self) -> bool:
        return any(d.level in ("error", "strict-error") for d in self.diagnostics)

    def display(self) -> str:
        if not self.diagnostics:
            return ""

        diags = self._sorted_deduped(self.diagnostics)

        # Recolor the message with its level and render each diagnostic.
        parts = []
        for diag in diags:
            parts.append(self._format(diag))

        err_count = sum(1 for d in diags if d.level in ("error", "strict-error"))
        warn_count = sum(1 for d in diags if d.level in ("strict-warning", "warning"))
        if err_count or warn_count:
            bits = []
            if err_count:
                plural = "s" if err_count > 1 else ""
                bits.append(f"{err_count} semantic error{plural}")
            if warn_count:
                plural = "s" if warn_count > 1 else ""
                bits.append(f"{warn_count} warning{plural}")
            summary = "found: " + ", ".join(bits) + "."
            parts.append(_c(summary, "bold"))
        return "\n".join(parts)

    @staticmethod
    def _sorted_deduped(diags):
        """Return diagnostics ordered by (line, column) with exact duplicates
        removed, keeping only the first occurrence of a repeated diagnostic."""
        key = lambda d: (
            d.token.line if d.token is not None else -1,
            d.token.column if d.token is not None else -1,
            d.level,
            d.message,
        )
        seen = set()
        out = []
        for d in sorted(diags, key=key):
            sig = (d.level, d.message, d.note, key(d))
            if sig in seen:
                continue
            seen.add(sig)
            out.append(d)
        return out

    def _format(self, diag: Diagnostic) -> str:
        color = _LEVEL_COLORS.get(diag.level, "bright_red")
        label = _LEVEL_LABEL.get(diag.level, diag.level)
        bare = diag.token is None
        code = diag.code if diag.code else ""
        if bare:
            head = f"{label}: {diag.message}"
            if code:
                head = f"{label} {code}: {diag.message}"
            head = _c(head, color)
            lines = [head]
            if diag.note:
                lines.append(_c(f"  help: {diag.note}", "bright_black"))
            return "\n".join(lines)

        line = diag.token.line
        col = diag.token.column
        src = self.lines[line - 1] if 0 < line <= len(self.lines) else ""

        span = diag.span
        if span <= 0:
            # Default span: the length of the token value when available.
            val = getattr(diag.token, "value", None)
            span = len(val) if isinstance(val, str) and val else 1
        # Clamp the span to the source line so we don't underline past the end.
        span = max(1, min(span, max(1, len(src) - col + 1)))

        width = len(str(line))
        gutter = " " * width
        line_no = _c(str(line).rjust(width), "bright_cyan")

        loc = f"[{line}:{col}]"
        if code:
            loc = f"[{line}:{col}] {code}"
        head = _c(f"{label}{loc} {diag.message}", color)
        lines = [
            head,
            f"{gutter} |",
            f"{line_no} | {src}",
        ]

        underline = "^" * span
        marker_col = max(0, col - 1)
        lines.append(f"{gutter} | {_c(' ' * marker_col + underline, color)}")
        if diag.note:
            lines.append(_c(f"{gutter} |", "bright_black"))
            lines.append(_c(f"{gutter} = help: {diag.note}", "bright_black"))

        return "\n".join(lines)


class Symbol:
    __slots__ = (
        "const_value",
        "dynamic",
        "initialized",
        "kind",
        "node",
        "type",
    )

    def __init__(
        self, kind: str, type_: str | None = None, node=None, initialized: bool = True
    ):
        self.kind = kind
        self.type = type_
        self.node = node
        self.const_value = None
        self.initialized = bool(initialized)
        self.dynamic = False


class Scope:
    def __init__(self, parent: "Scope | None" = None):
        self.parent = parent
        self.symbols: dict[str, Symbol] = {}

    def define(self, name: str, symbol: Symbol):
        self.symbols[name] = symbol

    def undefine(self, name: str):
        self.symbols.pop(name, None)

    def lookup(self, name: str) -> Symbol | None:
        if name in self.symbols:
            return self.symbols[name]
        if self.parent is not None:
            return self.parent.lookup(name)
        return None

    def lookup_local(self, name: str) -> Symbol | None:
        return self.symbols.get(name)


def _is_literal_zero(node) -> bool:
    if not isinstance(node, Number):
        return False
    if node.inferred_type == "float":
        return False
    try:
        return int(node.value, 0) == 0
    except (ValueError, TypeError):
        return False


_HEAP_ALLOC_FNS = ("malloc", "calloc", "realloc")


def _coerce_assign_ok(src_t, dst_t):
    """Assignment/type compatibility check - permissive for existing code,
    with stricter rules for pointer/type safety."""
    if src_t is None or dst_t is None or src_t == dst_t:
        return True
    if src_t == "auto" or dst_t == "auto":
        return True
    if src_t == "dynamic" or dst_t == "dynamic":
        return True
    if dst_t == "void*" and src_t.endswith("*"):
        return True
    if src_t == "void*" and dst_t.endswith("*"):
        return True
    if src_t.endswith("*") and dst_t.endswith("*"):
        # Be more strict - different pointer types usually incompatible
        # But allow class hierarchies and void* style conversions
        if src_t == dst_t:
            return True
        if src_t == "void*" or dst_t == "void*":
            return True
        # Allow struct/class pointer conversions in some cases
        if src_t.startswith("struct ") or src_t.startswith("class "):
            if dst_t.startswith("struct ") or dst_t.startswith("class "):
                return True
        return src_t == dst_t
    if dst_t in ("str", "char") and src_t in ("str", "char"):
        return True
    if dst_t == "str" and (src_t.endswith("*") or src_t == "char"):
        return True
    if src_t == "str" and (dst_t.endswith("*") or dst_t == "char"):
        return True
    # Any integer spelling converts to any other integer spelling (C-like
    # extension/truncation), covering `bit`/`ubit`/`byte`/`ubyte`/`short`/
    # `ushort`/`uint` alongside the original ABI spellings.
    if int_coercible(src_t, dst_t):
        return True
    # big/ubig accepts any integer spelling and vice versa
    if (src_t in ("big", "ubig") and dst_t in INT_TYPES) or (
        dst_t in ("big", "ubig") and src_t in INT_TYPES
    ):
        return True
    # big/ubig compatibility
    if (src_t, dst_t) in (
        ("big", "int"),
        ("big", "int64"),
        ("big", "uint64"),
        ("int", "big"),
        ("int64", "big"),
        ("uint64", "big"),
        ("ubig", "big"),
        ("big", "ubig"),
    ):
        return True
    if (src_t, dst_t) in (
        ("ubig", "int"),
        ("ubig", "int64"),
        ("ubig", "uint64"),
        ("int", "ubig"),
        ("int64", "ubig"),
        ("uint64", "ubig"),
    ):
        return True
    return (src_t, dst_t) in (
        ("int", "int64"),
        ("int", "uint64"),
        ("int", "size_t"),
        ("int", "ssize_t"),
        ("int", "ptrdiff_t"),
        ("int", "intptr_t"),
        ("int", "uintptr_t"),
        ("int64", "uint64"),
        ("int64", "size_t"),
        ("int64", "ssize_t"),
        ("int64", "ptrdiff_t"),
        ("int64", "intptr_t"),
        ("int64", "uintptr_t"),
        ("uint64", "int64"),
        ("uint64", "size_t"),
        ("uint64", "ssize_t"),
        ("uint64", "ptrdiff_t"),
        ("uint64", "intptr_t"),
        ("uint64", "uintptr_t"),
        ("size_t", "int"),
        ("size_t", "int64"),
        ("size_t", "uint64"),
        ("ssize_t", "int"),
        ("ssize_t", "int64"),
        ("ssize_t", "uint64"),
        ("ptrdiff_t", "int"),
        ("ptrdiff_t", "int64"),
        ("ptrdiff_t", "ssize_t"),
        ("intptr_t", "int"),
        ("intptr_t", "int64"),
        ("intptr_t", "ssize_t"),
        ("uintptr_t", "int"),
        ("uintptr_t", "int64"),
        ("uintptr_t", "uint64"),
        ("uintptr_t", "size_t"),
        ("float", "double"),
        ("double", "float"),
        # Narrow unsigned words
        ("int", "uint8"),
        ("int", "uint16"),
        ("int", "uint32"),
        ("uint8", "int"),
        ("uint16", "int"),
        ("uint32", "int"),
        ("uint8", "uint16"),
        ("uint8", "uint32"),
        ("uint16", "uint32"),
        ("uint32", "uint16"),
        ("uint8", "int64"),
        ("uint16", "int64"),
        ("uint32", "int64"),
        ("uint8", "uint64"),
        ("uint16", "uint64"),
        ("uint32", "uint64"),
        ("uint8", "uint8"),
        ("uint16", "uint16"),
        ("uint32", "uint32"),
        ("uint8", "size_t"),
        ("uint16", "size_t"),
        ("uint32", "size_t"),
        ("int64", "uint8"),
        ("int64", "uint16"),
        ("int64", "uint32"),
        ("uint64", "uint8"),
        ("uint64", "uint16"),
        ("uint64", "uint32"),
        ("size_t", "uint8"),
        ("size_t", "uint16"),
        ("size_t", "uint32"),
        # char is a byte-sized integer (C semantics)
        ("char", "int"),
        ("char", "int64"),
        ("char", "uint64"),
        ("char", "size_t"),
        ("char", "uint8"),
        ("char", "float"),
        ("char", "double"),
        ("int", "char"),
        ("int64", "char"),
        ("uint64", "char"),
        ("size_t", "char"),
        ("uint8", "char"),
        ("float", "char"),
        ("double", "char"),
    )


def _is_heap_alloc_expr(v):
    """True for `new` allocations and raw C heap allocs (`malloc`, `calloc`,
    `realloc`), so `del` and the ownership checker agree about what is
    reclaimed with manual `free`."""
    if isinstance(v, NewExpr):
        return True
    if isinstance(v, CastExpr):
        return _is_heap_alloc_expr(v.expr)
    if (
        isinstance(v, Call)
        and isinstance(v.callee, Variable)
        and v.callee.name in _HEAP_ALLOC_FNS
        and len(v.args) >= 1
    ):
        return True
    return False


def _is_gc_managed_expr(v):
    """True when `v` allocates through the GC (`new` under a GC-enabled build).

    Under GC, `new T` lowers to `gc_malloc`, whose returned pointer is interior
    to a collector header block and is reclaimed by the collector, so a manual
    `free()` of it is an invalid free (runtime abort). Raw `malloc`/`calloc`/
    `realloc` calls are NOT GC-managed — they lower to plain libc alloc even
    with the GC on — so they are still freed with `del`."""
    if isinstance(v, NewExpr):
        return True
    if isinstance(v, CastExpr):
        return _is_gc_managed_expr(v.expr)
    return False


def _is_compile_time_false(node) -> bool:
    if isinstance(node, Number):
        try:
            v = int(node.value, 0)
            return v == 0
        except (ValueError, TypeError):
            try:
                return float(node.value) == 0.0
            except (ValueError, TypeError):
                return False
    return False


def _is_compile_time_true(node) -> bool:
    return isinstance(node, Number) and not _is_compile_time_false(node)


# When expression inference recurses deeper than this, the analyzer switches
# to an iterative post-order replay so that arbitrarily deep expressions can
# never blow the Python recursion limit. Each nesting level costs a small
# constant number of interpreter frames, so this stays far below the default
# recursion limit (1000) even combined with statement/visit frames.
_ANALYZE_DEPTH_LIMIT = 120


def module_tag(path: str | None) -> str:
    """Stable, collision-resistant namespace tag for a source module.

    cpyte has a single flat namespace for type names, so two modules may each
    define a different ``SparseMatrix``. Codegen needs to tell those apart, so
    every StructDef/ClassDef/FuncDef carries the tag of the module that defined
    it. The tag is derived from the defining file's path (not its basename) so
    two ``main.cpy`` files in different packages still get distinct tags, and it
    is restricted to identifier-safe characters so it can appear in LLVM type
    names verbatim.
    """
    if not path:
        return "main"
    stem = os.path.splitext(os.path.basename(path))[0]
    safe = re.sub(r"[^0-9A-Za-z_]", "_", stem) or "mod"
    digest = hashlib.sha1(path.encode("utf-8", "replace")).hexdigest()[:6]
    return f"{safe}_{digest}"


def stamp_module(nodes, tag: str) -> None:
    """Tag every top-level type/function definition with its module's tag."""
    for n in nodes:
        if isinstance(n, (StructDef, ClassDef, FuncDef)):
            n.module = tag


class SemanticAnalyzer:
    """Analyze one program using nested scopes, imported symbols, and diagnostics."""

    def __init__(
        self,
        source: str,
        filepath: str | None = None,
        workspace_root: str | None = None,
        strict: bool = True,
        enable_extensions: bool = True,
        no_gc: bool = False,
        scorpion: bool = False,
        uefi: bool = False,
    ):
        self.reporter = Reporter(source)
        self.globals = Scope()
        self.current_func: FuncDef | None = None
        self.current_class: ClassDef | None = None
        self._generic_instantiations: dict[
            str, list[tuple]
        ] = {}  # name -> [(type_args, ...)]
        self.locals: Scope | None = None
        self.filepath = filepath
        self._filedir = os.path.dirname(filepath) if filepath else None
        self._workspace_root = workspace_root
        self._loop_depth = 0
        self._enum_context_name: str | None = None
        self.strict = strict
        self.enable_extensions = enable_extensions
        self.no_gc = no_gc
        self.scorpion = scorpion
        self.uefi = uefi
        self._abi_node = None
        self.globals.define(
            "free", Symbol("builtin_func", "void", None, initialized=True)
        )
        self._loaded_packages: set[str] = set()
        self._manifest_registry = get_global_registry()
        self._hook_registry = get_global_hook_registry()
        self._hook_ctx: CompilerContext | None = None
        self._analyze_depth = 0
        self._infer_memo: dict[int, str] = {}
        self._in_iterative = False
        self._in_decorator = False
        self._auto_ret_stack: list[list[str]] = []
        self._lazy_imports: list[dict] = []
        self._lazy_header_cache: dict[tuple, tuple] = {}
        self._lazy_load_error: str | None = None
        self._promoted_vars: set[str] = set()
        self._forward_names: set[str] = set()
        self._imported_clibs: set[str] = set()
        self._imported_cpy_files: set[str] = set()
        self._heap_names: set[str] = set()
        self._gc_new_names: set[str] = set()
        if scorpion:
            self._install_scorpion_abi()
        if uefi:
            self._install_uefi_abi()

    def _install_uefi_abi(self):
        """Publish the UEFI x86_64 ABI (`#uefi`) into the global scope.

        Mirrors `_install_scorpion_abi`: constants fold at use sites, wrappers
        are registered with a synthetic `Llvm` node so call arity/types are
        checked, and ABI structs are registered as normal structs.
        """
        from . import uefi_abi
        from .astparse import Llvm

        abi_node = Llvm("", unsafe=False)
        self._abi_node = abi_node
        self._register_import_symbols(uefi_abi.SYMBOLS, abi_node)
        self._register_import_constants(uefi_abi.CONSTANTS, abi_node)
        for struct_node in uefi_abi.struct_nodes():
            if self.globals.lookup_local(struct_node.name) is None:
                self._visit_struct(struct_node)

    def _install_scorpion_abi(self):
        """Publish the Scorpion ABI (`#scorpion`) into the global scope.

        The wrappers, the syscall numbers and the `SCORPION_*` codes/flags are
        registered exactly like an `import` of the C runtime: functions carry a
        synthetic `Llvm` node whose `.symbols` feed `_check_call_args` (so
        arity and `Call.param_types` are checked), and constants carry a
        `const_value` that folds at use sites. `ScorpionLibInfo` is registered
        as a struct so `info.base` style field reads resolve.
        """
        from . import scorpion_abi
        from .astparse import Llvm

        abi_node = Llvm("", unsafe=False)
        self._abi_node = abi_node
        self._register_import_symbols(scorpion_abi.SYMBOLS, abi_node)
        self._register_import_constants(scorpion_abi.CONSTANTS, abi_node)
        # Registered through the normal struct path so field lookups work, but
        # skipped for a user struct of the same name (theirs wins).
        struct_node = scorpion_abi.lib_info_struct()
        if self.globals.lookup_local(struct_node.name) is None:
            self._visit_struct(struct_node)

    def _hook_context(self) -> CompilerContext:
        """Build a cached CompilerContext exposing this analyzer to hooks."""
        if self._hook_ctx is None:
            self._hook_ctx = CompilerContext(
                source_file=self.filepath,
                semantic_model=self,
                data={
                    "analyzer": self,
                    "workspace_root": self._workspace_root,
                },
            )
        return self._hook_ctx

    def _load_package_manifest(self, package_dir: str, package_name: str) -> bool:
        """
        Load and register a package manifest.

        Args:
            package_dir: Directory containing the package
            package_name: Name of the package

        Returns:
            True if manifest was loaded successfully, False otherwise
        """
        if not self.enable_extensions:
            return False

        if package_name in self._loaded_packages:
            return True  # Already loaded

        # In a long-lived process (the LSP server re-analyses the same file many
        # times) the global manifest/hook registries persist across analyses.
        # If this package's manifest is already registered globally, its hooks
        # were already registered by an earlier analysis — re-loading them here
        # would raise "Hook ... is already registered" and make the LSP emit
        # spurious "not installed" diagnostics on correct installed libraries.
        if self._manifest_registry.is_loaded(package_name):
            self._loaded_packages.add(package_name)
            # The CLI preloader (_load_package_manifests_from_source) registers
            # the manifest + lexer/parser hooks eagerly, but deliberately defers
            # semantic/codegen/runtime hooks to import time. Since that deferral
            # never happened (this branch short-circuits), install the
            # deferred hooks here; re-installation is idempotent. Global CPM
            # packages work without a workspace, so this is not gated on one.
            manifest_path = os.path.join(package_dir, "package.json")
            if os.path.exists(manifest_path):
                manifest = ManifestParser.validate_and_parse(manifest_path)
                self._load_nonparser_hooks(manifest, package_dir, package_name)
            return True

        manifest_path = os.path.join(package_dir, "package.json")
        if not os.path.exists(manifest_path):
            return False  # No manifest file

        try:
            manifest = ManifestParser.validate_and_parse(manifest_path)

            # Register keywords with lexer
            if manifest.capabilities.keywords:
                register_keywords(manifest.capabilities.keywords)

            # Register manifest in global registry
            self._manifest_registry.register(manifest)

            # Load hooks if present (global packages have no workspace either).
            self._load_nonparser_hooks(manifest, package_dir, package_name)

            self._loaded_packages.add(package_name)

            # Register empty symbols for extension-only packages
            # This allows the import to succeed even if there's no .cpy file
            self.globals.define(package_name, Symbol("package"))

            return True

        except HookLoadError:
            # A broken hook file is always a hard error, regardless of
            # --strict. Only manifest/import problems become diagnostics.
            raise
        except Exception as e:
            self.error(f"Failed to load package manifest for '{package_name}': {e}")
            return False

    def _load_nonparser_hooks(
        self, manifest, package_dir: str, package_name: str
    ) -> None:
        """Install semantic/codegen/runtime hooks for an imported package.

        Parser hooks are installed eagerly by the CLI preloader
        (``_load_package_manifests_from_source``) so ``async``-style keywords
        lex and parse before the source is analyzed. The remaining hook stages
        are deferred to import time — but when the manifest was already
        registered by the preloader, ``_load_package_manifest`` short-circuits,
        so this helper is what actually installs the deferred hooks. It is
        idempotent: a hook whose name is already in the registry is skipped
        (LSP re-analyses must not raise "already registered").
        """
        all_hook_files = manifest.extensions.deferred_hooks()
        if not all_hook_files:
            return

        context = self._hook_context()
        context.data["package_dir"] = package_dir
        context.data["package_name"] = package_name

        # Use the same loader as the CLI preload so hook discovery, naming and
        # initialization all follow one path. A missing file is still a hard
        # HookLoadError from the loader; only already-loaded files are skipped
        # (LSP re-analyses must not raise "already registered").
        loaded_paths = {
            h.hook_path
            for h in self._hook_registry.all()
            if h.package_name == package_name and h.hook_path
        }
        filtered = [
            path
            for path in all_hook_files
            if os.path.abspath(os.path.join(package_dir, path)) not in loaded_paths
        ]
        if not filtered:
            return
        HookLoader.load_hooks_from_package(
            package_name,
            package_dir,
            filtered,
            self._hook_registry,
            context,
        )

    def _load_cpm_package_manifests(
        self, imported_packages: set[str] | None = None
    ) -> None:
        """Load manifests for packages the source actually imports.

        Direct ``cpm install <pkg>`` puts packages in ``~/.cpm/modules``;
        manifest-driven installs stay project-local. Both roots are searched,
        but unrelated global packages must never contribute manifests or
        deferred hooks to a program that does not import them.
        """
        if not self.enable_extensions:
            return

        for cpm_root in cpm_module_roots(self._workspace_root, self._filedir):
            if not os.path.isdir(cpm_root):
                continue

            for package_name, version_dir in iter_cpm_version_dirs(
                cpm_root, imported_packages
            ):
                # Match on the base package name so import lookups (which use
                # the final path segment, e.g. "json" for "@std/json") find it.
                base_name = package_name.rsplit("/", 1)[-1]

                if base_name in self._loaded_packages:
                    continue

                self._load_package_manifest(version_dir, base_name)

    def _tok(self, node):
        if isinstance(node, dict):
            return node.get("_token")
        if node is None:
            return None
        tok = getattr(node, "_token", None)
        if tok is not None:
            return tok
        # Some diagnostics need to point at a more specific token inside a
        # node (e.g. a variable name instead of its type token). Accept a bare
        # Token there as well as an AST node.
        if hasattr(node, "line") and hasattr(node, "column"):
            return node
        return None

    @staticmethod
    def _levenshtein(a: str, b: str) -> int:
        """Edit distance between two strings (Levenshtein)."""
        if a == b:
            return 0
        if not a:
            return len(b)
        if not b:
            return len(a)
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            for j, cb in enumerate(b, 1):
                cur.append(
                    min(
                        prev[j] + 1,
                        cur[j - 1] + 1,
                        prev[j - 1] + (ca != cb),
                    )
                )
            prev = cur
        return prev[-1]

    def _suggest(self, name: str, candidates: list[str]) -> str | None:
        """Return the best-matching candidate for `name`, or None if none is
        close enough. Used for 'did you mean ...?' hints."""
        best = None
        best_dist = None
        for cand in candidates:
            if cand == name:
                continue
            if cand.startswith("_") and not name.startswith("_"):
                continue
            d = self._levenshtein(name, cand)
            if d <= 1 or (len(name) >= 4 and d <= 2):
                if best_dist is None or d < best_dist:
                    best_dist = d
                    best = cand
        return best

    def _scope_names(self) -> list[str]:
        """All visible identifier names in the current scope chain + globals."""
        names: set[str] = set()
        for scope in self._scope_chain():
            names.update(scope.symbols.keys())
        return sorted(names)

    def _scope_chain(self):
        chain = []
        s = getattr(self, "current_scope", None) or getattr(self, "globals", None)
        while s is not None:
            chain.append(s)
            s = getattr(s, "parent", None)
        if not chain and getattr(self, "globals", None) is not None:
            chain.append(self.globals)
        return chain

    def error(
        self,
        message: str,
        node=None,
        note: str | None = None,
        span: int = 0,
        code: str | None = None,
    ):
        self.reporter.error(message, self._tok(node), note, span=span, code=code)

    def warning(
        self,
        message: str,
        node=None,
        note: str | None = None,
        span: int = 0,
        code: str | None = None,
    ):
        self.reporter.warning(message, self._tok(node), note, span=span, code=code)

    def _strict_error(self, message: str, node=None, note: str | None = None):
        if self.strict:
            self.reporter.strict_error(message, self._tok(node), note)
        else:
            self.reporter.error(message, self._tok(node), note)

    def _strict_warning(self, message: str, node=None, note: str | None = None):
        if self.strict:
            self.reporter.strict_warning(message, self._tok(node), note)
        else:
            self.reporter.warning(message, self._tok(node), note)

    _NUMERIC_TYPES = INT_TYPES + ("float", "double", "big", "ubig")
    _INT_TYPES = INT_TYPES
    _FLOAT_TYPES = ("float", "double")
    _WIDE_INT_TYPES = WIDE_INT_TYPES
    # Pointer-sized integers (i64 on every cpyte target). `size_t` is handled
    # separately in _numeric_promote because it dominates int64; the signed
    # members just widen like int64 does.
    _PTR_WIDTH_TYPES = PTR_WIDTH_TYPES
    _CONV_BUILTINS = {"str": "str", "int": "int", "float": "float", "double": "float"}

    # Binary operator -> overridable method (Python-style dunders). `this` is
    # the receiver; the right operand is the single non-`this` parameter.
    _DUNDER_BINOPS = {
        "PLUS": "__add__",
        "MINUS": "__sub__",
        "STAR": "__mul__",
        "SLASH": "__truediv__",
        "SLASH_SLASH": "__floordiv__",
        "PERCENT": "__mod__",
        "POW": "__pow__",
        "LESS": "__lt__",
        "LESS_EQ": "__le__",
        "GREATER": "__gt__",
        "GREATER_EQ": "__ge__",
        "EQ_EQ": "__eq__",
        "NOT_EQ": "__ne__",
    }

    def _numeric_promote(self, t1: str | None, t2: str | None) -> str | None:
        """C-like usual arithmetic conversions for numeric types.

        Returns the type an arithmetic operation on ``t1`` and ``t2`` produces,
        or ``None`` if the operands are not mutually promotable.
        """
        if t1 is None or t2 is None:
            return None
        if t1 == t2:
            return t1 if t1 in self._NUMERIC_TYPES else None

        if t1 in self._FLOAT_TYPES or t2 in self._FLOAT_TYPES:
            if (t1 in self._FLOAT_TYPES or t1 in self._INT_TYPES) and (
                t2 in self._FLOAT_TYPES or t2 in self._INT_TYPES
            ):
                return "double" if "double" in (t1, t2) else "float"
            return None
        big_ok = self._INT_TYPES + ("big", "ubig")
        if "ubig" in (t1, t2):
            # ubig is unsigned big: it dominates all other integer/big types.
            if t1 in big_ok and t2 in big_ok:
                return "ubig"
            return None
        if "big" in (t1, t2):
            signed_ok = tuple(t for t in self._INT_TYPES if t != "ubig") + ("big",)
            if t1 in signed_ok and t2 in signed_ok:
                return "big"
            return None
        if t1 in self._INT_TYPES and t2 in self._INT_TYPES:
            if t1 in self._WIDE_INT_TYPES or t2 in self._WIDE_INT_TYPES:
                return "int64"
            if t1 == "size_t" or t2 == "size_t":
                return "size_t"
            # Every pointer-sized type is 64-bit, so mixing one with a narrow
            # int widens the same way int64 does.
            if (t1 in self._PTR_WIDTH_TYPES) or (t2 in self._PTR_WIDTH_TYPES):
                return "int64"
            return "int"
        return None

    def analyze(self, nodes: list) -> bool:
        # Tag definitions with the defining module so codegen can namespace
        # same-named structs/classes across modules instead of silently letting
        # the last-emitted definition win.
        stamp_module(nodes, module_tag(self.filepath))
        self._predeclare(nodes)
        for node in nodes:
            self._visit(node)
        if self._promoted_vars:
            self._stamp_dynamic(nodes)
        if self.reporter.has_errors():
            return False
        return True

    def _predeclare(self, nodes: list) -> None:
        """Pre-register top-level declarations before the main single-pass
        analysis so functions/structs/classes/enums/type-aliases may be
        referenced before their textual definition (forward references).

        Placeholder symbols carry enough metadata (return type / kind) for
        callers and type resolution; the real ``_visit_*`` handlers overwrite
        them in place, so ``_forward_names`` is used to suppress the normal
        redefinition error exactly once per forward-declared name.
        """
        stack = list(reversed(nodes))
        while stack:
            node = stack.pop()
            if isinstance(node, FuncDef):
                if node.name and node.name not in self._forward_names:
                    if self.globals.lookup_local(node.name) is None:
                        self.globals.define(
                            node.name, Symbol("function", node.rettype or "void", node)
                        )
                        self._forward_names.add(node.name)
            elif isinstance(node, StructDef):
                if node.name and node.name not in self._forward_names:
                    if self.globals.lookup_local(node.name) is None:
                        self.globals.define(node.name, Symbol("struct", None, node))
                        self._forward_names.add(node.name)
            elif isinstance(node, ClassDef):
                if node.name and node.name not in self._forward_names:
                    if self.globals.lookup_local(node.name) is None:
                        is_proto = getattr(node, "is_protocol", False) or type(
                            node
                        ).__name__ in ("ProtocolDef", "InterfaceDef")
                        self.globals.define(
                            node.name,
                            Symbol(
                                "protocol" if is_proto else "class", node.name, node
                            ),
                        )
                        self._forward_names.add(node.name)
            elif isinstance(node, EnumDef):
                if node.name and node.name not in self._forward_names:
                    if self.globals.lookup_local(node.name) is None:
                        self.globals.define(node.name, Symbol("enum", None, node))
                        self._forward_names.add(node.name)
            elif isinstance(node, TypeAlias):
                if node.name and node.name not in self._forward_names:
                    if self.globals.lookup_local(node.name) is None:
                        self.globals.define(
                            node.name, Symbol("type_alias", node.target_type, node)
                        )
                        self._forward_names.add(node.name)
            elif isinstance(node, VarDecl):
                if node.name and node.name not in self._forward_names:
                    if self.globals.lookup_local(node.name) is None:
                        sym = Symbol(
                            "const" if node.is_const else "variable",
                            node.var_type,
                            node,
                        )
                        if node.var_type == "dynamic" or getattr(
                            node, "dynamic", False
                        ):
                            sym.dynamic = True
                        self.globals.define(node.name, sym)
                        self._forward_names.add(node.name)
            elif isinstance(node, VarDecl):
                if node.name and node.name not in self._forward_names:
                    if self.globals.lookup_local(node.name) is None:
                        sym = Symbol(
                            "const" if node.is_const else "variable",
                            node.var_type,
                            node,
                        )
                        if node.var_type == "dynamic" or getattr(
                            node, "dynamic", False
                        ):
                            sym.dynamic = True
                        self.globals.define(node.name, sym)
                        self._forward_names.add(node.name)

    def _promoted_key(self, name: str) -> tuple:
        """Promotion identity is scoped to the enclosing function so that a
        variable promoted to ``dynamic`` in one function never contaminates an
        unrelated same-named variable in another function."""
        fn = self.current_func.name if self.current_func else ""
        return (fn, name)

    def _stamp_dynamic(self, nodes: list) -> None:
        """Mark every AST node referencing a promoted variable as dynamic.

        A variable may be promoted to ``dynamic`` (its type changes across
        assignments) after some read/write sites have already been analyzed.
        Code generation needs the *final* dynamic status at every site, so we
        walk the whole AST once analysis is complete and stamp the nodes.

        Promotions are scoped to their enclosing function, so a promotion of
        ``cb`` inside ``main`` never stamps an unrelated ``CountingBloom cb``
        declared in ``create_counting_bloom``.
        """
        visited: set[int] = set()
        stack: list = [(n, "") for n in nodes]
        while stack:
            item, fn = stack.pop()
            if id(item) in visited:
                continue
            visited.add(id(item))
            if isinstance(item, FuncDef):
                sub = (item.name, "")
                for child in item.body:
                    stack.append((child, item.name))
                continue
            if isinstance(item, Variable):
                if (fn, item.name) in self._promoted_vars:
                    item.dynamic = True
                continue
            if isinstance(item, VarDecl):
                if (fn, item.name) in self._promoted_vars:
                    item.dynamic = True
                if item.init is not None:
                    stack.append((item.init, fn))
                continue
            if isinstance(item, Assign):
                target = item.target
                if isinstance(target, Variable):
                    if (fn, target.name) in self._promoted_vars:
                        item.dynamic = True
                        target.dynamic = True
                    stack.append((target, fn))
                elif isinstance(target, str) and (fn, target) in self._promoted_vars:
                    item.dynamic = True
                else:
                    stack.append((target, fn))
                stack.append((item.value, fn))
                continue
            if isinstance(item, (list, tuple)):
                for child in item:
                    stack.append((child, fn))
                continue
            if isinstance(item, dict):
                for child in item.values():
                    stack.append((child, fn))
                continue
            slots = getattr(type(item), "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot.startswith("_"):
                    continue
                try:
                    child = getattr(item, slot)
                except AttributeError:
                    continue
                if child is None:
                    continue
                if isinstance(child, (list, tuple)):
                    for c in child:
                        stack.append((c, fn))
                elif isinstance(child, dict):
                    for c in child.values():
                        stack.append((c, fn))
                else:
                    stack.append((child, fn))

    def _infer_type(self, node):
        key = id(node)
        if key in self._infer_memo:
            return self._infer_memo[key]
        if not self._in_iterative:
            self._analyze_depth += 1
            try:
                if self._analyze_depth > _ANALYZE_DEPTH_LIMIT:
                    return self._infer_type_iterative(node)
                return self._infer_type_recursive(node)
            finally:
                self._analyze_depth -= 1
        return self._infer_type_recursive(node)

    def _infer_type_recursive(self, node):
        if isinstance(node, FuncPtrRef):
            return self._infer_fnptr_ref(node)
        if isinstance(node, Number):
            if getattr(node, "is_bool", False):
                node.inferred_type = "bool"
                return "bool"
            if getattr(node, "is_char", False):
                node.inferred_type = "char"
                return "char"
            # Check for hexadecimal literals (0x prefix) BEFORE float 'e' check,
            # since hex values legitimately contain the letter 'e' as a digit (0-9a-f)
            if node.value.startswith("0x") or node.value.startswith("0X"):
                try:
                    val = int(node.value, 16)
                    if val > 2**31 - 1 or val < -(2**31):
                        if val <= 2**63 - 1:
                            node.inferred_type = "int64"
                            return "int64"
                        if val <= 2**64 - 1:
                            node.inferred_type = "uint64"
                            return "uint64"
                        node.inferred_type = "big"
                        return "big"
                    node.inferred_type = "int"
                    return "int"
                except ValueError:
                    pass
                node.inferred_type = "int64"
                return "int64"
            if "." in node.value or "e" in node.value or "E" in node.value:
                node.inferred_type = "float"
                return "float"
            # Check for large decimal values that might need 64-bit
            try:
                val = int(node.value)
                if val > 2**31 - 1 or val < -(2**31):
                    if val <= 2**63 - 1 and val >= -(2**63):
                        node.inferred_type = "int64"
                        return "int64"
                    if val <= 2**64 - 1:
                        node.inferred_type = "uint64"
                        return "uint64"
                    node.inferred_type = "big"
                    return "big"
            except ValueError:
                pass
            # For small integers, return 'int' but allow implicit conversion to int64
            node.inferred_type = "int"
            return "int"

        if isinstance(node, String):
            node.inferred_type = "str"
            return "str"

        if isinstance(node, FString):
            for kind, payload in node.parts:
                if kind == "expr":
                    self._infer_type(payload)
            node.inferred_type = "str"
            return "str"

        if isinstance(node, Variable):
            if self._in_decorator and node.name == "result":
                node.inferred_type = "dynamic"
                node.dynamic = True
                return "dynamic"
            if self._in_decorator and node.name == "args":
                node.inferred_type = "dynamic[]"
                return "dynamic[]"
            if self._in_decorator and node.name == "func_name":
                node.inferred_type = "str"
                return "str"
            sym = self.current_scope.lookup(node.name)
            if sym is None and self._enum_context_name:
                sym = self.current_scope.lookup(
                    f"{self._enum_context_name}.{node.name}"
                )
            if sym is None:
                sym = self._lazy_resolve(node.name)
            if sym is None:
                if self._report_lazy_load_error(node):
                    return None
                note = "no definition found in this scope"
                suggestion = self._suggest(node.name, self._scope_names())
                if suggestion:
                    note = f"did you mean `{suggestion}`?"
                self.error(
                    f"use of undeclared identifier `{node.name}`",
                    node,
                    span=len(node.name),
                    code="E1001",
                    note=note,
                )
                return None
            if sym.const_value is not None:
                node.const_value = sym.const_value
            if sym.kind == "enum_member":
                node.inferred_type = "int"
                node.const_value = sym.const_value
                return "int"
            if sym.kind in ("enum", "struct"):
                node.inferred_type = node.name
                return node.name
            if sym.kind == "type_alias":
                node.inferred_type = sym.type
                return sym.type
            if sym.kind == "variable" and not sym.initialized:
                self.error(
                    f"use of uninitialized variable `{node.name}`",
                    node,
                    note="a variable declared without an initializer holds an "
                    "unspecified value; assign one before reading it",
                )
                return None
            node.dynamic = sym.dynamic
            node.inferred_type = sym.type
            return sym.type

        if isinstance(node, IfExp):
            # `body if cond else orelse`. The condition must be boolean-ish
            # (cpyte has no truthiness for non-numeric types), and the two
            # branches must be mutually promotable -- the result type follows
            # the same usual-arithmetic-conversion rule as a BinOp.
            cond_t = self._infer_type(node.cond)
            body_t = self._infer_type(node.body)
            else_t = self._infer_type(node.orelse)
            if cond_t not in ("bool", "int", None):
                self.error(
                    "the condition of a conditional expression must be a "
                    f"boolean, got `{cond_t}`",
                    node.cond,
                )
            if body_t is None or else_t is None:
                node.inferred_type = body_t or else_t
                return node.inferred_type
            if body_t != else_t:
                promoted = self._numeric_promote(body_t, else_t)
                if promoted is None:
                    self.error(
                        "the branches of a conditional expression have "
                        f"incompatible types: `{body_t}` and `{else_t}`",
                        node,
                        note="both branches must have the same type, or types "
                        "that promote to a common one (e.g. int and double)",
                    )
                    node.inferred_type = body_t
                    return node.inferred_type
                node.inferred_type = promoted
                return promoted
            node.inferred_type = body_t
            return body_t

        if isinstance(node, BinOp):
            left_t = self._infer_type(node.left)

            if node.op.name in ("AND", "OR"):
                if node.op.name == "AND" and _is_compile_time_false(node.left):
                    self._infer_type(node.right)
                    node.inferred_type = "bool"
                    return "bool"
                if node.op.name == "OR" and _is_compile_time_true(node.left):
                    self._infer_type(node.right)
                    node.inferred_type = "bool"
                    return "bool"
                right_t = self._infer_type(node.right)
                node.inferred_type = "bool"
                return "bool"

            right_t = self._infer_type(node.right)

            if node.op == TokenType.KEYWORD:
                # `in` — dynamic-list membership. `node.op` is TokenType.KEYWORD
                # only for the `in` infix operator (all other binops use a
                # dedicated TokenType). Right side must be a list/iterable.
                if right_t == "dynamic[]":
                    node.inferred_type = "bool"
                    return "bool"
                self.error(
                    "operator `in` requires a list on the right-hand side",
                    node,
                    note=f"got `{right_t}`; the right operand of `in` must be a list",
                )
                node.inferred_type = "bool"
                return "bool"

            if left_t == "dynamic" or right_t == "dynamic":
                # One side is runtime-typed: defer the whole operation to the
                # runtime dispatcher (`dyn_op`), which inspects kinds at run time.
                node.inferred_type = "dynamic"
                return "dynamic"

            # Dunder operator overloading: `a <op> b` -> `a.__op__(b)` when the
            # left operand's class defines the operator method.
            if left_t != "dynamic" and right_t != "dynamic":
                dunder = self._DUNDER_BINOPS.get(node.op.name)
                if dunder:
                    m = self._find_class_dunder(left_t, dunder)
                    if m is not None:
                        if self._dunder_arity_ok(m, 1):
                            node.inferred_type = m.rettype or "int"
                            return node.inferred_type

            if node.op.name in (
                "EQ_EQ",
                "NOT_EQ",
                "LESS",
                "GREATER",
                "LESS_EQ",
                "GREATER_EQ",
            ):
                if left_t is not None and right_t is not None and left_t != right_t:
                    ok = self._numeric_promote(left_t, right_t) is not None
                    ok = ok or (left_t == "int" and right_t.endswith("*"))
                    ok = ok or (left_t.endswith("*") and right_t == "int")
                    ok = ok or (
                        left_t == "str" and (right_t.endswith("*") or right_t == "char")
                    )
                    ok = ok or (
                        right_t == "str" and (left_t.endswith("*") or left_t == "char")
                    )
                    ok = ok or (left_t, right_t) in (
                        ("float", "double"),
                        ("double", "float"),
                        ("int", "int64"),
                        ("int64", "int"),
                        ("int", "uint64"),
                        ("uint64", "int"),
                        ("int64", "uint64"),
                        ("uint64", "int64"),
                        ("str", "char"),
                        ("char", "str"),
                        ("char", "int"),
                        ("int", "char"),
                        ("char", "int64"),
                        ("int64", "char"),
                    )
                    ok = (
                        ok
                        or left_t == "big"
                        and right_t in ("int", "int64", "uint64", "ubig", "big")
                    )
                    ok = (
                        ok
                        or right_t == "big"
                        and left_t in ("int", "int64", "uint64", "ubig", "big")
                    )
                    ok = (
                        ok
                        or left_t == "ubig"
                        and right_t in ("int", "int64", "uint64", "ubig", "big")
                    )
                    ok = (
                        ok
                        or right_t == "ubig"
                        and left_t in ("int", "int64", "uint64", "ubig", "big")
                    )
                    if not ok:
                        self.error(
                            f"incompatible types in comparison: `{left_t}` vs `{right_t}`",
                            node,
                            note=f"both sides of `{node.op.name}` must be the same type",
                        )
                if left_t in ("big", "ubig") or right_t in ("big", "ubig"):
                    node.inferred_type = "bool"
                    return "bool"
                node.inferred_type = "bool"
                return "bool"

            if node.op.name in (
                "SHL",
                "SHR",
                "AMPERSAND",
                "PIPE",
                "CARET",
                "PERCENT",
            ):
                if node.op.name in ("SHL", "SHR", "AMPERSAND", "PIPE", "CARET"):
                    # Bitwise operations are unsupported for signed `big` but are
                    # provided for unsigned `ubig` (which has no sign bit), so
                    # AND/OR/XOR/shift operate over the full magnitude.
                    # Narrow unsigned words (uint8/16/32) lower to i8/i16/i32
                    # and are every bit as valid for bitwise ops as `int`;
                    # excluding them made `uint32 a = x ^ y` a false E0001.
                    valid_int_types = self._INT_TYPES + ("ubig",)
                    if left_t == "big" or right_t == "big":
                        self.error(
                            f"bitwise operator `{node.op.name}` not supported for `big` operands",
                            node,
                            note=f"got `{left_t}` and `{right_t}`",
                        )
                    elif (left_t is not None and left_t not in valid_int_types) or (
                        right_t is not None and right_t not in valid_int_types
                    ):
                        self.error(
                            f"bitwise operator `{node.op.name}` requires integer operands",
                            node,
                            note=f"got `{left_t}` and `{right_t}`",
                        )
                    if left_t == "ubig" or right_t == "ubig":
                        node.inferred_type = "ubig"
                        return "ubig"
                    if left_t in ("int64", "uint64") or right_t in ("int64", "uint64"):
                        node.inferred_type = "int64"
                        return "int64"
                    if left_t == "size_t" or right_t == "size_t":
                        node.inferred_type = "size_t"
                        return "size_t"
                    node.inferred_type = "int"
                    return "int"
                # PERCENT
                valid_int_types = self._INT_TYPES + ("big", "ubig")
                if (left_t is not None and left_t not in valid_int_types) or (
                    right_t is not None and right_t not in valid_int_types
                ):
                    self.error(
                        f"operator `{node.op.name}` requires integer operands",
                        node,
                        note=f"got `{left_t}` and `{right_t}`",
                    )
                if _is_literal_zero(node.right):
                    self.error(
                        f"division by zero in `{node.op.name}`",
                        node,
                        note="cannot divide or mod by zero",
                    )
                # Type promotion for mixed integer types
                if left_t == "ubig" or right_t == "ubig":
                    node.inferred_type = "ubig"
                    return "ubig"
                if left_t == "big" or right_t == "big":
                    node.inferred_type = "big"
                    return "big"
                if left_t in ("int64", "uint64") or right_t in ("int64", "uint64"):
                    node.inferred_type = "int64"
                    return "int64"  # Simplified: promote to int64 for mixed operations
                if left_t == "size_t" or right_t == "size_t":
                    node.inferred_type = "size_t"
                    return "size_t"
                node.inferred_type = "int"
                return "int"

            if node.op.name in ("PLUS", "MINUS", "STAR", "SLASH", "SLASH_SLASH", "POW"):
                if left_t == "str" or right_t == "str":
                    other = right_t if left_t == "str" else left_t
                    if node.op.name == "PLUS" and (
                        other == "str" or other == "char" or other.endswith("*")
                    ):
                        node.inferred_type = "str"
                        return "str"
                if left_t == "str" or right_t == "str":
                    self.error(
                        f"operator `{node.op.name}` not supported for string operands",
                        node,
                        note="strings only support `+` (concatenation)",
                    )
                    result = left_t if left_t is not None else right_t
                    node.inferred_type = result
                    return result
                if node.op.name == "STAR" and left_t == "dynamic[]":
                    # List repetition: `list * int` -> a new list with the same
                    # elements repeated `right` times (e.g. `[false] * n`).
                    self._infer_type(node.right)
                    node.inferred_type = "dynamic[]"
                    return "dynamic[]"
                if node.op.name == "SLASH":
                    int_types = ("int", "int64", "uint64")
                    if (
                        left_t in int_types
                        and right_t in int_types
                        and _is_literal_zero(node.right)
                    ):
                        self.error(
                            "division by zero",
                            node,
                            note="cannot divide integer by zero",
                        )
                if left_t is not None and right_t is not None:
                    # Fixed-size/dynamic array values lower to pointers, so they
                    # support the same typed pointer arithmetic as T*. (str is
                    # handled above as concatenation, not as a byte buffer.)
                    left_ptr = left_t.endswith("*") or left_t.endswith("[]")
                    right_ptr = right_t.endswith("*") or right_t.endswith("[]")
                    if node.op.name == "MINUS" and left_ptr and right_ptr:
                        node.inferred_type = "int"
                        return "int"
                    left_integer = left_t in self._INT_TYPES
                    right_integer = right_t in self._INT_TYPES
                    if node.op.name == "PLUS" and (
                        (left_ptr and right_integer) or (left_integer and right_ptr)
                    ):
                        node.inferred_type = left_t if left_ptr else right_t
                        return node.inferred_type
                    if node.op.name == "MINUS" and left_ptr and right_integer:
                        node.inferred_type = left_t
                        return left_t
                if left_t is not None and right_t is not None and left_t != right_t:
                    # Usual arithmetic conversions: promote to the widest type
                    promoted = self._numeric_promote(left_t, right_t)
                    if promoted is not None:
                        node.inferred_type = promoted
                        return promoted

                    self.error(
                        f"mismatched types `{left_t}` and `{right_t}` in arithmetic expression",
                        node,
                        note=f"cannot apply `{node.op.name}` to different types",
                    )
                if left_t in ("float", "double") or right_t in ("float", "double"):
                    node.inferred_type = (
                        "double" if "double" in (left_t, right_t) else "float"
                    )
                    return node.inferred_type
                # Return the larger integer type
                if left_t == "ubig" or right_t == "ubig":
                    node.inferred_type = "ubig"
                    return "ubig"
                if left_t == "big" or right_t == "big":
                    node.inferred_type = "big"
                    return "big"
                if left_t in ("int64", "uint64") or right_t in ("int64", "uint64"):
                    node.inferred_type = "int64"
                    return "int64"
                if left_t == "size_t" or right_t == "size_t":
                    node.inferred_type = "size_t"
                    return "size_t"
                node.inferred_type = "int"
                return "int"

            node.inferred_type = left_t
            return left_t

        if isinstance(node, UnaryOp):
            operand_t = self._infer_type(node.operand)
            if operand_t == "dynamic":
                node.inferred_type = "dynamic"
                return "dynamic"
            if node.op.name == "NOT":
                node.inferred_type = "int"
                return "int"
            if node.op.name == "MINUS":
                if operand_t == "ubig":
                    self.error(
                        "cannot negate a `ubig` value",
                        node,
                        note="`ubig` is unsigned and can never be negative",
                    )
                    node.inferred_type = "ubig"
                    return "ubig"
                valid_types = (
                    "int",
                    "float",
                    "double",
                    "int64",
                    "uint64",
                    "big",
                    "size_t",
                )
                if operand_t is not None and operand_t not in valid_types:
                    self.error(
                        f"cannot apply unary minus to `{operand_t}`",
                        node,
                        note="unary minus expects numeric type",
                    )
            if node.op.name == "TILDE":
                valid_types = self._INT_TYPES
                if operand_t is not None and operand_t not in valid_types:
                    self.error(
                        f"bitwise NOT (`~`) not supported for `{operand_t}`",
                        node,
                        note="bitwise NOT expects int, int64, or uint64 operand",
                    )
            if node.op.name == "MINUS_MINUS":
                if operand_t == "big":
                    self.error(
                        "decrement (`--`) not supported for `big`",
                        node,
                        note="big integers do not support decrement",
                    )
                if operand_t == "ubig":
                    self.error(
                        "decrement (`--`) not supported for `ubig`",
                        node,
                        note="`ubig` is unsigned and cannot be decremented below zero",
                    )
            node.inferred_type = operand_t
            return operand_t

        if isinstance(node, Call):
            if isinstance(node.callee, Variable):
                if node.callee.name in self._CONV_BUILTINS:
                    for arg in node.args:
                        self._infer_type(arg)
                    if len(node.args) != 1:
                        self.error(
                            f"{node.callee.name}() expects exactly 1 argument",
                            node,
                            note=f"got {len(node.args)}",
                        )
                        return None
                    target = self._CONV_BUILTINS[node.callee.name]
                    node.inferred_type = target
                    return target
                if node.callee.name == "range":
                    # Python-style builtin: range(stop) / range(start, stop) /
                    # range(start, stop, step) producing an int64 array.
                    # A user-defined `def range(...)` shadows the builtin.
                    user_sym = self.current_scope.lookup("range")
                    if user_sym is None or user_sym.kind != "function":
                        for arg in node.args:
                            self._infer_type(arg)
                        if not 1 <= len(node.args) <= 3:
                            self.error(
                                "range() expects 1 to 3 arguments",
                                node,
                                note=f"got {len(node.args)}",
                            )
                            return None
                        node.inferred_type = "int64[]"
                        return "int64[]"
                if node.callee.name == "str_split":
                    user_sym = self.current_scope.lookup("str_split")
                    if user_sym is None or user_sym.kind != "function":
                        for arg in node.args:
                            self._infer_type(arg)
                        if not 1 <= len(node.args) <= 2:
                            self.error(
                                "str_split() expects 1 or 2 arguments (string, separator)",
                                node,
                                note=f"got {len(node.args)}",
                            )
                            return None
                        node.inferred_type = "dynamic[]"
                        return "dynamic[]"
                if node.callee.name in ("has", "get_attr"):
                    user_sym = self.current_scope.lookup(node.callee.name)
                    if user_sym is None or user_sym.kind != "function":
                        return self._infer_has_get_attr(node, node.callee.name)
                if node.callee.name == "isinstance":
                    user_sym = self.current_scope.lookup("isinstance")
                    if user_sym is None or user_sym.kind != "function":
                        return self._infer_isinstance(node)
                if node.callee.name in ("append", "len"):
                    user_sym = self.current_scope.lookup(node.callee.name)
                    if user_sym is None or user_sym.kind != "function":
                        if node.callee.name == "append":
                            return self._infer_append(node)
                        return self._infer_len(node)
                if self._in_decorator and node.callee.name == "code":
                    for arg in node.args:
                        self._infer_type(arg)
                    if len(node.args) != 0:
                        self.error(
                            "code() expects no arguments",
                            node,
                            note=f"got {len(node.args)}",
                        )
                        return None
                    node.inferred_type = "dynamic"
                    return "dynamic"
            if (
                isinstance(node.callee, Attr)
                and isinstance(node.callee.obj, Variable)
                and node.callee.obj.name == "super"
            ):
                return self._infer_super_call(node)
            if isinstance(node.callee, Attr):
                obj_t = self._infer_type(node.callee.obj)
                if obj_t:
                    lookup_t = obj_t.removesuffix("*")
                    struct_sym = self.current_scope.lookup(lookup_t)
                    if (
                        struct_sym
                        and struct_sym.kind in ("struct", "class")
                        and struct_sym.node
                    ):
                        fields = (
                            self._collect_class_fields(struct_sym.node)
                            if struct_sym.kind == "class"
                            else struct_sym.node.fields
                        )
                        field = next(
                            (
                                field
                                for field in fields
                                if field.name == node.callee.name
                            ),
                            None,
                        )
                        if field is not None and is_fn_type(field.type_expr):
                            node.callee.inferred_type = field.type_expr
                            return self._infer_indirect_call(node, field.type_expr)
            # Indirect call through a function pointer: `c(args)` or `(*c)(args)`.
            fp_node = node.callee
            if isinstance(fp_node, Deref):
                fp_node = fp_node.operand
            if isinstance(fp_node, Variable):
                fp_sym = self.current_scope.lookup(fp_node.name)
                if fp_sym is not None and is_fn_type(fp_sym.type):
                    fp_node.inferred_type = fp_sym.type
                    if isinstance(node.callee, Deref):
                        node.callee.inferred_type = fp_sym.type
                    return self._infer_indirect_call(node, fp_sym.type)
            if isinstance(node.callee, Attr):
                # Stamp the receiver subtree (CastExpr/Deref/Index/… chained
                # before `.method`) so codegen can resolve the virtual/static
                # method against its class type.
                self._infer_type(node.callee.obj)
            sym = self._resolve_callee(node.callee)
            if sym is not None:
                for arg in node.args:
                    self._infer_type(arg)
                self._check_call_args(node, sym)
                node.inferred_type = sym.type
                return sym.type
            return None

        if isinstance(node, KeywordArg):
            # `f(name=value)` -- the argument node is a KeywordArg; the call
            # itself is rewritten to positional form by _bind_call_args.
            return self._infer_type(node.value)

        if isinstance(node, Input):
            return "int"

        if isinstance(node, InputStr):
            return "str"

        if isinstance(node, InputBig):
            return "big"

        if isinstance(node, Signed67):
            return "str"

        if isinstance(node, ListLit):
            for item in node.items:
                self._infer_type(item)
            node.inferred_type = "dynamic[]"
            return "dynamic[]"

        if isinstance(node, Index):
            obj_t = self._infer_type(node.obj)
            self._infer_type(node.index)
            if obj_t == "dynamic":
                node.inferred_type = "dynamic"
                return "dynamic"
            if obj_t and obj_t != "str" and not obj_t.endswith("[]"):
                m = self._find_class_dunder(obj_t, "__getitem__")
                if m is not None:
                    if self._dunder_arity_ok(m, 1):
                        node.inferred_type = m.rettype or "dynamic"
                        return node.inferred_type
            if obj_t:
                elem_t = _array_back(obj_t)
                if elem_t is not None:
                    node.inferred_type = elem_t
                    return elem_t
            if obj_t == "str":
                node.inferred_type = "char"
                return "char"
            if obj_t and obj_t.endswith("*"):
                node.inferred_type = obj_t[:-1]
                return obj_t[:-1]
            if obj_t is not None:
                self.error(
                    f"cannot index value of type `{obj_t}`",
                    node,
                    note="indexing requires a string or array type",
                )
            return None

        if isinstance(node, Attr):
            if isinstance(node.obj, Variable) and node.obj.name == "super":
                self.error("`super` must be called as `super.method(...)`", node)
                return None
            obj_t = self._infer_type(node.obj)
            if obj_t:
                lookup_t = obj_t.removesuffix("*")
                sym = self.current_scope.lookup(lookup_t)
                if sym and sym.kind == "enum":
                    member_sym = self.current_scope.lookup(f"{lookup_t}.{node.name}")
                    if member_sym and member_sym.kind == "enum_member":
                        node._enum_member_value = member_sym.const_value
                        return "int"
                    self.error(f"enum `{lookup_t}` has no member `{node.name}`", node)
                    return None
                struct_sym = self.current_scope.lookup(lookup_t)
                if (
                    struct_sym
                    and struct_sym.kind in ("struct", "class")
                    and struct_sym.node
                ):
                    if struct_sym.kind == "class":
                        prop = self._find_class_property(obj_t, node.name)
                        if prop is not None:
                            node.meta = {
                                "kind": "prop_get",
                                "cls": prop[0],
                                "prop": node.name,
                            }
                            node.inferred_type = getattr(prop[1], "_ptype", "void")
                            return node.inferred_type
                    fields = (
                        self._collect_class_fields(struct_sym.node)
                        if struct_sym.kind == "class"
                        else struct_sym.node.fields
                    )
                    for field in fields:
                        if field.name == node.name:
                            # Fixed array fields (`T name[N]`) decay to `T*`
                            # on access, matching C semantics.
                            fty = field.type_expr
                            if getattr(field, "array_size", None):
                                fty = fty + "*"
                            node.inferred_type = fty
                            return fty
                    self.error(f"type `{obj_t}` has no field `{node.name}`", node)
                    return None
                self.error(
                    f"cannot access field `{node.name}` on non-struct type `{obj_t}`",
                    node,
                )
                return None
            return None

        if isinstance(node, Deref):
            operand_t = self._infer_type(node.operand)
            if is_fn_type(operand_t):
                node.inferred_type = operand_t
                return operand_t
            if operand_t is not None and operand_t.endswith("*"):
                node.inferred_type = operand_t[:-1]
                return operand_t[:-1]
            if operand_t is not None:
                self.error(f"cannot dereference non-pointer type `{operand_t}`", node)
            elif operand_t is None and hasattr(node.operand, "_token"):
                self.error("cannot dereference value of unknown type", node)
            return operand_t

        if isinstance(node, AddrOf):
            operand_t = self._infer_type(node.operand)
            if operand_t:
                return operand_t + "*"
            return None

        if isinstance(node, BorrowExpr):
            operand_t = self._infer_type(node.operand)
            resolved = self._resolve_type_alias(operand_t or "void")
            node.inferred_type = resolved + "*"
            return node.inferred_type

        if isinstance(node, MoveExpr):
            operand_t = self._infer_type(node.operand)
            node.inferred_type = operand_t
            return operand_t

        if isinstance(node, NewExpr):
            node.type_expr = self._resolve_type_alias(node.type_expr, None, node)
            if node.size is not None:
                self._infer_type(node.size)
                # A literal size makes a fixed-size array type `T[N]` (e.g.
                # `new dynamic[1]` -> `dynamic[1]`, NOT `dynamic[]`). A runtime
                # size stays a dynamic array `T[]`.
                if isinstance(node.size, Number):
                    node.inferred_type = f"{node.type_expr}[{node.size.value}]"
                    return node.inferred_type
                node.inferred_type = node.type_expr + "[]"
                return node.inferred_type
            if node.args is not None:
                # `new X(a, b, ...)` — validate the constructor call against the
                # class's `__init__` (signature stored with the vtable).
                self._check_class_constructor(node)
            node.inferred_type = node.type_expr + "*"
            return node.inferred_type

        if isinstance(node, SizeOf):
            self._resolve_sizeof_arg(node)
            return "int"

        if isinstance(node, CastExpr):
            self._infer_type(node.expr)
            resolved = self._resolve_type_alias(node.type_expr)
            if resolved == "auto":
                self.error(
                    "`auto` cannot be used as a cast target",
                    node,
                    code="E0001",
                    note="cast to an explicit type, or drop the cast",
                )
                resolved = getattr(node.expr, "inferred_type", None) or "int"
            node.type_expr = resolved
            node.inferred_type = resolved
            return resolved

        if isinstance(node, AsExpr):
            return self._infer_as_expr(node)

        if isinstance(node, InlineAsm):
            for _, arg_expr in node.inputs:
                self._infer_type(arg_expr)
            if node.outputs:
                return "i64"
            return "void"

        if isinstance(node, ExprStmt):
            return self._infer_type(node.expr)

        return None

    def _infer_children(self, node) -> list:
        """Child nodes that `_infer_type_recursive` descends into, in order."""
        if isinstance(node, BinOp):
            return [node.left, node.right]
        if isinstance(node, IfExp):
            return [node.cond, node.body, node.orelse]
        if isinstance(node, KeywordArg):
            return [node.value]
        if isinstance(node, UnaryOp):
            return [node.operand]
        if isinstance(node, Call):
            # `has`/`get_attr` are builtins handled entirely in
            # `_infer_has_get_attr`; the name argument must not be resolved as a
            # normal expression (an undeclared name is a *valid* has() arg and
            # must read as false, not error).
            if (
                isinstance(node.callee, Variable)
                and node.callee.name in ("has", "get_attr")
                and not self._user_has_builtin(node.callee.name)
            ):
                return []
            if (
                isinstance(node.callee, Variable)
                and node.callee.name == "isinstance"
                and not self._user_has_builtin(node.callee.name)
            ):
                # The class-name argument is not an expression; only the object
                # expression needs pre-inference.
                return [node.args[0]] if node.args else []
            if (
                isinstance(node.callee, Attr)
                and isinstance(node.callee.obj, Variable)
                and node.callee.obj.name == "super"
            ):
                # `super.method(...)` is resolved by `_infer_super_call`; the
                # `super` receiver is not a real expression to pre-infer.
                return list(node.args)
            return list(node.args)
        if isinstance(node, Index):
            return [node.obj, node.index]
        if isinstance(node, Attr):
            return [node.obj]
        if isinstance(node, Deref):
            return [node.operand]
        if isinstance(node, AddrOf):
            return [node.operand]
        if isinstance(node, NewExpr):
            children = [node.size] if node.size is not None else []
            children.extend(node.args or [])
            return children
        if isinstance(node, InlineAsm):
            return [arg_expr for _, arg_expr in node.inputs]
        if isinstance(node, ExprStmt):
            return [node.expr]
        if isinstance(node, CastExpr):
            return [node.expr]
        if isinstance(node, AsExpr):
            return [node.expr]
        if isinstance(node, BorrowExpr):
            return [node.operand]
        if isinstance(node, MoveExpr):
            return [node.operand]
        if isinstance(node, DeferStmt):
            return [node.body]
        return []

    def _read_children(self, node) -> list:
        """Complete child list for *read* collection (lints/ownership).

        ``_infer_children`` deliberately omits nodes that do not affect type
        inference.  Diagnostics need the fuller set: list/f-string elements,
        ``sizeof`` operands, inline-asm outputs, and non-simple call callees all
        contain real variable reads.
        """
        children = list(self._infer_children(node))
        if isinstance(node, Call):
            callee = node.callee
            if isinstance(callee, Variable):
                if callee.name in ("has", "get_attr") and getattr(node, "meta", None):
                    # The builtins stamp `meta` with the resolved object; every
                    # argument is an ordinary expression here.
                    return list(node.args)
            elif not isinstance(callee, Attr):
                # Attr receivers are collected by `_collect`'s Call branch.
                children.insert(0, callee)
        elif isinstance(node, ListLit):
            children.extend(node.items)
        elif isinstance(node, FString):
            children.extend(expr for kind, expr in node.parts if kind == "expr")
        elif isinstance(node, SizeOf):
            children.append(node.type_expr)
        elif isinstance(node, InlineAsm):
            children.extend(expr for _, expr in node.outputs)
        return children

    def _infer_combine(self, node):
        key = id(node)
        if key in self._infer_memo:
            return self._infer_memo[key]
        self._in_iterative = True
        try:
            t = self._infer_type_recursive(node)
        finally:
            self._in_iterative = False
        self._infer_memo[key] = t
        return t

    def _infer_type_iterative(self, node):
        memo = self._infer_memo
        if id(node) in memo:
            return memo[id(node)]
        stack = [("visit", node)]
        while stack:
            kind, n = stack.pop()
            key = id(n)
            if key in memo:
                continue
            if kind == "visit":
                children = self._infer_children(n)
                if children:
                    stack.append(("combine", n))
                    for c in reversed(children):
                        stack.append(("visit", c))
                else:
                    self._infer_combine(n)
            else:
                self._infer_combine(n)
        return memo[id(node)]

    @property
    def current_scope(self) -> Scope:
        return self.locals if self.locals is not None else self.globals

    def _infer_fnptr_ref(self, node: FuncPtrRef):
        """Resolve `(*a)(p1, p2) -> ret` to a canonical function-pointer type.

        The signature must match the declared function `a` (aliases resolved),
        and is recorded on the node so `_visit_vardecl` can upgrade the sugar
        declaration (`*void` / `void*`) to a real function pointer type.
        """
        sym = self.current_scope.lookup(node.func_name)
        if sym is None:
            sym = self._lazy_resolve(node.func_name)
        if sym is None or sym.kind not in ("function", "builtin_func"):
            self.error(
                f"use of undeclared function `{node.func_name}`",
                node,
                code="E1001",
            )
            return None
        params = [self._resolve_type_alias(p) for p in node.param_types]
        ret = self._resolve_type_alias(node.ret_type)
        fn = getattr(sym, "node", None)
        if isinstance(fn, FuncDef):
            declared = [
                self._resolve_type_alias(t) for k, t in fn.params.items() if k != "this"
            ]
            declared_ret = self._resolve_type_alias(fn.rettype or "void")
            if declared_ret != "auto" and (declared != params or declared_ret != ret):
                self.error(
                    f"function pointer signature `({', '.join(params)}) -> {ret}` "
                    f"does not match `{node.func_name}` declared as "
                    f"({', '.join(declared)}) -> {declared_ret}",
                    node,
                )
                return None
        sig = fn_type_str(params, ret)
        node.inferred_type = sig
        return sig

    def _check_fnptr_init(self, value_node, sig: str, report_node):
        """Validate the target function assigned to a `functionptr (*c)(...) -> ret`."""
        parts = parse_fn_type_str(sig)
        if parts is None:
            return
        target_name = None
        target_sig = None
        if isinstance(value_node, FuncPtrRef):
            target_sig = getattr(
                value_node, "inferred_type", None
            ) or self._infer_fnptr_ref(value_node)
        elif isinstance(value_node, Variable):
            sym = self.current_scope.lookup(value_node.name)
            if sym is None:
                sym = self._lazy_resolve(value_node.name)
            if sym is None:
                return  # undeclared identifier is reported by normal inference
            if sym.kind in ("function", "builtin_func") and isinstance(
                sym.node, FuncDef
            ):
                fn = sym.node
                target_name = value_node.name
                target_sig = fn_type_str(
                    [
                        self._resolve_type_alias(t)
                        for k, t in fn.params.items()
                        if k != "this"
                    ],
                    self._resolve_type_alias(fn.rettype or "void"),
                )
            elif is_fn_type(sym.type):
                target_name = value_node.name
                target_sig = sym.type
        if target_sig is not None and "auto" not in target_sig and target_sig != sig:
            self.error(
                f"function pointer `{sig}` cannot be initialized with "
                f"`{target_name or 'value'}` of type `{target_sig}`",
                report_node,
            )

    def _infer_indirect_call(self, node: Call, sig: str):
        parts = parse_fn_type_str(sig)
        if parts is None:
            return None
        params, ret = parts
        for arg in node.args:
            self._infer_type(arg)
        if len(node.args) != len(params):
            self.error(
                f"function pointer expects {len(params)} argument(s), "
                f"found {len(node.args)}",
                node,
            )
            return None
        node.meta = {"kind": "fnptr_call", "sig": sig}
        node.inferred_type = ret
        return ret

    def _resolve_callee(self, callee):
        if isinstance(callee, Variable):
            sym = self.current_scope.lookup(callee.name)
            if sym is None:
                sym = self._lazy_resolve(callee.name)
            if sym is None:
                if self._report_lazy_load_error(callee):
                    return None
                self.error(
                    f"use of undeclared identifier `{callee.name}`",
                    callee,
                    note=self._undeclared_call_note(callee.name),
                )
                return None
            if sym.kind not in ("function", "builtin_func"):
                # `obj()` -> `obj.__call__(...)`: a class-typed value/pointer
                # whose class defines the callable dunder is callable.
                m = self._find_class_dunder(sym.type, "__call__")
                if m is not None:
                    callee._dunder_via = self._base_of_t(sym.type)
                    return Symbol("function", m.rettype or "dynamic", m)
                self.error(
                    f"`{callee.name}` is not callable",
                    callee,
                    note=f"declared as `{sym.kind}`, not a function",
                )
                return None
            return sym
        return None

    def _infer_super_call(self, node: Call):
        """Resolve `super.method(args)` to the nearest base-class definition and
        stamp `node.meta` so codegen performs the *static* base-class call (no
        virtual dispatch — the base method is called directly)."""
        callee = node.callee
        mname = callee.name
        if self.current_class is None:
            self.error("`super` can only be used inside a class method", node)
            return None
        m, defnode = self._find_base_method(self.current_class, mname)
        if m is None:
            self.error(f"no base method named `{mname}`", node)
            return None
        expected = [k for k in m.params if k != "this"]
        if len(node.args) != len(expected):
            self.error(
                f"`super.{mname}` expects {len(expected)} argument(s), "
                f"found {len(node.args)}",
                node,
            )
            return None
        for arg in node.args:
            self._infer_type(arg)
        node.meta = {"kind": "super_call", "base": defnode.name, "name": mname}
        t = m.rettype
        if t in (None, "auto"):
            t = "void"
        node.inferred_type = t
        return t

    def _bind_call_args(self, call: Call, fn: FuncDef, skip_first: bool) -> bool:
        """Resolve keyword arguments and parameter defaults into positional form.

        Rewrites `call.args` into one plain expression per declared parameter
        (in declaration order), substituting each parameter's default
        expression where the caller supplied neither a positional nor a
        keyword argument. Returns False without touching the call when the
        binding is not applicable or is malformed, so the ordinary arity/type
        diagnostics in `_check_call_args` still report the problem.

        `skip_first` drops a leading implicit receiver (`this`), which applies
        only to the synthesized `obj(...)` -> `obj.__call__(...)` call.
        """
        params = list(fn.params.keys())
        defaults = getattr(fn, "defaults", None) or {}
        has_kw = any(isinstance(a, KeywordArg) for a in call.args)
        if not defaults and not has_kw:
            return False
        if skip_first:
            params = params[1:]
        positional = [a for a in call.args if not isinstance(a, KeywordArg)]
        if len(positional) > len(params):
            return False  # too many positionals: let the arity check report it
        bound: dict = {}
        for name, arg in zip(params, positional):
            bound[name] = arg
        for a in call.args:
            if not isinstance(a, KeywordArg):
                continue
            if a.name not in params:
                self.error(
                    f"function `{fn.name}` has no parameter named `{a.name}`",
                    a,
                    note=f"parameters are: {', '.join(params)}"
                    if params
                    else "this function takes no parameters",
                )
                return False
            if a.name in bound:
                self.error(
                    f"argument `{a.name}` given more than once",
                    a,
                    note="pass it either positionally or by keyword, not both",
                )
                return False
            bound[a.name] = a.value
        for name in params:
            if name in bound:
                continue
            if name in defaults:
                bound[name] = defaults[name]
            else:
                return False  # missing a required argument: arity check reports it
        call.args = [bound[name] for name in params]
        return True

    def _check_call_args(self, call: Call, sym: Symbol):
        expected_count = 0
        if sym.kind == "builtin_func":
            return
        callee_is_dunder = isinstance(call.callee, Variable) and bool(
            getattr(call.callee, "_dunder_via", None)
        )
        if sym.node and isinstance(sym.node, FuncDef):
            expected_count = len(sym.node.params) - (1 if callee_is_dunder else 0)
            if callee_is_dunder:
                call.param_types = [
                    t for p, t in sym.node.params.items() if p != "this"
                ]
            else:
                call.param_types = list(sym.node.params.values())
            # Keyword arguments / omitted trailing defaults are folded into a
            # plain positional list here, so codegen stays position-agnostic.
            self._bind_call_args(call, sym.node, callee_is_dunder)
        elif sym.node and isinstance(sym.node, (Import, CCode, Llvm)):
            for fname, (_, params, vararg) in sym.node.symbols:
                if fname == call.callee.name:
                    expected_count = len(params)
                    call.param_types = [pt for _, pt in params]
                    if vararg:
                        return
                    break
        actual_count = len(call.args)
        if expected_count != actual_count:
            name = call.callee.name if isinstance(call.callee, Variable) else "?"
            self.error(
                f"wrong number of arguments to `{name}`",
                call,
                note=f"expects {expected_count}, got {actual_count}",
            )
        if sym.node and isinstance(sym.node, FuncDef):
            for arg in call.args:
                if self._infer_type(arg) == "void":
                    self.error(
                        "passing a void expression as an argument",
                        arg,
                        code="E1002",
                        note="`void` functions/expressions return nothing to "
                        "pass to a parameter",
                    )
        elif sym.node and isinstance(sym.node, (Import, CCode, Llvm)):
            # Externs reached through a `ccode:`/`llvm:` block or a C import
            # carry a real signature, so the arguments can be checked too.
            # This is what makes a generated Scorpion library stub usable: a
            # SEF export table has names and addresses but no types, so the
            # stub is the only place those types exist.
            self._check_external_arg_types(call)

    # Types that carry no checking information: unknown, still-to-be-inferred,
    # or the catch-all dynamic value. Comparing against them proves nothing.
    _UNTYPED = frozenset((None, "", "dynamic", "auto", "void", "opaque"))

    @staticmethod
    def _is_null_constant(node) -> bool:
        """True for a C null pointer constant: the literal `0` or `null`.

        Both spellings parse to a Number whose value is "0", so a literal `0`
        passed to a pointer parameter means NULL, not the number zero.
        """
        return isinstance(node, Number) and (node.value or "").strip() == "0"

    def _check_external_arg_types(self, call: Call):
        """Type-check a call to an extern declared in a ccode/llvm/C import."""
        name = call.callee.name if isinstance(call.callee, Variable) else None
        if not name:
            return
        params = call.param_types or []
        for i, arg in enumerate(call.args):
            if i >= len(params):
                break
            expected = params[i]
            if expected in self._UNTYPED or expected.endswith("[]"):
                continue
            actual = self._infer_type(arg)
            if actual in self._UNTYPED:
                continue
            # A null pointer constant is a valid argument for any pointer
            # parameter; C spells it as a bare `0`, which infers to `int`.
            # `str` parameters lower to `i8*` too, so they are included even
            # though they are not spelled with a `*`.
            if (expected.endswith("*") or expected == "str") and self._is_null_constant(
                arg
            ):
                continue
            if _coerce_assign_ok(actual, expected):
                continue
            self.error(
                f"argument {i + 1} to `{name}` has type `{actual}`, "
                f"expected `{expected}`",
                arg,
                note="declared by a ccode:/llvm: block or an imported C header",
            )

    def _visit(self, node, scope: Scope | None = None):
        if self.enable_extensions:
            ctx = self._hook_context()
            ctx.data["scope"] = scope
            ctx.data["node"] = node
            for diag in get_global_hook_dispatcher().analyze_node(node, ctx):
                self._report_hook_diag(diag)
        if isinstance(node, FuncDef):
            self._visit_funcdef(node, scope)
        elif isinstance(node, If):
            self._visit_if(node, scope)
        elif isinstance(node, Return):
            self._visit_return(node)
        elif isinstance(node, Assign):
            self._visit_assign(node, scope)
        elif isinstance(node, VarDecl):
            self._visit_vardecl(node, scope)
        elif isinstance(node, Print):
            self._visit_print(node)
        elif isinstance(node, Break):
            self._visit_break(node)
        elif isinstance(node, Continue):
            self._visit_continue(node)
        elif isinstance(node, Assert):
            self._visit_assert(node)
        elif isinstance(node, While):
            self._visit_while(node, scope)
        elif isinstance(node, Switch):
            self._visit_switch(node, scope)
        elif isinstance(node, ExprStmt):
            self._infer_type(node.expr)
        elif isinstance(node, DeferStmt):
            self._visit(node.body, scope)
        elif isinstance(node, DelStmt):
            self._visit_del(node, scope)
        elif isinstance(node, Import):
            self._visit_import(node)
        elif isinstance(node, StructDef):
            self._visit_struct(node, scope)
        elif isinstance(node, ClassDef):
            self._visit_class(node, scope)
        elif isinstance(node, EnumDef):
            self._visit_enum(node, scope)
        elif isinstance(node, TypeAlias):
            self._visit_type_alias(node, scope)
        elif isinstance(node, Try):
            self._visit_try(node, scope)
        elif isinstance(node, Raise):
            self._visit_raise(node)
        elif (
            isinstance(node, Deref)
            or isinstance(node, AddrOf)
            or isinstance(node, NewExpr)
        ) or isinstance(node, SizeOf):
            self._infer_type(node)
        elif isinstance(node, InlineAsm):
            for _, var_expr in node.outputs:
                if isinstance(var_expr, Variable):
                    sym = self.current_scope.lookup(var_expr.name)
                    if sym is not None:
                        sym.initialized = True
            for _, var_expr in node.outputs:
                self._infer_type(var_expr)
            for _, arg_expr in node.inputs:
                self._infer_type(arg_expr)
        elif isinstance(node, CCode):
            self._visit_ccode(node)
        elif isinstance(node, Llvm):
            self._visit_llvm(node)
        elif (
            isinstance(node, Input)
            or isinstance(node, InputStr)
            or isinstance(node, InputBig)
            or isinstance(node, Signed67)
        ):
            pass
        elif isinstance(node, dict):
            self._visit_dict(node, scope)
        elif isinstance(node, (list, tuple)):
            for n in node:
                self._visit(n, scope)

    def _report_hook_diag(self, diag):
        """Surface a hook-returned Diagnostic through the local reporter."""
        if getattr(diag, "severity", None) is None:
            return
        sev = diag.severity
        note = None
        span = 0
        loc = getattr(diag, "location", None)
        tok = None
        if loc is not None and loc.line is not None:
            # Build a lightweight token so the reporter can point at the line.
            class _Tok:
                pass

            t = _Tok()
            t.line = loc.line
            t.column = loc.column or 1
            t.value = ""
            tok = t
        notes = getattr(diag, "notes", None) or []
        if notes:
            note = "; ".join(notes)
        code = getattr(diag, "code", None)
        if sev in (DiagnosticSeverity.ERROR, DiagnosticSeverity.FATAL):
            self.reporter.error(diag.message, tok, note, span=span, code=code)
        elif sev == DiagnosticSeverity.WARNING or sev == DiagnosticSeverity.NOTE:
            self.reporter.warning(diag.message, tok, note, span=span, code=code)

    def _resolve_module_path(
        self, module: str, sdk_path: str | None = None
    ) -> str | None:
        candidates = [module]
        if self._filedir:
            candidates.append(os.path.normpath(os.path.join(self._filedir, module)))
            # Walk up from the source file's directory so an import that lives in a
            # parent directory of the file (e.g. a vendored sibling package or the
            # stdlib math library) resolves no matter where the LSP workspace root is.
            # This mirrors the CLI behavior, which falls back to cwd when inside the
            # stdlib dir. Plain first-match search path, same as C's quoted #include.
            d = os.path.normpath(self._filedir)
            seen = set()
            while True:
                parent = os.path.dirname(d)
                if parent == d or parent in seen:
                    break
                seen.add(parent)
                candidates.append(os.path.normpath(os.path.join(parent, module)))
                d = parent
        if self._workspace_root:
            candidates.append(
                os.path.normpath(os.path.join(self._workspace_root, module))
            )
        if module.endswith(".h") and "/" in module:
            parts = module.split("/")
            framework_name = parts[0]
            header_path = "/".join(parts[1:])
            sdk_paths = [sdk_path] if sdk_path else []
            sdk_paths.extend(_get_sdk_paths())
            for sdk in sdk_paths:
                for framework_dir in (
                    os.path.join(
                        sdk,
                        "System/Library/Frameworks",
                        f"{framework_name}.framework",
                        "Headers",
                    ),
                    os.path.join(
                        sdk,
                        "System/Library/Frameworks",
                        f"{framework_name}.framework",
                        "Versions/A/Headers",
                    ),
                ):
                    candidate = os.path.join(framework_dir, header_path)
                    if candidate not in candidates:
                        candidates.append(candidate)
        for candidate in candidates:
            if os.path.exists(candidate):
                return candidate
        return None

    def _maybe_header_impl_file(self, resolved):
        """If a C header import has a same-basename .c/.cc definition file
        beside it (e.g. project-local `foo.h` + `foo.c`), return its path so
        the compiler compiles/links the definitions. System and framework
        headers have no sibling source, so callers get None and keep the lazy
        extern-only behavior."""
        low = resolved.lower()
        if not (low.endswith(".h") or low.endswith(".hpp")):
            return None
        base = resolved.rsplit(".", 1)[0]
        for ext in (".c", ".cc"):
            impl = base + ext
            if os.path.exists(impl):
                return impl
        return None

    def _visit_import(self, node: Import):
        module = node.module

        is_file_import = (
            module.endswith(".c")
            or module.endswith(".cc")
            or module.endswith(".h")
            or module.endswith(".cpy")
            or module.startswith('"')
        )

        if not is_file_import and not module.startswith("@"):
            # Bare imports of built-in C libraries (e.g. `import "math"`) must
            # take precedence over local package names of the same identifier.
            # Users can still force a package import via the explicit `@scope/name`
            # syntax when a package intentionally shadows a C library.
            if resolve_library(module) is not None:
                result = resolve_library(module)
                if result is not None:
                    symbols, kind = result
                    self._imported_clibs.add(module)
                    self._register_import_symbols(symbols, node)
                    return

        # Deep extension forms: e.g. @std.net.something (runtime-resolved). Heuristic: if third segment looks like a submodule API beyond pkg, but our canonical is group.pkg.subfile for CPM.
        # For CPM: group.pkg  OR group.pkg.file  => try CPM import.
        is_deep_extension = False  # keep for future; not the same as group.pkg.file

        if not is_file_import:
            if self._try_cpm_import(node, module):
                return
            # Deep std extension (runtime-resolved by package extensions): e.g. std.pkg.sub or @std/pkg/sub
            if (
                module.startswith("@")
                and module[1:].startswith("std")
                and (module[1:].count("/") >= 2 or module[1:].count(".") >= 2)
            ):
                return
            if not module.startswith("@") and module.startswith("std."):
                parts = module.split(".")
                if len(parts) >= 3:
                    return

        if module.startswith("@"):
            self.error(f"package `{module}` not installed — run 'cpm install'", node)
            return

        resolved = self._resolve_module_path(module, node.sdk_path)

        if not is_file_import:
            result = resolve_library(module)
            if result is None:
                self.error(f"unknown library `{module}`", node)
            else:
                symbols, kind = result
                self._imported_clibs.add(module)
                self._register_import_symbols(symbols, node)
            return

        if resolved is None:
            note = None
            if "/" in module and not node.sdk_path and not _get_sdk_paths():
                note = (
                    "no C SDK found on this system — install Xcode Command Line "
                    'Tools, or point cpy at one with sdk("...")'
                )
            self.error(f"file not found: `{module}`", node, note=note)
            return

        search_paths = [node.sdk_path] if node.sdk_path else []
        search_paths.extend(_get_sdk_paths())

        if module.endswith(".c") or module.endswith(".cc"):
            result = parse_c_source(resolved)
            if result:
                self._register_import_symbols(result[0], node)
            node.src_file = resolved
        elif module.endswith(".h"):
            framework = _framework_name_from_path(resolved)
            if framework:
                node.frameworks.append(framework)
            node.symbols = []
            node.var_names = set()
            self._lazy_imports.append(
                {
                    "node": node,
                    "path": resolved,
                    "search_paths": search_paths,
                    "loaded": False,
                }
            )
            impl = self._maybe_header_impl_file(resolved)
            if impl is not None and not framework:
                node.src_file = impl
            return
        elif module.endswith(".cpy"):
            result = self._import_cpy(resolved, node)
            if result:
                self._register_import_symbols(result[0], node)
        elif "/" in module:
            ext = module.rsplit(".", 1)[-1] if "." in module else ""
            if ext in ("c", "cc"):
                result = parse_c_source(resolved)
                if result:
                    self._register_import_symbols(result[0], node)
                node.src_file = resolved
            elif ext == "cpy":
                result = self._import_cpy(resolved, node)
                if result:
                    self._register_import_symbols(result[0], node)
            else:
                framework = _framework_name_from_path(resolved)
                if framework:
                    node.frameworks.append(framework)
                node.symbols = []
                node.var_names = set()
                self._lazy_imports.append(
                    {
                        "node": node,
                        "path": resolved,
                        "search_paths": search_paths,
                        "loaded": False,
                    }
                )
                impl = self._maybe_header_impl_file(resolved)
                if impl is not None and not framework:
                    node.src_file = impl
                return
        else:
            result = None

        if result is None:
            self.error(f"unknown library `{module}`", node)

    def _register_imported_types(self, nodes):
        """Register struct/class type symbols reachable through an imported
        module's own imports.

        Functions are re-exported by name, but their parameter/return types
        need the defining module's `StructDef`/`ClassDef` node in scope, or the
        consumer gets `cannot access field ... on non-struct type` (the type
        name resolves to nothing). Walks nested `Import.sub_ast` chains so
        transitive types work as far as the import graph goes."""
        for ast_node in nodes:
            if isinstance(ast_node, (StructDef, ClassDef)):
                if not self.globals.lookup_local(ast_node.name):
                    kind = "class" if isinstance(ast_node, ClassDef) else "struct"
                    self.globals.define(ast_node.name, Symbol(kind, None, ast_node))
            elif isinstance(ast_node, TypeAlias):
                if not self.globals.lookup_local(ast_node.name):
                    self.globals.define(
                        ast_node.name,
                        Symbol("type_alias", ast_node.target_type, ast_node),
                    )
            elif isinstance(ast_node, Import):
                self._register_imported_types(getattr(ast_node, "sub_ast", None) or [])

    def _register_import_symbols(self, symbols, node, var_names=None):
        s = self.globals
        var_names = var_names or set()
        node.var_names = var_names
        for fname, (ret_type, params, vararg) in symbols.items():
            existing = s.lookup_local(fname)
            if not existing:
                kind = "variable" if fname in var_names else "function"
                s.define(fname, Symbol(kind, ret_type, node))
        node.symbols = list(symbols.items())

    def _register_import_constants(self, constants, node):
        s = self.globals
        for name, val in constants.items():
            existing = s.lookup_local(name)
            if not existing:
                sym = Symbol("variable", "int", node)
                sym.const_value = val
                s.define(name, sym)

    def _visit_ccode(self, node):
        """Register functions defined by an embedded `ccode:` block.

        The C body is scanned the same way `import "file.c"` scans its source
        (via clib.parse_c_source) so every non-static, non-`main` function is
        callable from cpyte and its signature is known for arg checks. The
        emitted symbols are cached on the node for the bytecoder to declare.
        """
        if getattr(node, "symbols", None) is not None:
            return
        if not node.value:
            node.symbols = []
            node.var_names = set()
            return
        fd, path = tempfile.mkstemp(suffix=".c", prefix="ccode_sem_")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(node.value)
            result = parse_c_source(path)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        if not result:
            node.symbols = []
            node.var_names = set()
            return
        node.symbols = list(result[0].items())
        node.var_names = set()
        node.includes = sorted(self._imported_clibs)
        node.src_file = self.filepath
        tok = getattr(node, "_token", None)
        node.src_line = getattr(tok, "line", None) if tok is not None else None
        self._register_import_symbols(result[0], node)

    def _visit_llvm(self, node):
        """Register functions defined by an embedded `llvm:` block.

        Safe `llvm:` blocks are scanned for their `define`d function
        signatures so calls from cpyte are type-checked like any other call.
        `unsafe llvm:` blocks are literal copy-paste: no signatures are
        registered, so their functions are not directly callable from cpyte.
        """
        if getattr(node, "symbols", None) is not None:
            return
        if node.unsafe or not node.value:
            node.symbols = []
            node.var_names = set()
            return
        result = parse_llvm_ir_text(node.value)
        if not result:
            node.symbols = []
            node.var_names = set()
            return
        node.symbols = list(result[0].items())
        node.var_names = set()
        self._register_import_symbols(result[0], node)

    def _lazy_resolve(self, name):
        """Resolve `name` from a lazily-imported header on first use.

        Headers are parsed on demand (once per analyzer, cached) and only the
        symbol actually referenced is registered, so `import "Framework.h"`
        pulls in just the bytecode the program uses.
        """
        if not self._lazy_imports:
            return None
        for entry in self._lazy_imports:
            if not entry.get("loaded"):
                cache = self._lazy_header_cache
                key = (entry["path"], tuple(entry["search_paths"] or ()))
                if key not in cache:
                    try:
                        result = parse_header_file(entry["path"], entry["search_paths"])
                    except Exception as e:
                        entry["loaded"] = True
                        if self._lazy_load_error is None:
                            self._lazy_load_error = (
                                f"could not load imported header `{entry['path']}`: {e}"
                            )
                        continue
                    symbols, _kind, constants, frameworks, var_names = result
                    cache[key] = (symbols, constants, var_names, frameworks)
                (
                    entry["symbols"],
                    entry["constants"],
                    entry["var_names"],
                    entry["frameworks"],
                ) = cache[key]
                entry["loaded"] = True
                node = entry["node"]
                for fw in entry.get("frameworks", ()):
                    if fw and fw not in node.frameworks:
                        node.frameworks.append(fw)
            symbols = entry.get("symbols", {})
            if name in symbols:
                return self._lazy_register_used(
                    entry["node"], name, symbols[name], entry.get("var_names", set())
                )
            constants = entry.get("constants", {})
            if name in constants:
                return self._lazy_register_const(entry["node"], name, constants[name])
        return None

    def _report_lazy_load_error(self, node) -> bool:
        """Report a header load/parse failure once, at the first use site.

        Returns True if a load error was reported (caller should skip its own
        'undeclared identifier' diagnostic since the real root cause is the
        broken import).
        """
        if self._lazy_load_error is None:
            return False
        self.error(
            self._lazy_load_error,
            node,
            note="the imported header could not be loaded or parsed",
        )
        self._lazy_load_error = None
        return True

    def _undeclared_call_note(self, name: str) -> str:
        """Help text for an unresolved call target.

        A `scorpion_*` call in a program without the `#scorpion` directive is
        almost always a missing opt-in rather than a typo, so point at the
        directive instead of the generic scope advice.
        """
        if name.startswith("scorpion_") and not self.scorpion:
            return "the Scorpion ABI needs `#scorpion` on the first line of the file"
        if name.startswith("uefi_") and not self.uefi:
            return "the UEFI ABI needs `#uefi` on the first line of the file"
        suggestion = self._suggest(name, self._scope_names())
        if suggestion:
            return (
                f"did you mean `{suggestion}`?; call target must be a function "
                "defined in scope"
            )
        return "call target must be a function defined in scope"

    def _lazy_register_used(self, node, name, entry, var_names=()):
        existing = self.globals.lookup_local(name)
        if existing is not None:
            return existing
        ret_type, params, vararg = entry
        kind = "variable" if name in var_names else "function"
        sym = Symbol(kind, ret_type, node)
        self.globals.define(name, sym)
        if node.symbols is None:
            node.symbols = []
        if not any(fname == name for fname, _ in node.symbols):
            node.symbols.append((name, entry))
        if kind == "variable":
            if node.var_names is None:
                node.var_names = set()
            node.var_names.add(name)
        return sym

    def _lazy_register_const(self, node, name, value):
        existing = self.globals.lookup_local(name)
        if existing is not None:
            return existing
        sym = Symbol("variable", "int", node)
        sym.const_value = value
        self.globals.define(name, sym)
        return sym

    def _find_package_entry(self, search_dir: str, pkg_name: str) -> str | None:
        for dir_candidate in (search_dir, os.path.join(search_dir, "src")):
            if not os.path.isdir(dir_candidate):
                continue
            for entry_name in (
                f"{pkg_name}.cpy",
                "package.cpy",
                "main.cpy",
            ):
                entry_path = os.path.join(dir_candidate, entry_name)
                if os.path.isfile(entry_path):
                    return entry_path
        return None

    def _check_llvm_version(self, pkg_dir: str) -> None:
        pkg_toml = os.path.join(pkg_dir, "package.toml")
        if not os.path.isfile(pkg_toml):
            return
        try:
            import tomllib

            with open(pkg_toml, "rb") as f:
                data = tomllib.load(f)
        except Exception:
            return
        meta = data.get("package", {})
        if not meta.get("prebuilt", False):
            return
        expected = meta.get("llvm_version", "")
        if not expected:
            return
        import llvmlite.binding as llvm

        v = llvm.llvm_version_info
        actual = f"{v[0]}.{v[1]}.{v[2]}"
        if actual != expected:
            print(
                f"WARNING: package `{meta.get('name', '?')}` was prebuilt with LLVM {expected}, "
                f"current LLVM is {actual} — mismatch may cause errors",
                file=sys.stderr,
            )

    def _import_prebuilt(self, ll_dir: str, node: Import):
        self._check_llvm_version(ll_dir)
        ll_files = []
        symbols = {}
        for root, _dirs, files in os.walk(ll_dir):
            for f in sorted(files):
                if not f.endswith(".ll"):
                    continue
                path = os.path.join(root, f)
                with open(path) as fh:
                    content = fh.read()
                for m in re.finditer(
                    r'^\s*define\s+.*?@(?:"(\w+)"|(\w+))\s*\(([^)]*)\)',
                    content,
                    re.MULTILINE,
                ):
                    func_name = m.group(1) or m.group(2)
                    params_str = m.group(3).strip()
                    param_count = (
                        len([p for p in params_str.split(",") if p.strip()])
                        if params_str
                        else 0
                    )
                    if func_name not in symbols:
                        symbols[func_name] = (
                            "int",
                            [(f"p{i}", "int") for i in range(param_count)],
                            False,
                        )
                ll_files.append(path)
        if symbols:
            node.prebuilt_ll_files = ll_files
            self._register_import_symbols(symbols, node)
            return symbols, "prebuilt"
        return None

    def _try_cpm_import(self, node: Import, module: str) -> bool:
        roots = cpm_module_roots(self._workspace_root, self._filedir)
        has_cpm_root = any(os.path.isdir(root) for root in roots)

        submodule_parts = []
        pkg_name = None
        scope = None
        is_legacy = False

        # Canonical: group.pkg[.file...] e.g. std.collections.hash_map
        # Legacy: @group/pkg/... or @group.pkg... (deprecated)
        if module.startswith("@"):
            is_legacy = True
            raw = module[1:].replace(".", "/")
            canon = raw.replace("/", ".")
            self.warning(
                f"deprecated import style `{module}`; use `{canon}` (canonical: `group.pkg[.file]`)",
                node,
                note="formatter will rewrite to the canonical form; please update imports",
            )
            pparts = [p for p in raw.split("/") if p != ""]
            if len(pparts) < 1:
                return False
            # Deep extension like @std.math.foo (>=3 parts) is runtime-resolved; do not CPM-resolve.
            if len(pparts) >= 3 and pparts[0] == "std":
                return False
            scope = pparts[0]
            if len(pparts) == 1:
                pkg_name = pparts[0]
                submodule_parts = []
            else:
                pkg_name = pparts[1]
                if len(pparts) > 2:
                    submodule_parts = pparts[2:]
        else:
            parts = [p for p in module.split(".") if p != ""]
            if len(parts) == 0:
                return False
            # Canonical deep extension: std.pkg.sub... (>=3 parts) is runtime-resolved by extensions.
            if len(parts) >= 3 and parts[0] == "std":
                return False
            if len(parts) == 1:
                pkg_name = parts[0]
                scope = None
                submodule_parts = []
            else:
                # group.pkg(.sub...) — canonical CPM submodule
                scope = parts[0]
                pkg_name = parts[1]
                if len(parts) > 2:
                    submodule_parts = parts[2:]

        if pkg_name is None:
            return False

        if (
            pkg_name in self._loaded_packages
            and not has_cpm_root
            and len(submodule_parts) == 0
            and scope is None
        ):
            self._register_import_symbols({}, node)
            return True

        manifest_only = False
        for cpm_root in roots:
            if not os.path.isdir(cpm_root):
                continue

            pkg_dir = None
            if scope is not None:
                # look under @scope/pkg_name
                cand = os.path.join(cpm_root, f"@{scope}", pkg_name)
                if os.path.isdir(cand):
                    pkg_dir = cand
            else:
                # no scope: search for a dir named pkg_name under any @group
                # try common: scan for @*/pkg_name
                for g in _dir_entries(cpm_root):
                    if g.startswith("@"):
                        cand = os.path.join(cpm_root, g, pkg_name)
                        if os.path.isdir(cand):
                            pkg_dir = cand
                            break
                if pkg_dir is None:
                    # also allow flat pkg_name (non-scoped)
                    cand = os.path.join(cpm_root, pkg_name)
                    if os.path.isdir(cand):
                        pkg_dir = cand

            if pkg_dir is None or not os.path.isdir(pkg_dir):
                continue

            versions = sort_cpm_versions(
                [
                    d
                    for d in _dir_entries(pkg_dir)
                    if os.path.isdir(os.path.join(pkg_dir, d))
                ]
            )
            if not versions:
                continue
            version_dir = os.path.join(pkg_dir, versions[0])

            if self.enable_extensions and self._load_package_manifest(
                version_dir, pkg_name
            ):
                manifest_only = True

            # Submodule import: group.pkg.file or legacy forms
            if len(submodule_parts) > 0:
                base = submodule_parts[0]
                tried = []
                cand_paths = [os.path.join(version_dir, base + ".cpy")]
                if len(submodule_parts) > 1:
                    cand_paths.append(
                        os.path.join(version_dir, *submodule_parts) + ".cpy"
                    )
                for fpath in cand_paths:
                    tried.append(fpath)
                    if os.path.isfile(fpath):
                        result = self._import_cpy(fpath, node)
                        if result:
                            self._register_import_symbols(result[0], node)
                        return True
                found_any = _package_submodule_index(version_dir).get(base, [])
                if len(found_any) == 1:
                    result = self._import_cpy(found_any[0], node)
                    if result:
                        self._register_import_symbols(result[0], node)
                    return True
                if len(found_any) > 1:
                    listed = ", ".join(sorted(found_any))
                    self.error(
                        f"submodule `{base}` is ambiguous in package `@{scope or '?'}{os.sep}{pkg_name}`; found: {listed}",
                        node,
                    )
                    return True
                tried_str = "; ".join(tried)
                self.error(
                    f"submodule/file `{base}` not found in package `{scope + '.' + pkg_name if scope else pkg_name}` (looked for: {tried_str})",
                    node,
                    note="canonical form: `group.pkg.file`; no aliases are applied",
                )
                return True

            cpy_file = self._find_package_entry(version_dir, pkg_name)
            if cpy_file:
                result = self._import_cpy(cpy_file, node)
                if result:
                    self._register_import_symbols(result[0], node)
                return True
            result = self._import_prebuilt(version_dir, node)
            if result:
                return True

        if manifest_only or (
            self.enable_extensions and pkg_name in self._loaded_packages
        ):
            self._register_import_symbols({}, node)
            return True
        return False

    def _import_cpy(self, module: str, node: Import | None = None):
        try:
            real = os.path.realpath(module)
        except OSError:
            real = os.path.abspath(module)
        if real in self._imported_cpy_files:
            if node is not None:
                node.module_tag = module_tag(real)
                node.sub_ast = []
            return {}, "cpy"
        self._imported_cpy_files.add(real)

        try:
            with open(module) as f:
                source = f.read()
        except FileNotFoundError:
            self.error(f"file not found: `{module}`")
            return None

        cache_key = (
            real,
            hashlib.sha256(source.encode("utf-8")).hexdigest(),
            self._workspace_root or "",
        )
        # An unchanged imported module is already lexed, parsed and semantically
        # stamped: replay only symbol registration instead of re-indexing the
        # whole file on every edit to the importing document.
        cached_ast = _IMPORTED_AST_CACHE.get(cache_key)
        if cached_ast is not None:
            return self._import_symbols_from_ast(cached_ast, real, node)

        # An imported module may import CPM packages that declare parser-phase
        # keywords/hooks. Load only those packages before lexing this file.
        from .mainpie import _load_package_manifests_from_source, _source_package_names

        transitive = _source_package_names(source)
        if transitive:
            _load_package_manifests_from_source(self._workspace_root, transitive)

        lex = Lexer(source)
        try:
            tokens = lex.get_tokens()
        except LexerError as e:
            self.error(f"lex error in imported `{module}`: {e}")
            return None

        try:
            imported_ast, _ = parse_file(tokens)
        except ParseError as e:
            self.error(f"parse error in imported `{module}`: {e}")
            return None

        # Run semantic analysis on imported file. The sub-analyzer tags every
        # top-level definition it visits with this module's own tag, so the
        # definitions below keep their provenance as they are propagated into
        # the importing program.
        sub = SemanticAnalyzer(
            source, filepath=module, workspace_root=self._workspace_root
        )
        if not sub.analyze(imported_ast):
            self.error(f"imported file `{module}` has semantic errors")
            return None

        if len(_IMPORTED_AST_CACHE) >= _IMPORTED_AST_CACHE_LIMIT:
            _IMPORTED_AST_CACHE.clear()
        _IMPORTED_AST_CACHE[cache_key] = imported_ast
        return self._import_symbols_from_ast(imported_ast, real, node)

    def _import_symbols_from_ast(self, imported_ast, real, node):
        """Replay symbol registration for an already analyzed imported AST."""
        # Extract public functions and structs
        symbols = {}
        sub_ast = []
        for ast_node in imported_ast:
            if isinstance(ast_node, (CCode, Llvm)):
                existing_syms = getattr(ast_node, "symbols", None) or []
                if existing_syms:
                    self._register_import_symbols(
                        dict(existing_syms),
                        ast_node,
                        var_names=getattr(ast_node, "var_names", set()) or set(),
                    )
                else:
                    if isinstance(ast_node, CCode):
                        self._visit_ccode(ast_node)
                    else:
                        self._visit_llvm(ast_node)
                sub_ast.append(ast_node)
            elif isinstance(ast_node, FuncDef) and ast_node.visibility == "public":
                params = [(name, ptype) for name, ptype in ast_node.params.items()]
                ret_type = ast_node.rettype or "int"
                symbols[ast_node.name] = (ret_type, params, False)
                sub_ast.append(ast_node)
            elif isinstance(ast_node, FuncDef):
                sub_ast.append(ast_node)
            elif isinstance(ast_node, VarDecl):
                # Imported module globals must reach codegen so their
                # initializers run with the module's top-level statements.
                sub_ast.append(ast_node)
                if ast_node.is_const and not self.globals.lookup_local(
                    ast_node.name
                ):
                    self.globals.define(
                        ast_node.name,
                        Symbol("const", ast_node.var_type, ast_node),
                    )
            elif isinstance(ast_node, StructDef):
                sub_ast.append(ast_node)
                existing = self.globals.lookup_local(ast_node.name)
                if not existing:
                    self.globals.define(ast_node.name, Symbol("struct", None, ast_node))
            elif isinstance(ast_node, ClassDef):
                sub_ast.append(ast_node)
                if not self.globals.lookup_local(ast_node.name):
                    self.globals.define(ast_node.name, Symbol("class", None, ast_node))
            elif isinstance(ast_node, TypeAlias):
                sub_ast.append(ast_node)
                if not self.globals.lookup_local(ast_node.name):
                    self.globals.define(
                        ast_node.name,
                        Symbol("type_alias", ast_node.target_type, ast_node),
                    )
            elif isinstance(ast_node, Import):
                for fname, (ret_type, params, vararg) in ast_node.symbols:
                    if fname not in symbols:
                        symbols[fname] = (ret_type, params, vararg)

                self._register_imported_types(getattr(ast_node, "sub_ast", None) or [])

                if getattr(ast_node, "sub_ast", None):
                    sub_ast.append(ast_node)

        if node is not None:
            node.module_tag = module_tag(real)
            node.sub_ast = sub_ast
        return symbols, "cpy"

    def _visit_dict(self, node: dict, scope: Scope | None = None):
        t = node.get("type")
        if t == "while":
            self._visit_while(node, scope)
        elif t == "for":
            self._visit_for(node, scope)

    def _visit_funcdef(self, node: FuncDef, scope: Scope | None = None):
        s = scope or self.globals
        existing = s.lookup_local(node.name)
        if existing and node.name not in self._forward_names:
            self.error(
                f"redefinition of `{node.name}`",
                node,
                note="a function with this name already exists in this scope",
            )
            return
        if existing:
            self._forward_names.discard(node.name)

        if node.rettype == "decorated":
            has_code = False

            def _find_code(stmts):
                nonlocal has_code
                if has_code:
                    return
                for stmt in stmts:
                    if (
                        isinstance(stmt, ExprStmt)
                        and isinstance(stmt.expr, Call)
                        and isinstance(stmt.expr.callee, Variable)
                        and stmt.expr.callee.name == "code"
                    ):
                        has_code = True
                        return
                    subs = []
                    for attr in ("body", "orelse"):
                        sub = getattr(stmt, attr, None)
                        if isinstance(sub, list):
                            subs.extend(sub)
                    if isinstance(stmt, Try):
                        for h in getattr(stmt, "handlers", None) or []:
                            subs.extend(getattr(h, "body", None) or [])
                    if subs:
                        _find_code(subs)

            _find_code(node.body)
            if not has_code:
                self.error(
                    "decorator function with return type `decorated` must call code()",
                    node,
                    note="code() invokes the original function; "
                    "without it the decorator has no effect",
                )

        # `type Alias = Base` applies to return types and parameter types too.
        if node.rettype and node.rettype != "auto":
            node.rettype = self._resolve_type_alias(node.rettype, None, node)
        node.params = {
            pname: (
                ptype
                if ptype == "auto"
                else self._resolve_type_alias(ptype, None, node)
            )
            for pname, ptype in node.params.items()
        }
        sym = Symbol("function", node.rettype or "void", node)
        s.define(node.name, sym)

        is_auto_ret = node.rettype == "auto"
        if is_auto_ret:
            self._auto_ret_stack.append([])

        old_func = self.current_func
        self.current_func = node
        old_in_decorator = self._in_decorator
        self._in_decorator = node.rettype == "decorated"
        old_locals = self.locals
        self.locals = Scope(s)

        const_params = set(getattr(node, "const_params", None) or ())
        for param_name, param_type in node.params.items():
            if param_type == "auto":
                self.error(
                    f"cannot infer the type of parameter `{param_name}`: "
                    f"parameters have no initializer to infer from",
                    node,
                    code="E0001",
                    note="declare an explicit parameter type",
                )
            if param_name in const_params:
                # Constant-view parameter: read-only inside the function, but the
                # caller's value stays fully modifiable outside.
                self.locals.define(
                    param_name, Symbol("const_view", param_type or None, node)
                )
            else:
                psym = Symbol("variable", param_type or None, node)
                if param_type == "dynamic":
                    psym.dynamic = True
                self.locals.define(param_name, psym)

        for stmt in node.body:
            self._visit(stmt, self.locals)

        if is_auto_ret:
            node.rettype = self._resolve_auto_return(node, self._auto_ret_stack.pop())
            sym.type = node.rettype

        self._check_ownership(node.body, node)
        self._check_lints(node.body, node)

        self.current_func = old_func
        self._in_decorator = old_in_decorator
        self.locals = old_locals

    def _check_lints(self, body, fn):
        """Hygiene lints: unused-local warnings, unreachable-code warnings, and
        a missing-return error for non-void functions that can fall off the end.

        All diagnostics here are advisory (best-effort over simple control flow)
        and are gated so they never break a valid compile: unused/unreachable are
        warnings; a definitely-missing return is an error only when the function
        has no `return` statement anywhere in its body.
        """
        reads: set = set()
        declared: list = []  # (name, VarDecl-node)
        written: set = set()
        terminates: set = set()  # names of `return`-terminated statements
        has_return = [False]

        def walk(stmt, terminated):
            """Return True if the rest of the enclosing block is unreachable."""
            if isinstance(stmt, Return):
                has_return[0] = True
                names = set()
                _collect(stmt.value, names)
                reads.update(names)
                return True
            if isinstance(stmt, Raise):
                names = set()
                _collect(stmt.message, names)
                reads.update(names)
                return True
            if isinstance(stmt, (Break, Continue)):
                return True
            if isinstance(stmt, VarDecl):
                if stmt.name and not stmt.name.startswith("_"):
                    declared.append((stmt.name, stmt, terminated))
                # reads capture the RHS
                names = set()
                _collect(stmt.init, names)
                reads.update(names)
                return False
            if isinstance(stmt, Assign):
                if isinstance(stmt.target, Variable):
                    written.add(stmt.target.name)
                else:
                    # e.g. `*p = v` or `arr[i] = v` — the base of the target is a
                    # read of the underlying variable.
                    names = set()
                    _collect(stmt.target, names)
                    reads.update(names)
                names = set()
                _collect(stmt.value, names)
                reads.update(names)
                return False
            if isinstance(stmt, Print):
                for arg in stmt.value:
                    names = set()
                    _collect(arg, names)
                    reads.update(names)
                return False
            if isinstance(stmt, ExprStmt):
                names = set()
                _collect(stmt.expr, names)
                reads.update(names)
                return False
            if isinstance(stmt, Assert):
                names = set()
                _collect(stmt.cond, names)
                _collect(stmt.message, names)
                reads.update(names)
                return False
            if isinstance(stmt, InlineAsm):
                names = set()
                _collect(stmt, names)
                reads.update(names)
                return False
            if isinstance(stmt, DelStmt):
                if isinstance(stmt.target, Variable):
                    reads.add(stmt.target.name)
                else:
                    names = set()
                    _collect(stmt.target, names)
                    reads.update(names)
                return False
            if isinstance(stmt, DeferStmt):
                names = set()
                _collect(stmt.body, names)
                reads.update(names)
                return False
            if isinstance(stmt, Try):
                names = set()
                for s in stmt.body:
                    walk(s, False)
                for handler in getattr(stmt, "handlers", None) or []:
                    for s in getattr(handler, "body", None) or []:
                        walk(s, False)
                return False
            if isinstance(stmt, If):
                names = set()
                _collect(stmt.cond, names)
                reads.update(names)
                then_ret = False
                els_ret = False
                for s in stmt.body:
                    then_ret = walk(s, then_ret) or then_ret
                for s in getattr(stmt, "orelse", None) or []:
                    els_ret = walk(s, els_ret) or els_ret
                # If the condition is a constant true/false, the other branch is
                # unreachable; otherwise fall through only if both branches return.
                return then_ret and els_ret
            if isinstance(stmt, While):
                names = set()
                _collect(stmt.cond, names)
                reads.update(names)
                for s in stmt.body:
                    walk(s, False)
                # a `while True:` without a break is non-terminating; treat as
                # terminating only if the loop body is unreachable-agnostic.
                return False
            if isinstance(stmt, dict) and stmt.get("type") == "for":
                names = set()
                _collect(stmt.get("iter"), names)
                reads.update(names)
                # The loop variable itself is not a local declaration for W1001,
                # but its body may be the only read of other locals.
                for s in stmt.get("body") or []:
                    walk(s, False)
                return False
            if isinstance(stmt, Switch):
                names = set()
                _collect(stmt.value, names)
                reads.update(names)
                for branch in getattr(stmt, "cases", []):
                    names = set()
                    _collect(branch[0], names)
                    reads.update(names)
                    for s in branch[1]:
                        walk(s, False)
                return False
            # default container
            for child in getattr(stmt, "body", None) or []:
                walk(child, False)
            return False

        def _collect(node, acc: set):
            if node is None:
                return
            if isinstance(node, Variable):
                acc.add(node.name)
                return
            if isinstance(node, Call):
                if isinstance(node.callee, Variable):
                    acc.add(node.callee.name)
                elif isinstance(node.callee, Attr):
                    # Method-call receiver (`obj.method(...)`) counts as a read.
                    _collect(node.callee.obj, acc)
                if (
                    isinstance(node.callee, Variable)
                    and node.callee.name in ("has", "get_attr")
                    and getattr(node, "meta", None)
                ):
                    for child in node.args:
                        _collect(child, acc)
                    return
            for child in self._read_children(node):
                _collect(child, acc)

        for stmt in body:
            terminated = walk(stmt, False)
            # If a statement sets terminated True, subsequent statements in the
            # same block are unreachable — handled via the walker's signal.
            if terminated:
                continue
        # Unreachable-code warning: statements in a block after a terminator.
        self._warn_unreachable(body)

        # Unused-local warnings (only for locals, skipping params/_ -prefixed).
        param_names = set(fn.params.keys())
        for name, node, _term in declared:
            if name in param_names or name.startswith("_"):
                continue
            if name in reads:
                continue
            self.warning(
                f"local `{name}` is assigned but never used",
                getattr(node, "name_token", None) or node,
                span=0,
                code="W1001",
                note=(
                    "read it, remove it, or rename it to `_"
                    f"{name}` to mark the assignment as intentional"
                ),
            )

        # Missing-return lint: a non-void function that has no `return` at all.
        # cpyte implicitly returns 0, so this is advisory rather than a fatal
        # error — it flags a likely-intended `return <value>` omission.
        rettype = fn.rettype
        if (
            rettype
            and rettype not in ("void", "auto", "dynamic", "decorated")
            and not has_return[0]
        ):
            self.warning(
                f"missing `return` in function `{fn.name}` returning `{rettype}`; "
                f"it will implicitly return 0",
                fn,
                span=0,
                code="W1002",
                note="add a `return <value>` before the end of the function body",
            )

    def _warn_unreachable(self, body):
        for stmt in body:
            if isinstance(stmt, (Return, Break, Continue, Raise)):
                idx = body.index(stmt) + 1
                for after in body[idx:]:
                    self.warning(
                        "unreachable code",
                        after,
                        span=1,
                        code="W1003",
                        note="this statement follows a return/break/continue and "
                        "will never run",
                    )
                break
            if isinstance(stmt, If):
                self._warn_unreachable(stmt.body)
                self._warn_unreachable(getattr(stmt, "orelse", None) or [])
            elif isinstance(stmt, While):
                self._warn_unreachable(stmt.body)
            elif isinstance(stmt, dict) and stmt.get("type") == "for":
                self._warn_unreachable(stmt.get("body") or [])
            elif isinstance(stmt, Try):
                self._warn_unreachable(stmt.body)
                for handler in getattr(stmt, "handlers", None) or []:
                    self._warn_unreachable(getattr(handler, "body", None) or [])
            elif isinstance(stmt, Switch):
                for branch in getattr(stmt, "cases", []):
                    self._warn_unreachable(branch[1])
            elif hasattr(stmt, "body") and isinstance(stmt.body, list):
                self._warn_unreachable(stmt.body)

    def _check_ownership(self, body, fn):
        """Intra-procedural ownership + memory analysis (supportive, not a
        full sound borrow checker).

        Tracks, per named variable, whether it holds a `new` allocation and
        whether it has been freed/moved. Emits:
          * warning when a `new`-allocated variable is never freed (unmanaged
            memory / leak),
          * warning when a `new`-allocated variable is overwritten without
            freeing it first,
          * error when a variable is used after `move`,
          * warning when a value is mutated while it has an outstanding
            immutable borrow.
        Because cpyte has no runtime ownership metadata, this is best-effort
        static analysis over the function's statement list, walking into
        branch/loop bodies sequentially.
        """
        # state: name -> 'owned' | 'freed' | 'moved' | 'plain'
        # borrowed: name -> set of "ro"/"mut" outstanding borrows
        state: dict = {}
        borrowed: dict = {}
        visited: set = set()
        escaped: set = set()  # names mentioned in any `return` value

        def is_new_expr(v):
            if isinstance(v, NewExpr):
                return True
            if isinstance(v, CastExpr):
                return is_new_expr(v.expr)
            if isinstance(v, BorrowExpr) or isinstance(v, MoveExpr):
                return False
            return False

        def is_heap_alloc_expr(v):
            """True for `new` allocations and raw C heap allocs (`malloc`,
            `calloc`, `realloc`), so ownership tracking matches how these are
            actually reclaimed (manual `free`)."""
            return _is_heap_alloc_expr(v)

        def free_target(v):
            """If expression is a free()/deferring-free call over a variable,
            return the variable name, else None."""
            val = v
            if isinstance(val, DeferStmt):
                val = val.body
            if isinstance(val, ExprStmt):
                val = val.expr
            if (
                isinstance(val, Call)
                and isinstance(val.callee, Variable)
                and val.callee.name == "free"
                and len(val.args) == 1
                and isinstance(val.args[0], Variable)
            ):
                return val.args[0].name
            return None

        def used_names(v, acc):
            if isinstance(v, Variable):
                acc.add(v.name)
            for child in self._read_children(v):
                used_names(child, acc)

        def mark_owned(name, node):
            if state.get(name) == "owned":
                self.warning(
                    f"unmanaged memory: `{name}` already holds a heap allocation "
                    f"that is never freed before being overwritten",
                    node,
                    note=f"use `free({name})` (or `defer free({name})`) before reassigning",
                )
            state[name] = "owned"

        def walk_stmt(stmt, frame):
            if id(stmt) in visited:
                return
            if isinstance(stmt, VarDecl):
                if is_heap_alloc_expr(stmt.init):
                    mark_owned(stmt.name, stmt)
                elif isinstance(stmt.init, MoveExpr) and isinstance(
                    stmt.init.operand, Variable
                ):
                    src = stmt.init.operand.name
                    if state.get(src) == "moved":
                        self.error(
                            f"`{src}` is already moved",
                            stmt,
                            note="cannot move a value that has already been moved",
                        )
                    if state.get(stmt.name) == "owned":
                        self.warning(
                            f"assigning `move {src}` to `{stmt.name}` drops its previous "
                            f"heap allocation without freeing it",
                            stmt,
                        )
                    state[stmt.name] = state.get(src) or "plain"
                    state[src] = "moved"
                elif isinstance(stmt.init, BorrowExpr) and isinstance(
                    stmt.init.operand, Variable
                ):
                    borrowed.setdefault(stmt.init.operand.name, set()).add(
                        "mut" if stmt.init.mutable else "ro"
                    )
                return
            if isinstance(stmt, Assign):
                if isinstance(stmt.target, Variable):
                    name = stmt.target.name
                    if "ro" in borrowed.get(name, set()):
                        self.warning(
                            f"mutating `{name}` while it is immutably borrowed",
                            stmt,
                            note=f"`borrow {name}` forbids mutation until the borrow ends",
                        )
                    if state.get(name) == "moved":
                        self.error(
                            f"cannot reinitialize `{name}`; it was already moved",
                            stmt,
                        )
                    if is_heap_alloc_expr(stmt.value):
                        mark_owned(name, stmt)
                    elif isinstance(stmt.value, MoveExpr) and isinstance(
                        stmt.value.operand, Variable
                    ):
                        src = stmt.value.operand.name
                        if state.get(src) == "moved":
                            self.error(
                                f"`{src}` is already moved",
                                stmt,
                                note="cannot move a value that has already been moved",
                            )
                        if state.get(name) == "owned":
                            self.warning(
                                f"moving `{src}` into `{name}` drops its previous "
                                f"heap allocation without freeing it",
                                stmt,
                            )
                        st = state.get(src) or "plain"
                        state[name] = st
                        state[src] = "moved"
                    else:
                        if state.get(name) == "owned":
                            # reassigning to a non-freed owned var leaks the old
                            # allocation unless it is an internal pointer update.
                            self.warning(
                                f"unmanaged memory: reassigning `{name}` discards its "
                                f"previous heap allocation without freeing it",
                                stmt,
                                note=f"call `free({name})` first (e.g. `defer free({name})`)",
                            )
                    if isinstance(stmt.value, BorrowExpr) and isinstance(
                        stmt.value.operand, Variable
                    ):
                        borrowed.setdefault(stmt.value.operand.name, set()).add(
                            "mut" if stmt.value.mutable else "ro"
                        )
                else:
                    # Store through a non-variable target (`p[0] = v`,
                    # `(*p).f = v`, `p.f = v`): reads of freed/moved pointers in
                    # the target and value are still use-after-free.
                    names = set()
                    used_names(stmt.target, names)
                    if stmt.value is not None:
                        used_names(stmt.value, names)
                    for n in names:
                        if state.get(n) == "freed":
                            self.warning(
                                f"use of `{n}` after it was freed",
                                stmt,
                                note="`free()` releases the memory; the value is dangling",
                            )
                return
            if isinstance(stmt, Return):
                names = set()
                if stmt.value is not None:
                    if isinstance(stmt.value, (list, tuple)):
                        for item in stmt.value:
                            used_names(item, names)
                    else:
                        used_names(stmt.value, names)
                for n in names:
                    if state.get(n) == "freed":
                        self.warning(
                            f"use of `{n}` after it was freed",
                            stmt,
                            note="`free()` releases the memory; the value is dangling",
                        )
                escaped.update(names)
                return
            if isinstance(stmt, Print):
                names = set()
                for arg in stmt.value:
                    if isinstance(arg, (list, tuple)):
                        for item in arg:
                            used_names(item, names)
                    else:
                        used_names(arg, names)
                for n in names:
                    if state.get(n) == "moved":
                        self.error(
                            f"use of `{n}` after it was moved",
                            stmt,
                            note="`move` transfers ownership; the value is no longer valid",
                        )
                    elif state.get(n) == "freed":
                        self.warning(
                            f"use of `{n}` after it was freed",
                            stmt,
                            note="`free()` releases the memory; the value is dangling",
                        )
                return
            if isinstance(stmt, (If, While)):
                for s in stmt.body:
                    walk_stmt(s, frame)
                for s in getattr(stmt, "orelse", None) or []:
                    walk_stmt(s, frame)
                return
            if isinstance(stmt, DelStmt):
                tgt = stmt.target
                if isinstance(tgt, Variable) and stmt.del_kind == "heap":
                    name = tgt.name
                    if state.get(name) == "freed":
                        self.warning(
                            f"`{name}` is already freed",
                            stmt,
                            note="double-free of a heap allocation",
                        )
                    elif state.get(name) == "moved":
                        self.warning(
                            f"`del {name}` called on a value that was already moved",
                            stmt,
                        )
                    elif state.get(name) == "owned":
                        state[name] = "freed"
                    return
                if isinstance(tgt, Variable):
                    state.pop(tgt.name, None)
                    return
                return
            if isinstance(stmt, DeferStmt):
                ft = free_target(stmt)
                if ft is not None:
                    if not self.no_gc:
                        self.warning(
                            f"manual `free({ft})` while the GC is enabled",
                            stmt,
                            note="GC-managed `new` allocations are reclaimed by the GC; "
                            "manually freeing them risks a double-free. Mark this "
                            "module `#nogc` to manage memory manually.",
                        )
                    if state.get(ft) == "freed":
                        self.warning(
                            f"`{ft}` is already freed",
                            stmt,
                            note="double-free of a heap allocation",
                        )
                    elif state.get(ft) == "moved":
                        self.warning(
                            f"`free({ft})` called on a value that was already moved",
                            stmt,
                        )
                    elif state.get(ft) == "plain":
                        self.warning(
                            f"`free({ft})` called on a value that was not allocated "
                            f"with `new`/`malloc` in this function",
                            stmt,
                        )
                    state[ft] = "freed"
                    return
            if isinstance(stmt, ExprStmt):
                e = stmt.expr
                ft = free_target(stmt)
                if ft is not None:
                    if not self.no_gc:
                        self.warning(
                            f"manual `free({ft})` while the GC is enabled",
                            stmt,
                            note="GC-managed `new` allocations are reclaimed by the GC; "
                            "manually freeing them risks a double-free. Mark this "
                            "module `#nogc` to manage memory manually.",
                        )
                    if state.get(ft) == "freed":
                        self.warning(
                            f"`{ft}` is freed more than once",
                            stmt,
                            note="double-free of a heap allocation",
                        )
                    elif state.get(ft) == "moved":
                        self.warning(
                            f"`free({ft})` called on a value that was already moved",
                            stmt,
                        )
                    elif state.get(ft) == "plain":
                        self.warning(
                            f"`free({ft})` called on a value that was not allocated "
                            f"with `new`/`malloc` in this function",
                            stmt,
                        )
                    state[ft] = "freed"
                    return
                # Generic expression walking: detect moves, borrows, use-after-move.
                if isinstance(e, MoveExpr) and isinstance(e.operand, Variable):
                    name = e.operand.name
                    state[name] = "moved"
                    return
                if isinstance(e, BorrowExpr) and isinstance(e.operand, Variable):
                    b = borrowed.setdefault(e.operand.name, set())
                    b.add("mut" if e.mutable else "ro")
                    return
                # plain expression statement — detect use-after-move + mutation of
                # immutably-borrowed vars.
                names = set()
                used_names(e, names)
                for n in names:
                    if state.get(n) == "moved":
                        self.error(
                            f"use of `{n}` after it was moved",
                            stmt,
                            note="`move` transfers ownership; the value is no longer valid",
                        )
                    elif state.get(n) == "freed":
                        self.warning(
                            f"use of `{n}` after it was freed",
                            stmt,
                            note="`free()` releases the memory; the value is dangling",
                        )
                # detect writes to immutably-borrowed variables (best effort)
                tgt = None
                if isinstance(e, Assign):
                    if isinstance(e.target, Variable):
                        tgt = e.target.name
                elif isinstance(e, Call) and isinstance(e.callee, Variable):
                    pass
                if tgt is not None and "ro" in borrowed.get(tgt, set()):
                    self.warning(
                        f"mutating `{tgt}` while it is immutably borrowed",
                        stmt,
                        note="`borrow {tgt}` forbids mutation until the borrow ends",
                    )
                return
            # fallback: recurse into known container bodies
            for child in getattr(stmt, "body", None) or []:
                if isinstance(
                    child,
                    (
                        ExprStmt,
                        VarDecl,
                        Assign,
                        If,
                        While,
                        DelStmt,
                        DeferStmt,
                        Return,
                        Print,
                    ),
                ):
                    walk_stmt(child, frame)

        for stmt in body:
            if not isinstance(
                stmt,
                (
                    ExprStmt,
                    VarDecl,
                    Assign,
                    If,
                    While,
                    DelStmt,
                    DeferStmt,
                    Return,
                    Print,
                ),
            ):
                continue
            walk_stmt(stmt, fn)

        # Final leak warning for allocations still owned at function end.
        # Only meaningful without the GC: with the GC enabled, `new` memory is
        # reclaimed automatically, so a manual "leak" is not an actual leak.
        if self.no_gc:
            for name, st in state.items():
                if st == "owned" and name not in escaped:
                    self.warning(
                        f"unmanaged memory: heap allocation held by `{name}` is never freed",
                        fn,
                        note=f"add `defer free({name})` to release it on scope exit",
                    )

    def _visit_if(self, node: If, scope: Scope | None = None):
        self._infer_type(node.cond)
        old_locals = self.locals
        body_scope = Scope(scope or self.current_scope)
        self.locals = body_scope
        for stmt in node.body:
            self._visit(stmt, body_scope)
        if node.orelse:
            else_scope = Scope(scope or self.current_scope)
            self.locals = else_scope
            for stmt in node.orelse:
                self._visit(stmt, else_scope)
        self.locals = old_locals

    def _infer_auto_type(self, inferred, node, what: str) -> str:
        """Resolve `auto` to the concrete type of an initializer value.

        `inferred` is the type inferred for the value. A value with no concrete
        type (e.g. a `void` call) cannot constrain `auto` and is a clean error.
        """
        if inferred in (None, "", "void", "auto"):
            self.error(
                f"cannot infer `auto` type of {what}: the value has no concrete type",
                node,
                code="E0001",
                note="declare an explicit type instead",
            )
            return "int"
        resolved = self._resolve_type_alias(inferred) or inferred
        self._check_generic_type(resolved)
        return resolved

    def _resolve_auto_return(self, node: FuncDef, ret_types: list) -> str:
        """Resolve an `auto` return type from the function's return statements.

        Every `return <expr>` contributes its inferred type. No value returns
        (or only bare `return`) infer `void`; a single distinct value type is
        the inferred return type; conflicting value types are a clean error.
        """
        uniq: list[str] = []
        for t in ret_types:
            if t in (None, "", "void", "auto"):
                continue
            if all(_array_family(t) != _array_family(u) for u in uniq):
                uniq.append(t)
        if not uniq:
            return "void"
        if len(uniq) > 1:
            shown = ", ".join(f"`{t}`" for t in uniq)
            self.error(
                f"cannot infer `auto` return type of `{node.name}`: "
                f"conflicting return types {shown}",
                node,
                code="E0001",
                note="give the function an explicit return type",
            )
        return uniq[0]

    def _visit_return(self, node: Return):
        if node.value is not None:
            val_type = self._infer_type(node.value)
            if (
                self.current_func is not None
                and self.current_func.rettype == "auto"
                and self._auto_ret_stack
            ):
                self._auto_ret_stack[-1].append(val_type)
            if self.current_func:
                expected = self.current_func.rettype
                if (
                    expected
                    and expected != "auto"
                    and val_type
                    and _array_family(expected) != _array_family(val_type)
                    and expected != "dynamic"
                    and val_type != "dynamic"
                ):
                    valid_conversions = [
                        ("int", "int64"),
                        ("int", "uint64"),
                        ("int64", "int"),
                        ("uint64", "int"),
                        ("int64", "uint64"),
                        ("uint64", "int64"),
                        ("float", "double"),
                        ("double", "float"),
                        ("str", "char*"),
                        ("char*", "str"),
                        ("str", "char"),
                        ("char", "str"),
                        ("int", "big"),
                        ("int64", "big"),
                        ("uint64", "big"),
                        ("big", "big"),
                        ("int", "ubig"),
                        ("int64", "ubig"),
                        ("uint64", "ubig"),
                        ("size_t", "ubig"),
                        ("big", "ubig"),
                        ("ubig", "ubig"),
                        ("ubig", "big"),
                        # Narrow unsigned words (ABI struct field widths).
                        ("int", "uint8"),
                        ("int", "uint16"),
                        ("int", "uint32"),
                        ("uint8", "int"),
                        ("uint16", "int"),
                        ("uint32", "int"),
                        ("uint8", "uint16"),
                        ("uint8", "uint32"),
                        ("uint16", "uint32"),
                        ("uint32", "uint16"),
                        ("uint16", "int64"),
                        ("uint32", "int64"),
                        ("uint16", "uint64"),
                        ("uint32", "uint64"),
                        ("uint8", "int64"),
                        ("uint8", "uint64"),
                        ("uint8", "size_t"),
                        ("uint16", "size_t"),
                        ("uint32", "size_t"),
                        ("int64", "uint8"),
                        ("int64", "uint16"),
                        ("int64", "uint32"),
                        ("uint64", "uint8"),
                        ("uint64", "uint16"),
                        ("uint64", "uint32"),
                        ("size_t", "uint8"),
                        ("size_t", "uint16"),
                        ("size_t", "uint32"),
                        ("char", "int"),
                        ("char", "int64"),
                        ("char", "uint64"),
                        ("char", "size_t"),
                        ("char", "uint8"),
                        ("char", "float"),
                        ("char", "double"),
                        ("int", "char"),
                        ("int64", "char"),
                        ("uint64", "char"),
                        ("size_t", "char"),
                        ("uint8", "char"),
                        ("float", "char"),
                        ("double", "char"),
                    ]
                    ok = (val_type, expected) in valid_conversions or int_coercible(
                        val_type, expected
                    )
                    ok = ok or (val_type == "int" and expected.endswith("*"))
                    ok = ok or (
                        val_type == "str"
                        and (expected.endswith("*") or expected == "char")
                    )
                    ok = ok or (
                        expected == "str"
                        and (val_type.endswith("*") or val_type == "char")
                    )
                    if not ok:
                        self.error(
                            f"return type `{val_type}` does not match declared return type `{expected}`",
                            node,
                            note=f"in function `{self.current_func.name}`",
                        )
        else:
            if (
                self.current_func
                and self.current_func.rettype
                and self.current_func.rettype != "void"
            ):
                self.error(
                    f"missing return value in function returning `{self.current_func.rettype}`",
                    node,
                    note=f"function `{self.current_func.name}` expects a return value of type `{self.current_func.rettype}`",
                )

    def _is_negative_constant(self, expr):
        # True for compile-time-negative literals like `-5`. ubig is "its own
        # parse (no minus)", so a negative constant must never enter an unsigned
        # big value.
        if isinstance(expr, UnaryOp):
            if getattr(expr, "op", None) is not None and expr.op.name == "MINUS":
                return isinstance(expr.operand, Number)
        return False

    def _check_ubig_no_negative(self, expr, node, ctx):
        if self._is_negative_constant(expr):
            self.error(
                "cannot store a negative constant in a `ubig`",
                node,
                note="`ubig` is unsigned (its own parse has no minus); use a `big` "
                f"or non-negative value instead ({ctx})",
            )

    _ARRAY_APPEND_CONVERSIONS = [
        ("int", "int64"),
        ("int", "uint64"),
        ("int", "size_t"),
        ("int64", "int"),
        ("uint64", "int"),
        ("int64", "uint64"),
        ("uint64", "int64"),
        ("int64", "size_t"),
        ("uint64", "size_t"),
        ("size_t", "int"),
        ("size_t", "int64"),
        ("size_t", "uint64"),
        ("float", "double"),
        ("double", "float"),
        ("str", "char"),
        ("char", "str"),
        ("int", "big"),
        ("int64", "big"),
        ("uint64", "big"),
        ("size_t", "big"),
        ("big", "big"),
        ("int", "ubig"),
        ("int64", "ubig"),
        ("uint64", "ubig"),
        ("size_t", "ubig"),
        ("big", "ubig"),
        ("ubig", "ubig"),
        ("ubig", "big"),
        ("char", "int"),
        ("char", "int64"),
        ("char", "uint64"),
        ("char", "size_t"),
        ("char", "uint8"),
        ("int", "char"),
        ("int64", "char"),
        ("uint64", "char"),
        ("size_t", "char"),
        ("uint8", "char"),
    ]

    def _append_value_compatible(self, val_type, elem_type):
        """Same convertibility rules as `_visit_assign`: an int can be appended
        to an int64[] (etc.) and pointers/str/char interchange as they do in
        plain assignment."""
        if val_type is None or elem_type is None:
            return False
        if val_type == elem_type:
            return True
        if (
            int_coercible(val_type, elem_type)
            or (val_type, elem_type) in self._ARRAY_APPEND_CONVERSIONS
        ):
            return True
        if val_type == "int" and elem_type.endswith("*"):
            return True
        if val_type == "str" and (elem_type.endswith("*") or elem_type == "char"):
            return True
        if elem_type == "str" and (val_type.endswith("*") or val_type == "char"):
            return True
        return False

    def _infer_len(self, node):
        for arg in node.args:
            self._infer_type(arg)
        if len(node.args) != 1:
            self.error(
                "len() expects exactly 1 argument (an array)",
                node,
                note=f"got {len(node.args)}",
            )
            return None
        arg_t = getattr(node.args[0], "inferred_type", None)
        # `len(s)` on a string is strlen(), not an array-length lookup. This
        # used to be unreachable: `str` was excluded from the dunder branch
        # below and then failed the `[]` test, so no spelling could succeed.
        if arg_t == "str":
            node.inferred_type = "int64"
            return "int64"
        if arg_t and arg_t != "dynamic":
            m = self._find_class_dunder(arg_t, "__len__")
            if m is not None:
                if self._dunder_arity_ok(m, 0):
                    node.inferred_type = m.rettype or "int64"
                    return node.inferred_type
        if arg_t is None or not arg_t.endswith("[]"):
            self.error(
                f"len() requires an array argument, got "
                f"`{arg_t if arg_t is not None else 'unknown'}`",
                node,
                note="len() returns the registered element count of an array "
                "(`range()` or a list literal or `str_split()` result), or "
                "strlen() for a `str`; fixed-size and raw C buffers have no "
                "registered length",
            )
            return None
        node.inferred_type = "int64"
        return "int64"

    def _infer_append(self, node):
        for arg in node.args:
            self._infer_type(arg)
        if len(node.args) != 2:
            self.error(
                "append() expects exactly 2 arguments (array, value)",
                node,
                note=f"got {len(node.args)}",
            )
            return None
        target = node.args[0]
        value = node.args[1]
        if not isinstance(target, (Variable, Index, Attr)):
            self.error(
                "append() target must be an lvalue (a variable, array element "
                "or struct field), not an arbitrary expression",
                node,
            )
            return None
        target_t = getattr(target, "inferred_type", None)
        if target_t is None or not target_t.endswith("[]"):
            # A `dynamic[]` element (`dynarr[i]`) or a dynamic struct field can
            # hold a list at runtime; only bare scalar `dynamic` values are
            # rejected (they have no underlying registered buffer).
            if target_t == "dynamic" and isinstance(target, (Index, Attr)):
                node.inferred_type = "dynamic"
                return "dynamic"
            self.error(
                f"append() target must be an array, got "
                f"`{target_t if target_t is not None else 'unknown'}`",
                node,
                note="append() grows `T[]` / `dynamic[]` values created by "
                "`new T[n]`, `range()`, a list literal or `str_split()`; it "
                "cannot grow fixed-size or raw C buffers",
            )
            return None
        if isinstance(target, Variable):
            sym = self.current_scope.lookup(target.name)
            if sym is not None and sym.kind in ("const", "const_view"):
                self.error(
                    f"cannot append to constant{'-view' if sym.kind == 'const_view' else ''} `{target.name}`",
                    node,
                    note="append() mutates the array; declare it as a variable",
                )
                return None
        elem_t = target_t[:-2]
        if elem_t != "dynamic":
            value_t = getattr(value, "inferred_type", None)
            if value_t != "dynamic" and not self._append_value_compatible(
                value_t, elem_t
            ):
                self.error(
                    f"cannot append value of type "
                    f"`{value_t if value_t is not None else 'unknown'}` to an "
                    f"array of `{elem_t}`",
                    node,
                )
                return None
        node.inferred_type = target_t
        return target_t

    def _user_has_builtin(self, name: str) -> bool:
        sym = self.current_scope.lookup(name)
        return sym is not None and sym.kind == "function"

    def _infer_has_get_attr(self, node: Call, name: str):
        """Semantic analysis for the `has` / `get_attr` builtins.

        `has(x)`            — does a variable named `x` exist? (compile-time if
                              the name is declared/undeclared; runtime if `x`
                              is a promoted dynamic var and the value may have
                              been erased by `del`)
        `has(x)` (expr)     — is a pointer non-null / a dynamic value set?
        `has(obj, "f")`     — does `obj` (a struct/class, or ptr to one) have
                              field `f`? (const when the name is a literal)
        `has(obj, fname)`   — runtime strcmp dispatch when the name is a
                              runtime `str` expression.
        `get_attr(o, "f")`  — read field `f` of `o` (static GEP when literal).
        `get_attr(o, fname)`— runtime dispatch when the name is a `str` expr;
                              requires all fields to share one type.
        """
        if name == "has":
            if len(node.args) == 1:
                return self._infer_has_one(node)
            if len(node.args) == 2:
                return self._infer_has_field(node)
            self.error(
                "has() expects 1 or 2 arguments",
                node,
                note="has(name) -> does the variable exist?; "
                'has(obj, "field") -> does the field exist?',
            )
            return None
        # get_attr
        if len(node.args) != 2:
            self.error(
                "get_attr() expects 2 arguments",
                node,
                note='get_attr(obj, "field") reads a struct/class field by name',
            )
            return None
        obj, name_arg = node.args[:2]
        obj_t = self._infer_type(obj)
        is_lit = isinstance(name_arg, String)
        if is_lit:
            name_arg.inferred_type = "str"
        else:
            name_t = self._infer_type(name_arg)
            if name_t != "str":
                self.error(
                    "get_attr() field argument must be a string literal or a "
                    "`str` expression",
                    name_arg,
                    note=f"got `{name_t}`",
                )
                return None
        field_name = name_arg.value if is_lit else None
        lookup_t = (obj_t or "").removesuffix("*").removesuffix("[]")
        struct_sym = self.current_scope.lookup(lookup_t) if lookup_t else None
        fields = []
        if struct_sym and struct_sym.kind == "class" and struct_sym.node:
            fields = self._collect_class_fields(struct_sym.node)
        elif struct_sym and struct_sym.kind == "struct" and struct_sym.node:
            fields = list(struct_sym.node.fields)
        elif not (obj_t and obj_t.endswith("*")) and obj_t != "dynamic":
            if obj_t != "dynamic":
                self.error(
                    f"get_attr() requires a struct/class object, got `{obj_t}`",
                    obj,
                )
                return None
        if obj_t == "dynamic":
            self.error(
                "get_attr() requires a statically-typed struct/class object; "
                "the field set of a `dynamic` value cannot be resolved",
                obj,
            )
            return None
        if not fields:
            self.error(
                f"get_attr() target `{obj_t}` has no resolvable fields",
                obj,
            )
            return None
        if is_lit:
            for f in fields:
                if f.name == field_name:
                    node.inferred_type = f.type_expr
                    node.meta = {
                        "kind": "get_attr_lit",
                        "field": field_name,
                        "obj": obj,
                    }
                    return f.type_expr
            self.error(
                f"type `{obj_t}` has no field `{field_name}`",
                node,
                note="get_attr() field names are resolved against the struct "
                "definition",
            )
            return None
        types = {f.type_expr for f in fields}
        if len(types) != 1:
            self.error(
                f"runtime get_attr() on `{obj_t}` requires all fields to share "
                "one type",
                node,
                note=f"fields resolve to {sorted(types)}; use a string-literal "
                "field name for mixed-type structs",
            )
            return None
        uniform = next(iter(types))
        node.inferred_type = uniform
        node.meta = {
            "kind": "get_attr_dyn",
            "struct": lookup_t,
            "obj": obj,
            "uniform_type": uniform,
        }
        return uniform

    def _infer_has_one(self, node: Call):
        arg = node.args[0]
        if isinstance(arg, Variable):
            sym = self.current_scope.lookup(arg.name)
            if sym is None:
                node.inferred_type = "bool"
                node.meta = {"kind": "has_const", "value": False}
            elif sym.dynamic or sym.type == "dynamic":
                node.inferred_type = "bool"
                node.meta = {"kind": "has_dyn_var", "target": arg}
            else:
                node.inferred_type = "bool"
                node.meta = {"kind": "has_const", "value": True}
            return "bool"
        arg_t = self._infer_type(arg)
        if arg_t and arg_t.endswith("*"):
            node.inferred_type = "bool"
            node.meta = {"kind": "has_ptr", "target": arg}
            return "bool"
        if arg_t == "dynamic":
            node.inferred_type = "bool"
            node.meta = {"kind": "has_dyn_val", "target": arg}
            return "bool"
        self.error(
            "has() expects a variable name, a pointer, or a `dynamic` value",
            arg,
            note=f"got `{arg_t}`",
        )
        return None

    def _infer_has_field(self, node: Call):
        obj, name_arg = node.args[:2]
        obj_t = self._infer_type(obj)
        is_lit = isinstance(name_arg, String)
        if is_lit:
            name_arg.inferred_type = "str"
        else:
            name_t = self._infer_type(name_arg)
            if name_t != "str":
                self.error(
                    "has() field argument must be a string literal or a `str` "
                    "expression",
                    name_arg,
                    note=f"got `{name_t}`",
                )
                return None
        field_name = name_arg.value if is_lit else None
        lookup_t = (obj_t or "").removesuffix("*").removesuffix("[]")
        struct_sym = self.current_scope.lookup(lookup_t) if lookup_t else None
        if not (struct_sym and struct_sym.kind in ("struct", "class")):
            if obj_t == "dynamic":
                self.error(
                    'has(obj, "field") requires a statically-typed struct '
                    "/class object",
                    obj,
                )
                return None
            self.error(
                f'has(obj, "field") requires a struct/class object, got `{obj_t}`',
                obj,
            )
            return None
        fields = (
            self._collect_class_fields(struct_sym.node)
            if struct_sym.kind == "class"
            else list(struct_sym.node.fields)
        )
        if is_lit:
            node.inferred_type = "bool"
            node.meta = {
                "kind": "has_field_const",
                "value": any(f.name == field_name for f in fields),
            }
            return "bool"
        node.inferred_type = "bool"
        node.meta = {
            "kind": "has_field_dyn",
            "struct": lookup_t,
            "obj": obj,
        }
        return "bool"

    def _class_chain(self, cls: str) -> list:
        """Resolve a class name to its ancestor chain `[cls, base, ..., root]`."""
        chain = []
        sym = self.current_scope.lookup(cls)
        if sym is None or sym.kind != "class":
            sym = self.globals.lookup(cls)
        cnode = sym.node if sym is not None and sym.kind == "class" else None
        seen = set()
        while cnode is not None and cnode.name not in seen:
            seen.add(cnode.name)
            chain.append(cnode.name)
            if cnode.base:
                bsym = (self.current_scope or self.globals).lookup(cnode.base)
                cnode = (
                    bsym.node
                    if bsym is not None
                    and isinstance(bsym.node, (ClassDef, ProtocolDef))
                    else None
                )
            else:
                cnode = None
        return chain

    def _infer_isinstance(self, node: Call):
        """Semantic analysis for the `isinstance(obj, Class)` builtin.

        O(1) class-id RTTI: a virtual class object carries a vtable whose field 0
        is its class id; a per-class ancestor grid built at codegen turns
        "is T an ancestor-or-equal of the runtime class?" into one grid read.
        Sealed chains are monomorphic (no vptr), so those resolve at compile
        time from the declared type.
        """
        if len(node.args) != 2:
            self.error(
                "isinstance() expects 2 arguments",
                node,
                note="isinstance(obj, Class) -> does `obj`'s runtime class "
                "derive from `Class` (or equal it)?",
            )
            return None
        obj, cls_arg = node.args[:2]
        obj_t = self._infer_type(obj)
        base_t = (obj_t or "").removesuffix("*").removesuffix("[]")
        if not isinstance(cls_arg, Variable):
            self.error(
                "isinstance() class argument must be a class name",
                cls_arg,
                note="pass the class identifier directly, e.g. `isinstance(x, Animal)`",
            )
            return None
        cls_name = cls_arg.name
        obj_sym = (
            (self.current_scope or self.globals).lookup(base_t) if base_t else None
        )
        if not (obj_sym and obj_sym.kind == "class"):
            self.error(
                "isinstance() requires a class object/pointer as its first argument",
                obj,
                note=f"got `{obj_t}`",
            )
            return None
        cls_sym = (self.current_scope or self.globals).lookup(cls_name)
        if cls_sym is None or cls_sym.kind != "class":
            self.error(f"`{cls_name}` is not a class", cls_arg)
            return None
        obj_chain = self._class_chain(base_t)
        cls_chain = self._class_chain(cls_name)
        node.inferred_type = "bool"
        if cls_name in obj_chain:
            # Static type B is at/under T: every object of static type B IS-A T.
            node.meta = {"kind": "is_const", "value": True}
            return "bool"
        # Root decides virtualness: the whole chain is sealed iff its root is.
        root_sym = (self.current_scope or self.globals).lookup(obj_chain[-1])
        root_node = root_sym.node if root_sym is not None else None
        if root_node is not None and getattr(root_node, "sealed", False):
            # Sealed = monomorphic, no vptr -> no runtime type info. Anything
            # below the declared type (or an unrelated class) is unknowable
            # statically, so it answers false.
            node.meta = {"kind": "is_const", "value": False}
            return "bool"
        if base_t in cls_chain:
            # Virtual object whose static type underlies T: only the runtime
            # class id (vtable field 0) can decide.
            node.meta = {"kind": "is_runtime", "cls": cls_name}
            return "bool"
        node.meta = {"kind": "is_const", "value": False}
        return "bool"

    def _infer_as_expr(self, node: AsExpr):
        """Semantic analysis for `x as T` — a safe runtime downcast.

        Shares the Stage-3 RTTI decision tree with `_infer_isinstance`, but the
        result is a `T*` pointer: `x as T` yields `x` re-typed as `T*` when the
        runtime class of `x` is a descendant-or-equal of `T`, and `null`
        otherwise. Decision rules:
          * `T` at/above the static type `B` -> every object IS-A `T`, so the
            cast always succeeds (const non-null).
          * sealed hierarchy (monomorphic, no vptr) -> the runtime class equals
            the declared type exactly, so a strict-descent target is const null.
          * virtual and `B` at/above `T` -> only the runtime class id (vtable
            field 0) can decide (runtime check).
          * unrelated virtual hierarchies -> const null.
        """
        t = self._infer_type(node.expr)
        base_t = (t or "").removesuffix("*").removesuffix("[]")
        obj_sym = (
            (self.current_scope or self.globals).lookup(base_t) if base_t else None
        )
        if not (obj_sym and obj_sym.kind == "class"):
            self.error(
                "`as` requires a class object/pointer on its left side",
                node.expr,
                note=f"got `{t}`; `x as T` re-types an object's runtime class, "
                "returning `T*` or null on failure",
            )
            node.inferred_type = "void"
            return "void"
        cls_sym = (self.current_scope or self.globals).lookup(node.type_expr)
        if cls_sym is None or cls_sym.kind != "class":
            self.error(f"`{node.type_expr}` is not a class", node)
            node.inferred_type = "void"
            return "void"
        obj_chain = self._class_chain(base_t)
        cls_chain = self._class_chain(node.type_expr)
        node.inferred_type = node.type_expr + "*"
        if node.type_expr in obj_chain:
            # T at/above B: every object of static type B IS-A T.
            node.meta = {"kind": "as_const", "value": True}
            return node.inferred_type
        # Root decides virtualness: the whole chain is sealed iff its root is.
        root_sym = (self.current_scope or self.globals).lookup(obj_chain[-1])
        root_node = root_sym.node if root_sym is not None else None
        if root_node is not None and getattr(root_node, "sealed", False):
            # Sealed = monomorphic, no vptr -> the runtime class is exactly the
            # declared one, so a strict-descent (or unrelated) target is null.
            node.meta = {"kind": "as_const", "value": False}
            return node.inferred_type
        if base_t in cls_chain:
            # Virtual object whose static type underlies T: the runtime class
            # id decides whether the object is a descendant-or-equal of T.
            node.meta = {"kind": "as_runtime", "cls": node.type_expr}
            return node.inferred_type
        node.meta = {"kind": "as_const", "value": False}
        return node.inferred_type

    def _visit_assign(self, node: Assign, scope: Scope | None = None):
        val_type = self._infer_type(node.value)
        if val_type == "void":
            self.error(
                "cannot assign the result of a void expression",
                node.value,
                code="E1002",
                note="`void` functions/expressions return nothing and cannot be "
                "used as values",
            )
        if isinstance(node.target, (Variable, str)):
            name = (
                node.target.name if isinstance(node.target, Variable) else node.target
            )
            if self._in_decorator and name == "result":
                if isinstance(node.target, Variable):
                    node.target.inferred_type = "dynamic"
                    node.target.dynamic = True
                return
            # ENHANCEMENT: Handle decorator special variables
            if self._in_decorator and name in ("args", "func_name", "skip"):
                if isinstance(node.target, Variable):
                    if name == "args":
                        node.target.inferred_type = (
                            "dynamic[]"  # Array of dynamic values
                        )
                    elif name == "func_name":
                        node.target.inferred_type = "str"
                    elif name == "skip":
                        node.target.inferred_type = "bool"
                return
            s = scope or self.current_scope
            existing = s.lookup_local(name)
            if existing is None:
                existing = s.lookup(name)
            if existing is None:
                existing = Symbol("variable", val_type, node)
                s.define(name, existing)
            elif existing.kind == "const":
                self.error(
                    f"cannot assign to constant `{name}`",
                    node,
                    note="constants are immutable once declared; "
                    "declare a variable with `{type} {name} = ...` if you need to reassign it",
                )
            elif existing.kind == "const_view":
                self.error(
                    f"cannot assign to constant-view parameter `{name}`",
                    node,
                    note="constant-view parameters are read-only inside the function; "
                    "copy to a local variable to modify the value",
                )
            elif existing.type == "dynamic":
                # Dynamically-typed variable: accepts values of any type.
                existing.dynamic = True
                existing.initialized = True
                node.dynamic = True
                if isinstance(node.target, Variable):
                    node.target.dynamic = True
            elif val_type == "dynamic":
                # Assigning a dynamically-typed value into a concrete variable:
                # the runtime kind is checked/coerced at run time.
                if existing.kind == "variable":
                    existing.initialized = True
            if (
                isinstance(node.value, FuncPtrRef)
                and val_type is not None
                and existing is not None
                and existing.kind == "variable"
                and isinstance(existing.type, str)
                and (existing.type.endswith("*") or is_fn_type(existing.type))
            ):
                # A `(*f)(args) -> ret` assignment upgrades a pointer-typed
                # variable (including the `*void`/`void*` sugar) into a real
                # function pointer in both semantic analysis and the LSP.
                existing.type = val_type
                decl = getattr(existing, "node", None)
                if (
                    isinstance(decl, VarDecl)
                    and isinstance(decl.var_type, str)
                    and decl.var_type.endswith("*")
                ):
                    # Upgrade the declaration's LLVM type too, so a bare
                    # `*void c` followed by `c = (*f)(...) -> ...` allocates a
                    # real function pointer rather than `void*`.
                    decl.var_type = val_type
                if isinstance(node.target, Variable):
                    node.target.inferred_type = val_type
            if (
                existing is not None
                and isinstance(existing.type, str)
                and is_fn_type(existing.type)
            ):
                self._check_fnptr_init(node.value, existing.type, node)
            if existing is not None and existing.type == "ubig":
                self._check_ubig_no_negative(node.value, node, "assignment")
            elif (
                val_type is not None
                and existing.type is not None
                and not is_fn_type(existing.type)
                and _array_family(val_type) != _array_family(existing.type)
            ):
                # Allow implicit conversion from int to int64/uint64
                # Allow implicit conversion between int64 and uint64
                # Allow int literal 0 as null for any pointer type
                # Allow float/double interchange (same LLVM type)
                # Allow str/char* interchange (same LLVM type)
                if existing.kind == "variable":
                    existing.initialized = True
                narrowing = {
                    ("int64", "int"),
                    ("uint64", "int"),
                    ("double", "float"),
                }
                valid_conversions = [
                    ("int", "int64"),
                    ("int", "uint64"),
                    ("int", "size_t"),
                    ("int64", "int"),
                    ("uint64", "int"),
                    ("int64", "uint64"),
                    ("uint64", "int64"),
                    ("int64", "size_t"),
                    ("uint64", "size_t"),
                    ("size_t", "int"),
                    ("size_t", "int64"),
                    ("size_t", "uint64"),
                    ("float", "double"),
                    ("double", "float"),
                    ("str", "char"),
                    ("char", "str"),
                    ("int", "big"),
                    ("int64", "big"),
                    ("uint64", "big"),
                    ("size_t", "big"),
                    ("big", "big"),
                    ("int", "ubig"),
                    ("int64", "ubig"),
                    ("uint64", "ubig"),
                    ("size_t", "ubig"),
                    ("big", "ubig"),
                    ("ubig", "ubig"),
                    ("ubig", "big"),
                ]
                ok = (
                    (val_type, existing.type) in valid_conversions
                    or int_coercible(val_type, existing.type)
                    or (
                        (val_type in ("big", "ubig") and existing.type in INT_TYPES)
                        or (existing.type in ("big", "ubig") and val_type in INT_TYPES)
                    )
                )
                ok = ok or (val_type == "int" and existing.type.endswith("*"))
                ok = ok or (
                    val_type == "str"
                    and (existing.type.endswith("*") or existing.type == "char")
                )
                ok = ok or (
                    existing.type == "str"
                    and (val_type.endswith("*") or val_type == "char")
                )
                if ok and (val_type, existing.type) in narrowing:
                    self._strict_error(
                        f"narrowing conversion from `{val_type}` to `{existing.type}` in assignment",
                        node,
                    )
                if ok and (val_type == "int" and existing.type.endswith("*")):
                    self._strict_warning(
                        f"implicit int-to-pointer conversion in assignment to `{existing.type}`",
                        node,
                        note="use 0 literal for null pointer",
                    )
                if not ok:
                    if (
                        existing.kind == "variable"
                        and existing.node is not None
                        and isinstance(existing.node, (VarDecl, Assign))
                    ):
                        existing.dynamic = True
                        existing.initialized = True
                        self._promoted_vars.add(self._promoted_key(name))
                        if existing.node is not None:
                            setattr(existing.node, "dynamic", True)
                    else:
                        self.error(
                            f"cannot assign `{val_type}` to variable `{name}` of type `{existing.type}`",
                            node,
                        )
            elif existing.kind == "variable":
                existing.initialized = True
            if _is_heap_alloc_expr(node.value):
                self._heap_names.add(name)
            else:
                self._heap_names.discard(name)
            if _is_gc_managed_expr(node.value):
                self._gc_new_names.add(name)
            else:
                self._gc_new_names.discard(name)
        elif isinstance(node.target, Attr):
            obj = node.target.obj
            if isinstance(obj, Variable) and obj.name == "super":
                self.error("cannot assign through `super`", node.target)
                return
            if isinstance(obj, Variable):
                s = scope or self.current_scope
                obj_sym = s.lookup_local(obj.name)
                if obj_sym is None:
                    obj_sym = s.lookup(obj.name)
                if obj_sym is not None and obj_sym.kind == "variable":
                    obj_sym.initialized = True
            obj_t = self._infer_type(node.target.obj)
            if obj_t:
                lookup_t = obj_t.removesuffix("*")
                prop = self._find_class_property(obj_t, node.target.name)
                if prop is not None:
                    pdef = prop[1]
                    if pdef.set is None:
                        self.error(
                            f"property `{node.target.name}` is read-only",
                            node.target,
                        )
                        return
                    set_type = getattr(pdef, "_ptype", None)
                    if not _coerce_assign_ok(val_type, set_type):
                        self.error(
                            f"cannot assign `{val_type}` to property "
                            f"`{node.target.name}` of type `{set_type}`",
                            node.target,
                        )
                        return
                    node.target.meta = {
                        "kind": "prop_set",
                        "cls": prop[0],
                        "prop": node.target.name,
                    }
                    return
                struct_sym = (
                    scope.lookup(lookup_t)
                    if scope
                    else self.current_scope.lookup(lookup_t)
                )
                if struct_sym and struct_sym.kind == "struct" and struct_sym.node:
                    for field in struct_sym.node.fields:
                        if field.name == node.target.name and is_fn_type(
                            field.type_expr
                        ):
                            self._check_fnptr_init(node.value, field.type_expr, node)
                            break
                        field_t = field.type_expr
                        if getattr(field, "array_size", None):
                            field_t = field_t + "*"
                        if (
                            field.name == node.target.name
                            and val_type is not None
                            and field_t != val_type
                        ):
                            ok = val_type == "int" and field_t.endswith("*")
                            ok = ok or (
                                val_type == "void*" and field_t.endswith("*")
                            )
                            ok = ok or (
                                field_t == "void*" and val_type.endswith("*")
                            )
                            ok = ok or (
                                val_type == "str"
                                and (
                                    field_t.endswith("*")
                                    or field_t == "char"
                                )
                            )
                            ok = ok or (
                                field_t == "str"
                                and (val_type.endswith("*") or val_type == "char")
                            )
                            ok = (
                                ok
                                or int_coercible(val_type, field_t)
                                or (val_type, field_t)
                                in (
                                    ("int", "int64"),
                                    ("int", "uint64"),
                                    ("int", "size_t"),
                                    ("int64", "uint64"),
                                    ("int64", "size_t"),
                                    ("uint64", "int64"),
                                    ("uint64", "size_t"),
                                    ("size_t", "int"),
                                    ("size_t", "int64"),
                                    ("size_t", "uint64"),
                                    ("float", "double"),
                                    ("double", "float"),
                                    ("str", "char"),
                                    ("char", "str"),
                                    # Narrow unsigned words (the widths the ABI
                                    # structs expose, e.g. ScorpionLibInfo).
                                    ("int", "uint8"),
                                    ("int", "uint16"),
                                    ("int", "uint32"),
                                    ("uint8", "int"),
                                    ("uint16", "int"),
                                    ("uint32", "int"),
                                    ("uint8", "uint16"),
                                    ("uint8", "uint32"),
                                    ("uint16", "uint32"),
                                    ("uint32", "uint16"),
                                    ("uint16", "int64"),
                                    ("uint32", "int64"),
                                    ("uint16", "uint64"),
                                    ("uint32", "uint64"),
                                )
                            )
                            if not ok:
                                self.error(
                                    f"cannot assign `{val_type}` to field `{node.target.name}` of type `{field_t}`",
                                    node,
                                )
                            break
        else:
            self._infer_type(node.target)

    def _visit_vardecl(self, node: VarDecl, scope: Scope | None = None):
        val_type = self._resolve_type_alias(node.var_type)
        if val_type == "auto" and node.init is None:
            # `auto` with no initializer has nothing to infer from.
            self.error(
                f"cannot infer the type of `{node.name}`: `auto` needs an initializer",
                node,
                code="E0001",
                note=f"write `auto {node.name} = <value>` or declare an explicit type",
            )
            val_type = "int"
        node.var_type = val_type
        if val_type:
            self._check_generic_type(val_type)
        # An explicit `dynamic T` is a runtime-typed slot from its declaration
        # onward, even when it has no initializer.  Marking the declaration
        # here (rather than only in the initializer branch below) lets the
        # top-level global hoist allocate a module-level DynValue slot before
        # any function body reads or writes it.
        if val_type == "dynamic":
            node.dynamic = True
        s = scope or self.current_scope
        existing = s.lookup_local(node.name)
        if existing and existing.kind not in ("variable", "const"):
            self.error(
                f"redeclaration of `{node.name}`",
                node,
                note="another symbol with this name already exists in this scope",
            )
        if node.init is None and val_type:
            # A bare fixed-size array declaration `int[5] x` allocates the array
            # like `x = new int[5]`; the fixed size is a type property, not a
            # runtime shape (unlike `T[]` which gets a value via `new`).
            m = _FIXED_ARRAY_RE.match(val_type)
            if m is not None:
                node.init = NewExpr(m.group(1), Number(m.group(2)), token=node._token)
        if node.is_const and node.init is None:
            self.error(
                f"constant `{node.name}` requires an initializer",
                node,
                note=f"declare it as `{node.var_type} ({node.name}) = <value>`",
            )
        if node.init is not None:
            init_type = self._infer_type(node.init)
            if is_fn_type(val_type):
                self._check_fnptr_init(node.init, val_type, node)
            if isinstance(node.init, FuncPtrRef) and init_type is not None:
                # `*void c = (*a)(args) -> ret` (or `void* c = ...`) uses a
                # pointer spelling only as declaration sugar. The variable is a
                # real function pointer of the signature's LLVM type, and the
                # LSP/semantic symbol tracks it as such.
                if val_type == "auto" or val_type.endswith("*"):
                    val_type = init_type
                    node.var_type = init_type
            if val_type == "auto":
                # `auto x = <value>` infers the declared type from the value.
                val_type = self._infer_auto_type(
                    init_type, node, f"variable `{node.name}`"
                )
                node.var_type = val_type
                if val_type:
                    self._check_generic_type(val_type)
            if val_type == "ubig":
                self._check_ubig_no_negative(node.init, node, "declaration")
            if val_type == "dynamic":
                # Dynamically-typed variable: accepts any initializer type.
                node.dynamic = True
            elif init_type == "dynamic":
                # Dynamically-typed initializer coerced to the declared type at run time.
                pass
            elif (
                init_type is not None
                and val_type is not None
                and not is_fn_type(val_type)
                and _array_family(init_type) != _array_family(val_type)
            ):
                # Allow implicit conversion from int to int64/uint64
                # Allow implicit conversion between int64 and uint64
                # Allow int literal 0 as null for any pointer type
                # Allow float/double interchange
                # Allow str/char* interchange
                # Allow char to int (widening)
                narrowing = {
                    ("int64", "int"),
                    ("uint64", "int"),
                    ("double", "float"),
                }
                valid_conversions = [
                    ("int", "int64"),
                    ("int", "uint64"),
                    ("int", "size_t"),
                    ("int64", "int"),
                    ("uint64", "int"),
                    ("int64", "uint64"),
                    ("uint64", "int64"),
                    ("int64", "size_t"),
                    ("uint64", "size_t"),
                    ("size_t", "int"),
                    ("size_t", "int64"),
                    ("size_t", "uint64"),
                    ("float", "double"),
                    ("double", "float"),
                    ("str", "char"),
                    ("char", "str"),
                    ("char", "int"),
                    ("int", "char"),
                    ("char", "int64"),
                    ("int64", "char"),
                    ("char", "uint64"),
                    ("uint64", "char"),
                    ("char", "size_t"),
                    ("size_t", "char"),
                    ("char", "uint8"),
                    ("uint8", "char"),
                    ("char", "float"),
                    ("float", "char"),
                    ("char", "double"),
                    ("double", "char"),
                    ("int", "big"),
                    ("int64", "big"),
                    ("uint64", "big"),
                    ("size_t", "big"),
                    ("big", "big"),
                    ("int", "ubig"),
                    ("int64", "ubig"),
                    ("uint64", "ubig"),
                    ("size_t", "ubig"),
                    ("big", "ubig"),
                    ("ubig", "ubig"),
                    ("ubig", "big"),
                    # Pointer-width integers (all i64 on cpyte targets) accept
                    # int/int64/uint64 initializers, exactly like size_t above.
                    # NOTE: this table is duplicated in _coerce_assign_ok and
                    # friends -- keep every copy in sync when adding a type.
                    ("int", "ssize_t"),
                    ("int", "ptrdiff_t"),
                    ("int", "intptr_t"),
                    ("int", "uintptr_t"),
                    ("int64", "ssize_t"),
                    ("int64", "ptrdiff_t"),
                    ("int64", "intptr_t"),
                    ("int64", "uintptr_t"),
                    ("uint64", "ssize_t"),
                    ("uint64", "ptrdiff_t"),
                    ("uint64", "intptr_t"),
                    ("uint64", "uintptr_t"),
                    ("ssize_t", "int"),
                    ("ssize_t", "int64"),
                    ("ssize_t", "uint64"),
                    ("ptrdiff_t", "int"),
                    ("ptrdiff_t", "int64"),
                    ("ptrdiff_t", "ssize_t"),
                    ("intptr_t", "int"),
                    ("intptr_t", "int64"),
                    ("intptr_t", "ssize_t"),
                    ("uintptr_t", "int"),
                    ("uintptr_t", "int64"),
                    ("uintptr_t", "uint64"),
                    ("uintptr_t", "size_t"),
                    # Narrow unsigned words (also valid declaration targets, not
                    # only ABI struct fields). Listed in both directions because
                    # this table is keyed (value type, declared type).
                    *[
                        (a, b)
                        for a in (
                            "int",
                            "int64",
                            "uint64",
                            "size_t",
                            "uint8",
                            "uint16",
                            "uint32",
                        )
                        for b in ("uint8", "uint16", "uint32")
                    ],
                    *[
                        (a, b)
                        for a in ("uint8", "uint16", "uint32")
                        for b in ("int", "int64", "uint64", "size_t")
                    ],
                    ("uint8", "uint8"),
                    ("uint16", "uint16"),
                    ("uint32", "uint32"),
                ]
                ok = (
                    (init_type, val_type) in valid_conversions
                    or int_coercible(init_type, val_type)
                    or (
                        (init_type in ("big", "ubig") and val_type in INT_TYPES)
                        or (val_type in ("big", "ubig") and init_type in INT_TYPES)
                    )
                )
                ok = ok or (init_type == "int" and val_type.endswith("*"))
                ok = ok or (
                    init_type == "str"
                    and (val_type.endswith("*") or val_type == "char")
                )
                ok = ok or (
                    val_type == "str"
                    and (init_type.endswith("*") or init_type == "char")
                )
                if init_type == "void":
                    self.error(
                        "cannot initialize a variable with the result of a void expression",
                        node,
                        code="E1002",
                        note="`void` functions/expressions return nothing and cannot "
                        "be used as values",
                    )
                if ok and (init_type, val_type) in narrowing:
                    self._strict_error(
                        f"narrowing conversion from `{init_type}` to `{val_type}` in variable declaration",
                        node,
                    )
                if ok and (init_type == "int" and val_type.endswith("*")):
                    self._strict_warning(
                        f"implicit int-to-pointer conversion in declaration of `{val_type}`",
                        node,
                        note="use 0 literal for null pointer",
                    )
                if not ok and init_type != "void":
                    self.error(
                        f"cannot initialize `{val_type}` variable with value of type `{init_type}`",
                        node,
                    )
        kind = "const" if node.is_const else "variable"
        is_global = s is self.globals
        sym = Symbol(
            kind, val_type, node, initialized=(node.init is not None or is_global)
        )
        if val_type == "dynamic":
            sym.dynamic = True
        s.define(node.name, sym)
        if _is_heap_alloc_expr(node.init):
            self._heap_names.add(node.name)
        else:
            self._heap_names.discard(node.name)
        if _is_gc_managed_expr(node.init):
            self._gc_new_names.add(node.name)
        else:
            self._gc_new_names.discard(node.name)

    def _visit_del(self, node: DelStmt, scope: Scope | None = None):
        """`del <target>` — unbind a variable or clear an addressable slot.

        Classification (mirrors the ownership checker's view of heap):
          * dynamic symbol            -> "dynamic": runtime DYN_NONE mark
          * static heap pointer (new/malloc) -> "heap":  emit free()
          * any other declared symbol -> "static": drop from compiler scope
          * Index/Attr/Deref targets  -> "slot":   clear the addressed slot
        The name is then removed from the scope chain so later uses are
        compile errors (Python-style `del`).
        """
        target = node.target
        if isinstance(target, Variable):
            name = target.name
            s = scope or self.current_scope
            sym = s.lookup(name)
            if sym is None:
                self.error(
                    f"use of undeclared identifier `{name}`",
                    target,
                    note="`del` can only remove a variable that exists in scope",
                )
                return
            if sym.kind == "const":
                self.error(
                    f"cannot delete constant `{name}`",
                    target,
                    note="constants are immutable once declared; "
                    "only variables can be deleted",
                )
                return
            if sym.dynamic or sym.type == "dynamic":
                node.del_kind = "dynamic"
            elif sym.type and sym.type.endswith("*") and name in self._heap_names:
                if self.no_gc or name not in self._gc_new_names:
                    node.del_kind = "heap"
                else:
                    # GC-managed `new` allocation: the collector owns the block
                    # (a manual free() of a gc_malloc interior pointer would
                    # abort), so `del` only unbinds the name.
                    node.del_kind = "static"
            else:
                node.del_kind = "static"
            # Unbind from the whole scope chain (the nearest scope that binds
            # it, then every enclosing scope) so later uses fail loudly.
            cur: Scope | None = s
            while cur is not None:
                cur.undefine(name)
                cur = cur.parent
            self._heap_names.discard(name)
            self._gc_new_names.discard(name)
        elif isinstance(target, (Index, Attr, Deref)):
            self._infer_type(target)
            node.del_kind = "slot"
        else:
            self.error(
                "`del` requires a variable or an addressable slot",
                node,
                note="supported targets: `del name`, `del arr[i]`, "
                "`del obj.field`, `del *ptr`",
            )

    def _visit_break(self, node: Break):
        if self._loop_depth == 0:
            self.error("break outside loop", node)

    def _visit_continue(self, node: Continue):
        if self._loop_depth == 0:
            self.error("continue outside loop", node)

    def _visit_assert(self, node: Assert):
        self._infer_type(node.cond)
        if node.message is not None:
            self._infer_type(node.message)

    def _visit_switch(self, node: Switch, scope: Scope | None = None):
        val_t = self._infer_type(node.value)
        for val, body in node.cases:
            if val is not None:
                case_t = self._infer_type(val)
                if val_t == "str" and case_t != "str":
                    self.error(
                        "case value must be a string when switching on a string",
                        val,
                        note="string switch cases are shell-style glob patterns "
                        '(e.g. `a-*` matches any string starting with "a-")',
                    )
            for stmt in body:
                self._visit(stmt, scope)

    def _visit_print(self, node: Print):
        for expr in node.value:
            t = self._infer_type(expr)
            if t == "void":
                self.error(
                    "cannot print a void expression",
                    expr,
                    code="E1002",
                    note="`void` functions/expressions return nothing to print",
                )

    @staticmethod
    def _base_of_t(t):
        """Strip pointer/array suffixes from a static type string."""
        if not t:
            return ""
        return str(t).removesuffix("*").removesuffix("[]")

    def _find_class_dunder(self, type_expr, dunder: str):
        """Walk the base chain of the class named by `type_expr` looking for a
        method named `dunder`. Returns the FuncDef node or None if the type is
        not a class or has no such method."""
        if not dunder:
            return None
        base = self._base_of_t(type_expr)
        if not base:
            return None
        sym = self.current_scope.lookup(base)
        if sym is None:
            sym = self.globals.lookup(base)
        cnode = sym.node if sym is not None and sym.kind == "class" else None
        seen = set()
        while cnode is not None:
            if cnode.name in seen:
                break
            seen.add(cnode.name)
            for m in cnode.methods:
                if m.name == dunder:
                    return m
            if cnode.base:
                bsym = self.current_scope.lookup(cnode.base)
                if bsym is None:
                    bsym = self.globals.lookup(cnode.base)
                cnode = (
                    bsym.node
                    if bsym is not None
                    and isinstance(bsym.node, (ClassDef, ProtocolDef))
                    else None
                )
            else:
                cnode = None
        return None

    def _class_node(self, type_expr):
        """Resolve a static type string to its ClassDef node (or None)."""
        base = self._base_of_t(type_expr)
        if not base:
            return None
        sym = self.current_scope.lookup(base)
        if sym is None:
            sym = self.globals.lookup(base)
        if (
            sym is not None
            and sym.kind == "class"
            and isinstance(sym.node, (ClassDef, ProtocolDef))
        ):
            return sym.node
        return None

    def _find_class_property(self, type_expr, name):
        """Walk the base chain (child-first) looking for a property named `name`.
        Returns `(defining_class_name, PropertyDef)` or None."""
        if not name:
            return None
        cnode = self._class_node(type_expr)
        seen = set()
        while cnode is not None:
            if cnode.name in seen:
                break
            seen.add(cnode.name)
            for p in getattr(cnode, "properties", None) or ():
                if p.name == name:
                    return (cnode.name, p)
            if cnode.base:
                cnode = self._class_node(cnode.base)
            else:
                cnode = None
        return None

    def _find_base_method(self, cls_node, mname):
        """Walk the base chain (exclusive of `cls_node`) for a method named
        `mname`, returning `(FuncDef, defining_ClassDef)` or (None, None)."""
        if cls_node is None or not mname:
            return None, None
        seen = set()
        cnode = cls_node
        while cnode is not None:
            if cnode.name in seen:
                break
            seen.add(cnode.name)
            if cnode.base:
                cnode = self._class_node(cnode.base)
            else:
                cnode = None
            if cnode is None:
                break
            for m in cnode.methods:
                if m.name == mname:
                    return m, cnode
        return None, None

    def _dunder_arity_ok(self, m, expected_extra: int) -> bool:
        """Validate a dunder method's parameter count (`expected_extra` is the
        number of non-`this` parameters, e.g. 0 for __len__/__str__)."""
        extras = [p for p in m.params if p != "this"]
        if len(extras) != expected_extra:
            self.error(
                f"method `{m.name}` must take exactly {expected_extra} "
                f"argument(s) (besides the receiver), found {len(extras)}",
                m,
            )
            return False
        return True

    def _collect_class_fields(self, cnode):
        """Base-first flattened field list for a class, including inherited
        fields (Attr resolution needs the same layout the codegen uses)."""
        if cnode is None or not isinstance(cnode, (ClassDef, ProtocolDef)):
            return []
        chain = []
        seen = set()
        cur = cnode
        while cur is not None:
            chain.append(cur)
            if cur.name in seen:
                break
            seen.add(cur.name)
            if cur.base:
                bsym = self.current_scope.lookup(cur.base)
                if bsym is None:
                    bsym = self.globals.lookup(cur.base)
                cur = (
                    bsym.node
                    if bsym is not None
                    and isinstance(bsym.node, (ClassDef, ProtocolDef))
                    else None
                )
            else:
                cur = None
        out = []
        for c in reversed(chain):
            for f in c.fields:
                out.append(f)
        return out

    def _visit_class(self, node: ClassDef, scope: Scope | None = None):
        s = scope or self.globals
        is_proto = getattr(node, "is_protocol", False) or type(node).__name__ in (
            "ProtocolDef",
            "InterfaceDef",
        )
        class_sym = Symbol("protocol" if is_proto else "class", node.name, node)
        s.define(node.name, class_sym)
        class_scope = Scope(s)

        # Resolve base class
        base_sym = None
        if node.base:
            base_sym = s.lookup(node.base)
            if base_sym is None or base_sym.kind != "class":
                self.error(f"base class `{node.base}` not found", node)
            elif base_sym.node and isinstance(base_sym.node, ClassDef):
                base_node = base_sym.node
                # sealed-class rules: a non-sealed class cannot extend a sealed
                # base, and a sealed class cannot extend a virtual base.
                if base_node.sealed and not node.sealed:
                    self.error(
                        f"class `{node.name}` cannot inherit from sealed class `{node.base}`",
                        node,
                    )
                elif node.sealed and not base_node.sealed:
                    self.error(
                        f"sealed class `{node.name}` cannot inherit from virtual class `{node.base}`",
                        node,
                    )
                # Copy base class fields (for memory layout)
                for f in base_sym.node.fields:
                    class_scope.define(f.name, Symbol("field", f.type_expr, f))
                # Copy base class methods
                for m in base_sym.node.methods:
                    existing = class_scope.lookup_local(m.name)
                    if not existing:
                        sym = Symbol(m.visibility or "public", m.rettype or "void", m)
                        class_scope.define(m.name, sym)

        # Register fields in class scope
        for f in node.fields:
            if f.type_expr == "auto":
                self.error(
                    f"cannot infer the type of field `{f.name}`: "
                    f"class fields have no initializer to infer from",
                    f,
                    code="E0001",
                    note="declare an explicit field type",
                )
                f.type_expr = "int"
            existing = class_scope.lookup_local(f.name)
            if existing:
                class_scope.undefine(f.name)
            f.type_expr = self._resolve_type_alias(f.type_expr, None, f)
            class_scope.define(f.name, Symbol("field", f.type_expr, f))

        # Validate property definitions (name clashes, accessor arity) and
        # derive each property's value type from its getter's return type.
        for p in getattr(node, "properties", None) or ():
            if class_scope.lookup_local(p.name) is not None:
                self.error(
                    f"property `{p.name}` clashes with an existing field or method",
                    p,
                )
                continue

        # Dataclass synthesis: append auto-generated `__init__`/`__eq__`/`__str__`
        # FuncDefs to node.methods so they flow through EVERY existing mechanism
        # (ctor resolution, vtable slots, dunder dispatch, inherited wrappers).
        # Each is synthesized only when the user did not define it themselves.
        if getattr(node, "dataclass", False):
            self._synth_dataclass_methods(node, class_scope)

        # Visit methods (second pass: analyze bodies, which registers signatures)
        old_class = self.current_class
        self.current_class = node
        base_methods = {}
        if base_sym is not None and isinstance(base_sym.node, ClassDef):
            base_methods = {m.name: m for m in base_sym.node.methods}
        for m in node.methods:
            # Overriding methods must keep the base signature (the vtable slot
            # type is fixed by the base class so no per-object thunk is needed).
            # `__init__` is exempt: constructors are resolved up the chain by
            # `new` and each class may take its own argument list.
            bm = base_methods.get(m.name)
            if bm is not None:
                # Drop the base-copied method symbol so `_visit_funcdef` below
                # can define the override without tripping the redefinition check.
                held = class_scope.lookup_local(m.name)
                if held is not None:
                    class_scope.undefine(m.name)

            # Inject 'this' parameter implicitly
            m.params = {"this": node.name + "*", **m.params}
            self._visit_funcdef(m, class_scope)

            # Signature check runs AFTER the body is visited so that an `auto`
            # return type has been resolved to its concrete type (an explicit
            # rettype is unchanged). Synthesized dataclass dunders are exempt:
            # their signatures are regenerated per class on purpose.
            if bm is not None and m.name != "__init__":
                is_synth = (getattr(m, "meta", None) or {}).get("kind") == "synth"

                def _sig(f):
                    return (
                        tuple(
                            sorted((k, v) for k, v in f.params.items() if k != "this")
                        ),
                        f.rettype,
                    )

                if not is_synth and _sig(m) != _sig(bm):
                    self.error(
                        f"method `{m.name}` overrides a base method with a "
                        "different signature (parameters/return type must match)",
                        m,
                    )
        # Property accessors: visiting the getter first lets the property's
        # value type (from its return) feed the setter's `value` parameter.
        for p in getattr(node, "properties", None) or ():
            self._visit_property(p, node, class_scope)
        self.current_class = old_class

    def _synth_dataclass_methods(self, node: ClassDef, class_scope: Scope):
        """Append auto-generated `__init__`/`__eq__`/`__str__` FuncDefs for a
        `dataclass` class. Synthesis is Python-dataclass faithful: the
        flattened base-first field list feeds one `__init__(f1, f2, ...)` that
        assigns `this.f = f`, a field-wise `__eq__(other)` (combined with
        `and`), and a `__str__` rendering `Name(f1=.., f2=..)`. Each dunder is
        only emitted when the user did not define it themselves, and each is
        marked `meta={"kind":"synth"}` so the override-signature check skips it
        (regenerated per-class signatures legitimately differ from the base's).
        Rather than tying the wrappers to the base-chain by type, the synthesized
        method is merely appended to `node.methods`: everything downstream (ctor
        resolution, vtable slots, dunder dispatch, inherited wrappers) picks it
        up exactly as if the user had written it."""
        have = {m.name for m in node.methods}
        t = node._token
        fields = self._collect_class_fields(node)

        def append(m: FuncDef):
            m.meta = {"kind": "synth"}
            node.methods.append(m)

        if "__init__" not in have and fields:
            params = {f.name: f.type_expr for f in fields}
            body = [
                Assign(
                    Attr(Variable("this", t), f.name, t),
                    Variable(f.name, t),
                    t,
                )
                for f in fields
            ]
            append(FuncDef("__init__", params, body, "void", token=t))

        if "__eq__" not in have:
            expr = None
            this = Variable("this", t)
            other = Variable("other", t)
            for f in fields:
                cmp = BinOp(
                    Attr(this, f.name, t),
                    TokenType.EQ_EQ,
                    Attr(other, f.name, t),
                    t,
                )
                expr = cmp if expr is None else BinOp(expr, TokenType.AND, cmp, t)
            if expr is None:
                expr = Number("1", t, is_bool=True)
            append(
                FuncDef(
                    "__eq__", {"other": node.name}, [Return(expr, t)], "bool", token=t
                )
            )

        if "__str__" not in have:
            parts = [String(f"{node.name}(", t)]
            for i, f in enumerate(fields):
                if i:
                    parts.append(String(", ", t))
                parts.append(String(f"{f.name}=", t))
                parts.append(
                    Call(
                        Variable("str", t),
                        [Attr(Variable("this", t), f.name, t)],
                        t,
                    )
                )
            parts.append(String(")", t))
            expr = parts[0]
            for p in parts[1:]:
                expr = BinOp(expr, TokenType.PLUS, p, t)
            append(FuncDef("__str__", {}, [Return(expr, t)], "str", token=t))

    def _visit_property(self, p, cnode: ClassDef, class_scope: Scope):
        """Analyze a property's `get`/`set` accessor bodies and stamp the
        property's value type (used for reads and the setter's parameter)."""
        getf = p.get
        getf.name = f"{p.name}.get"
        acc_scope = Scope(class_scope)
        getf.params = {"this": cnode.name + "*"}
        self._visit_funcdef(getf, acc_scope)
        ptype = None
        if getf.rettype and getf.rettype != "auto":
            ptype = getf.rettype
        if ptype is None:
            for s in reversed(getf.body):
                if isinstance(s, Return) and getattr(s.value, "inferred_type", None):
                    ptype = s.value.inferred_type
                    break
        p._ptype = ptype or "void"
        getf.rettype = p._ptype
        if p.set is not None:
            setf = p.set
            setf.name = f"{p.name}.set"
            setf.params = {"this": cnode.name + "*", "value": p._ptype}
            setf.rettype = "void"
            self._visit_funcdef(setf, Scope(class_scope))

    def _check_class_constructor(self, node: NewExpr):
        """Resolve `__init__` for `new X(args)` and validate the argument list."""
        cls = node.type_expr.split("<")[0]
        sym = self.current_scope.lookup(cls)
        if sym is None:
            sym = self.globals.lookup(cls)
        ctor = None
        cnode = sym.node if sym is not None and sym.kind == "class" else None
        while cnode is not None:
            for m in cnode.methods:
                if m.name == "__init__":
                    ctor = m
                    break
            if ctor is not None:
                break
            if cnode.base:
                bsym = (self.current_scope or self.globals).lookup(cnode.base)
                cnode = (
                    bsym.node
                    if bsym is not None
                    and isinstance(bsym.node, (ClassDef, ProtocolDef))
                    else None
                )
            else:
                cnode = None
        if ctor is None:
            # `new X` / `new X()` on a constructor-less class is a bare
            # allocation (Python's implicit object.__init__); only non-empty
            # argument lists require a real __init__.
            if node.args:
                self.error(
                    f"class `{cls}` cannot be constructed with arguments: no `__init__` method defined",
                    node,
                )
            return
        for arg in node.args:
            self._infer_type(arg)
        params = {k: v for k, v in ctor.params.items() if k != "this"}
        if len(node.args) != len(params):
            self.error(
                f"constructor `{cls}.__init__` expects {len(params)} argument(s), "
                f"got {len(node.args)}",
                node,
            )

    def _visit_try(self, node: Try, scope: Scope | None = None):
        for stmt in node.body:
            self._visit(stmt, scope)
        for handler in node.handlers:
            if handler.type_name:
                handler_sym = self.current_scope.lookup(handler.type_name)
                if handler_sym is None:
                    self.error(
                        f"undefined exception type `{handler.type_name}`", handler
                    )
            for stmt in handler.body:
                self._visit(stmt, scope)

    def _visit_raise(self, node: Raise):
        sym = self.current_scope.lookup(node.exc_type)
        if sym is None:
            self.error(f"undefined exception class `{node.exc_type}`", node)
        self._infer_type(node.message)

    def _visit_struct(self, node: StructDef, scope: Scope | None = None):
        s = scope or self.globals
        existing = s.lookup_local(node.name)
        if existing and node.name not in self._forward_names:
            self.error(f"redefinition of struct `{node.name}`", node)
            return
        if existing:
            self._forward_names.discard(node.name)
        s.define(node.name, Symbol("struct", None, node))
        struct_scope = Scope(s)
        for param in node.generic_params:
            struct_scope.define(param, Symbol("type_param", None, node))
        for field in node.fields:
            if field.type_expr == "auto":
                self.error(
                    f"cannot infer the type of field `{field.name}`: "
                    f"struct fields have no initializer to infer from",
                    field,
                    code="E0001",
                    note="declare an explicit field type",
                )
                field.type_expr = "int"
            field.type_expr = self._resolve_type_alias(field.type_expr, None, field)
            struct_scope.define(field.name, Symbol("field", field.type_expr, node))

    def _visit_enum(self, node: EnumDef, scope: Scope | None = None):
        s = scope or self.globals
        existing = s.lookup_local(node.name)
        if existing and node.name not in self._forward_names:
            self.error(f"redefinition of enum `{node.name}`", node)
            return
        if existing:
            self._forward_names.discard(node.name)
        s.define(node.name, Symbol("enum", None, node))
        prev_ctx = self._enum_context_name
        self._enum_context_name = node.name
        next_val = 0
        try:
            for member in node.members:
                if member["value"] is not None:
                    self._infer_type(member["value"])
                    val = self._eval_const_expr(member["value"], s)
                    member["_const_value"] = val
                    if isinstance(val, int):
                        next_val = val + 1
                else:
                    member["_const_value"] = next_val
                    member["_auto_index"] = next_val
                    next_val += 1
                sym = Symbol("enum_member", node.name, node)
                sym.const_value = member["_const_value"]
                s.define(f"{node.name}.{member['name']}", sym)
        finally:
            self._enum_context_name = prev_ctx

    def _check_generic_type(self, type_str: str):
        """If type_str is a generic instantiation like 'Pair<int, string>',
        record that the base struct needs monomorphization."""
        if not type_str or "<" not in type_str:
            return
        idx = type_str.index("<")
        base_name = type_str[:idx]
        struct_sym = self.globals.lookup(base_name)
        if (
            struct_sym
            and struct_sym.kind == "struct"
            and isinstance(struct_sym.node, StructDef)
        ):
            if struct_sym.node.generic_params:
                args_str = type_str[idx + 1 : -1]  # strip < and >
                # Split on commas (respecting nested generics)
                args = []
                depth = 0
                current = ""
                for ch in args_str:
                    if ch == "<":
                        depth += 1
                        current += ch
                    elif ch == ">":
                        depth -= 1
                        current += ch
                    elif ch == "," and depth == 0:
                        args.append(current.strip())
                        current = ""
                    else:
                        current += ch
                if current.strip():
                    args.append(current.strip())
                args_tuple = tuple(args)
                if base_name not in self._generic_instantiations:
                    self._generic_instantiations[base_name] = []
                if args_tuple not in self._generic_instantiations[base_name]:
                    self._generic_instantiations[base_name].append(args_tuple)

    def _visit_type_alias(self, node: TypeAlias, scope: Scope | None = None):
        s = scope or self.globals
        existing = s.lookup_local(node.name)
        if existing and node.name not in self._forward_names:
            self.error(f"redefinition of type alias `{node.name}`", node)
            return
        if existing:
            self._forward_names.discard(node.name)
        resolved = self._check_type_alias_target(node.target_type, node)
        if resolved is None:
            return
        node.target_type = resolved
        s.define(node.name, Symbol("type_alias", resolved, node))

    def _eval_const_expr(self, node, scope: Scope | None = None):
        """Fold a constant expression to a Python int/float/str.

        Supports numeric literals (decimal/hex/float), unary -/+/~/not,
        arithmetic/bitwise/logical binary operators, references to previously
        defined enum members (bare or qualified) and const variables.
        """
        scope = scope or self.current_scope
        if isinstance(node, Number):
            if node.inferred_type == "float":
                return float(node.value)
            try:
                return int(node.value, 0)
            except (ValueError, TypeError):
                try:
                    return int(node.value)
                except (ValueError, TypeError):
                    return node.value
        if isinstance(node, UnaryOp):
            val = self._eval_const_expr(node.operand, scope)
            if val is None:
                return None
            try:
                if node.op.name == "MINUS":
                    return -val
                if node.op.name == "PLUS":
                    return +val
                if node.op.name == "TILDE":
                    return ~val
                if node.op.name == "NOT":
                    return not val
            except TypeError:
                return None
            return None
        if isinstance(node, BinOp):
            left = self._eval_const_expr(node.left, scope)
            right = self._eval_const_expr(node.right, scope)
            if left is None or right is None:
                return None
            try:
                match node.op.name:
                    case "PLUS":
                        return left + right
                    case "MINUS":
                        return left - right
                    case "STAR":
                        return left * right
                    case "SLASH" | "SLASH_SLASH":
                        return left // right
                    case "PERCENT":
                        return left % right
                    case "POW":
                        return left**right
                    case "SHL":
                        return left << right
                    case "SHR":
                        return left >> right
                    case "AMPERSAND":
                        return left & right
                    case "PIPE":
                        return left | right
                    case "CARET":
                        return left ^ right
                    case "AND":
                        return left and right
                    case "OR":
                        return left or right
            except (ZeroDivisionError, TypeError):
                return None
            return None
        if isinstance(node, Variable):
            if node.const_value is not None:
                return node.const_value
            sym = scope.lookup(node.name)
            if sym is None and self._enum_context_name:
                sym = scope.lookup(f"{self._enum_context_name}.{node.name}")
            if sym is not None and sym.kind == "enum_member":
                return sym.const_value
            if sym is not None and sym.kind == "const" and sym.node is not None:
                init = getattr(sym.node, "init", None)
                if init is not None:
                    return self._eval_const_expr(init, scope)
            if sym is not None and sym.const_value is not None:
                return sym.const_value
            return None
        if isinstance(node, Attr):
            if getattr(node, "_enum_member_value", None) is not None:
                return node._enum_member_value
            if isinstance(node.obj, Variable):
                member_sym = scope.lookup(f"{node.obj.name}.{node.name}")
                if member_sym is not None and member_sym.kind == "enum_member":
                    return member_sym.const_value
            return None
        if isinstance(node, String):
            return node.value
        return None

    def _visit_while(self, node, scope: Scope | None = None):
        if isinstance(node, While):
            self._infer_type(node.cond)
            old_locals = self.locals
            loop_scope = Scope(scope or self.current_scope)
            self.locals = loop_scope
            self._loop_depth += 1
            for stmt in node.body:
                self._visit(stmt, loop_scope)
            self._loop_depth -= 1
            self.locals = old_locals
        elif isinstance(node, dict):
            cond = node.get("cond")
            if cond is not None:
                self._infer_type(cond)
            old_locals = self.locals
            loop_scope = Scope(scope or self.current_scope)
            self.locals = loop_scope
            self._loop_depth += 1
            for stmt in node.get("body", []):
                self._visit(stmt, loop_scope)
            self._loop_depth -= 1
            self.locals = old_locals

    def _visit_for(self, node: dict, scope: Scope | None = None):
        s = scope or self.current_scope
        loop_scope = Scope(s)
        iterable = node.get("iter")
        iter_t = self._infer_type(iterable) if iterable is not None else None
        if iter_t is not None and _array_back(iter_t) is not None:
            # `T[]` and `T[N]` both iterate their element type; normalize the
            # stored iterable type to `T[]` so codegen dispatches uniformly.
            var_t = _array_back(iter_t)
            iter_t = var_t + "[]"
            if var_t == "void":
                self.error(
                    "cannot iterate a void array",
                    node,
                    note="array element type `void` has no values",
                )
                var_t = "char"
        elif iter_t == "dynamic":
            # Runtime-typed iterable: assume a dynamic list at run time.
            var_t = "dynamic"
        elif iter_t == "str":
            var_t = "char"
        elif iter_t is not None:
            self.error(
                f"cannot iterate value of type `{iter_t}`",
                iterable,
                note="for loops require a string or an array type (`T[]`)",
            )
            var_t = "char"
        else:
            var_t = "char"
        node["iter_type"] = iter_t or "str"
        node["var_type"] = var_t
        loop_sym = Symbol("variable", var_t, node)
        if var_t == "dynamic":
            loop_sym.dynamic = True
        loop_scope.define(node["var"], loop_sym)
        old_locals = self.locals
        self.locals = loop_scope
        self._loop_depth += 1
        for stmt in node.get("body", []):
            self._visit(stmt, loop_scope)
        self._loop_depth -= 1
        self.locals = old_locals

    def _resolve_sizeof_arg(self, node):
        """`sizeof(x)` accepts a type name OR a value expression.

        An identifier that names a declared value refers to that value's type
        (C semantics: with `int x`, `sizeof(x)` is `sizeof(int)`). Anything
        else stays a type name and is resolved through type aliases. Codegen
        reads ``resolved_type`` (falling back to the raw ``type_expr``), while
        the formatter keeps printing ``type_expr`` so `sizeof(x)` round-trips.
        """
        name = node.type_expr
        node.resolved_type = None
        if not isinstance(name, str) or not name:
            return
        sym = self.current_scope.lookup(name)
        if sym is not None and sym.kind in ("variable", "const", "const_view"):
            resolved = self._resolve_type_alias(sym.type)
        else:
            resolved = self._resolve_type_alias(name)
        if resolved:
            node.resolved_type = resolved
            self._check_generic_type(resolved)

    def _resolve_type_alias(self, type_name, _seen=None, _node=None):
        """Expand `type Alias = Base` recursively, including pointer/array suffixes.

        `type` declarations are purely type-level aliases (not value macros):
        `_check_type_alias_target` validates that the right-hand side names a
        real type before the alias is accepted.
        """
        if not isinstance(type_name, str) or not type_name:
            return type_name
        if is_fn_type(type_name):
            parts = parse_fn_type_str(type_name)
            if parts is None:
                return type_name
            ps, r = parts
            seen = set() if _seen is None else set(_seen)
            return fn_type_str(
                [self._resolve_type_alias(p, seen, _node) for p in ps],
                self._resolve_type_alias(r, seen, _node),
            )
        m = re.match(r"^(.*?)((?:(?:\[\d*\])|\*|&)+)$", type_name)
        if m is not None:
            return self._resolve_type_alias(m.group(1), _seen, _node) + m.group(2)
        # Bruh this is so stupid I have to commit 3 times for a single feature.
        seen = set() if _seen is None else set(_seen)
        if type_name in seen:
            self.error(
                f"cyclic type alias involving `{type_name}`",
                _node,
                code="E0001",
            )
            return type_name
        scope = getattr(self, "current_scope", None)
        sym = scope.lookup(type_name) if scope is not None else None
        if sym is not None and sym.kind == "type_alias":
            seen.add(type_name)
            return self._resolve_type_alias(sym.type, seen, _node)
        return type_name

    def _check_type_alias_target(self, target, node):
        """Reject `type X = <not a type>` (aliases are types, not macros)."""
        if not isinstance(target, str) or not target:
            self.error("expected a type after `=` in type alias", node, code="E0001")
            return None
        m = re.match(r"^(.*?)((?:(?:\[\d*\])|\*|&)+)$", target)
        base = m.group(1) if m is not None else target
        if not base:
            self.error(f"`{target}` is not a valid type", node, code="E0001")
            return None
        if base == "auto" or base in ("dynamic", "decorated"):
            self.error(
                f"`{base}` cannot be used as the target of a type alias",
                node,
                code="E0001",
            )
            return None
        if "<" in base:
            base = base[: base.index("<")]
        if base in _TYPE_NAMES:
            return self._resolve_type_alias(target, None, node)
        sym = self.current_scope.lookup(base)
        if sym is not None and sym.kind in (
            "struct",
            "class",
            "enum",
            "type_alias",
            "type_param",
        ):
            return self._resolve_type_alias(target, None, node)
        self.error(
            f"`{base}` is not a type; `type {getattr(node, 'name', 'X')} = ...` "
            f"accepts type names only (not values or expressions)",
            node,
            code="E0001",
        )
        return None


def analyze(
    source: str,
    nodes: list,
    strict: bool = False,
    workspace_root: str | None = None,
    filepath: str | None = None,
    enable_extensions: bool = True,
    no_gc: bool = False,
    scorpion: bool = False,
    uefi: bool = False,
):
    """Analyze a parsed program and return diagnostics or the annotated AST."""
    analyzer = SemanticAnalyzer(
        source,
        filepath=filepath,
        strict=strict,
        workspace_root=workspace_root,
        enable_extensions=enable_extensions,
        no_gc=no_gc,
        scorpion=scorpion,
        uefi=uefi,
    )
    # Pre-load CPM package manifests for the packages this program imports.
    # Loading every installed package here would let a global package inject
    # deferred hooks into unrelated programs.
    if enable_extensions:
        imported_packages: set[str] = set()
        for node in nodes:
            if isinstance(node, Import):
                name = package_name_from_import(node.module)
                if name:
                    imported_packages.add(name)
        analyzer._load_cpm_package_manifests(imported_packages)
    if not analyzer.analyze(nodes):
        return analyzer.reporter.display(), None, analyzer._generic_instantiations
    # No errors, but there may be warnings to surface.
    warnings_txt = ""
    warn_texts = [
        d
        for d in analyzer.reporter.diagnostics
        if d.level in ("warning", "strict-warning")
    ]
    if warn_texts:
        warnings_txt = analyzer.reporter.display()
    return None, warnings_txt or None, analyzer._generic_instantiations
