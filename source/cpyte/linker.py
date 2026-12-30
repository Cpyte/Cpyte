"""Discover native C toolchains and compile/link Cpyte runtime objects."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

from .ui import print_err

# Compiled runtime objects (runtime.c/gc_runtime.c/runpy_runtime.c/bignum.c and
# imported ccode siblings) are identical for every build with the same source,
# compiler and flags. AOT builds recompile them on *every* invocation (~2 s of
# the wall time), so cache the resulting .o files by content. The cache is
# disabled with CPYTE_NO_OBJCACHE=1 and can be relocated with
# CPYTE_OBJCACHE_DIR. Bump _OBJECT_CACHE_REVISION when the key composition or
# the compile command line changes so stale entries are ignored.
_OBJECT_CACHE_REVISION = 2
_OBJECT_CACHE_DIR_ENV = "CPYTE_OBJCACHE_DIR"
_OBJECT_CACHE_DISABLE_ENV = "CPYTE_NO_OBJCACHE"
_OBJECT_CACHE_ENV_KEYS = (
    "CPATH",
    "C_INCLUDE_PATH",
    "CPLUS_INCLUDE_PATH",
    "LIBRARY_PATH",
    "CPYTE_GMP_INCLUDE",
    "CPYTE_MPFR_INCLUDE",
)

_CANDIDATES = ["cc", "clang", "gcc"]

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

_ERR_HINTS = (
    ": error:",
    ": fatal error:",
    "error:",
    "fatal error:",
    "ld: ",
    "Undefined symbols",
    "framework not found",
    "library not found",
    "duplicate symbol",
    "clang: error:",
)


def format_cc_diag(stderr, max_lines=12):
    """Reduce a compiler/linker stderr dump to the actionable diagnostic lines.

    Keeps the ``file:line:col: error:`` diagnostics (plus their source
    snippet/caret context) and drops the surrounding noise, so a failed link
    surfaces as a short, readable message instead of a huge clang dump.
    """
    text = _ANSI_RE.sub("", stderr or "").strip()
    if not text:
        return "no output"
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]

    def _is_context(ln):
        stripped = ln.lstrip()
        return (
            stripped.startswith("^")
            or stripped.startswith("~")
            or (
                stripped
                and not stripped.endswith(":")
                and len(stripped) <= 100
                and "error" not in stripped.lower()
                and ": " not in ln
            )
        )

    shown = []
    for i, ln in enumerate(lines):
        if any(h in ln for h in _ERR_HINTS):
            shown.append(ln)
            nxt = i + 1
            while (
                nxt < len(lines) and len(shown) < max_lines and _is_context(lines[nxt])
            ):
                shown.append(lines[nxt])
                nxt += 1
    if not shown:
        shown = lines
    if len(shown) > max_lines:
        shown = shown[:max_lines]
        shown.append(
            f"... {len(lines) - max_lines} more line(s) suppressed "
            "(run with --verbose for the full output)"
        )
    return "\n".join(shown)


def _cc_error(prefix, stderr):
    print(f"{prefix}{format_cc_diag(stderr)}", file=sys.stderr)
    raise SystemExit(1)


def _object_cache_dir():
    """Return the object-cache directory, creating it if needed, or None."""
    path = os.environ.get(_OBJECT_CACHE_DIR_ENV) or os.path.join(
        tempfile.gettempdir(), "cpyte_objcache"
    )
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return None
    return path


def _compiler_identity(cc):
    """Identify the compiler for cache invalidation.

    A toolchain upgrade must not keep serving objects built by the old
    compiler, so hash the resolved binary's mtime and size (not just its
    name). Wrapper scripts resolved through a symlink are followed to the real
    binary.
    """
    try:
        real = os.path.realpath(shutil.which(cc) or cc)
        st = os.stat(real)
        return f"{real}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return str(cc)


_LOCAL_INCLUDE_RE = re.compile(
    r'^[ \t]*#[ \t]*include[ \t]*(?:"([^"]+)"|<([^>]+)>)', re.MULTILINE
)
_MAX_INCLUDE_CLOSURE = 64


def _local_include_closure(src, extra_flags):
    """Return ``(realpath, bytes)`` for every project include reachable from *src*.

    The object cache keys on source *content*; a runtime C file that pulls in a
    sibling header/source (gc_runtime.c includes ``ugc.h`` and
    ``gc_runtime_addition.c``) would otherwise keep serving a stale object
    after that dependency is edited. Quoted includes are always followed;
    angle-bracket includes are followed only when they resolve under an
    explicit ``-I`` include dir (build-hook project headers), never from the
    compiler's own system search paths.
    """
    search_dirs = [os.path.dirname(os.path.abspath(src))]
    for flag in extra_flags:
        # Our include flags are always the joined ``-I<dir>`` form.
        if isinstance(flag, str) and flag.startswith("-I") and len(flag) > 2:
            search_dirs.append(os.path.abspath(flag[2:]))
    seen = set()
    found = []
    stack = [src]
    while stack and len(seen) < _MAX_INCLUDE_CLOSURE:
        current = stack.pop()
        real = os.path.realpath(current)
        if real in seen:
            continue
        seen.add(real)
        try:
            with open(real, "rb") as f:
                data = f.read()
        except OSError:
            continue
        found.append((real, data))
        text = data.decode("utf-8", "replace")
        base = os.path.dirname(real)
        for quoted, angled in _LOCAL_INCLUDE_RE.findall(text):
            include = quoted or angled
            if os.path.isabs(include):
                candidates = [include]
            elif quoted:
                candidates = [os.path.join(base, include)] + [
                    os.path.join(d, include) for d in search_dirs
                ]
            else:
                candidates = [os.path.join(d, include) for d in search_dirs]
            for candidate in candidates:
                if os.path.isfile(candidate):
                    stack.append(candidate)
                    break
    return found


class LinkerNotFoundError(RuntimeError):
    pass


def find_linker(candidates=None):
    candidates = candidates or _CANDIDATES
    for name in candidates:
        exe = shutil.which(name)
        if exe:
            try:
                r = subprocess.run(
                    [exe, "--version"], capture_output=True, text=True, timeout=5
                )
                if r.returncode == 0:
                    return exe
            except (OSError, subprocess.TimeoutExpired):
                continue
    raise LinkerNotFoundError(
        "no C linker found; install clang, gcc, or ensure cc is on PATH"
    )


def _is_clang(cc):
    try:
        r = subprocess.run([cc, "--version"], capture_output=True, text=True, timeout=5)
        return "clang" in (r.stdout + r.stderr).lower()
    except (OSError, subprocess.TimeoutExpired):
        return False


class Linker:
    """Compile native sources with cache-aware flags and link their objects."""

    def __init__(self, cc=None, lto=False):
        self._cc = cc or find_linker()
        self._lto = bool(lto)
        if self._lto and not _is_clang(self._cc):
            print_err(
                f"error: LTO requires a clang-compatible compiler, but found {self._cc}"
            )
            raise SystemExit(1)

    @property
    def cc(self):
        return self._cc

    def compile_c(
        self,
        src,
        output=None,
        opt_level=3,
        opt_size=False,
        debug=False,
        pic=False,
        eh=False,
        extra_flags=(),
        cache=False,
    ):
        if output is None:
            base = src.rsplit(".", 1)[0] if "." in src else src
            output = base + ".o"
        cache_path = None
        if cache and not os.environ.get(_OBJECT_CACHE_DISABLE_ENV):
            cache_path = self._object_cache_path(
                src,
                opt_level=opt_level,
                opt_size=opt_size,
                debug=debug,
                pic=pic,
                eh=eh,
                extra_flags=extra_flags,
            )
            if (
                cache_path
                and os.path.isfile(cache_path)
                and os.path.getsize(cache_path)
            ):
                try:
                    shutil.copyfile(cache_path, output)
                    return output
                except OSError:
                    pass
        cmd = [self._cc, "-c"]
        if debug:
            cmd.append("-g")
        if pic:
            cmd.append("-fPIC")
        if eh:
            cmd.append("-fexceptions")
            cmd.append("-funwind-tables")
        if self._lto:
            cmd.append("-flto")
        if opt_size:
            cmd.append("-Oz")
        elif opt_level is not None:
            cmd.append(f"-O{opt_level}")
        cmd.extend(["-ffunction-sections", "-fdata-sections"])
        cmd.extend(extra_flags)
        cmd.extend(["-o", output, src])
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            _cc_error(f"error compiling {src}: ", r.stderr)
        if cache_path:
            self._store_cached_object(cache_path, output)
        return output

    def _object_cache_path(self, src, opt_level, opt_size, debug, pic, eh, extra_flags):
        """Return a content-addressed path for a compiled object, or None.

        The key covers everything that affects the emitted object: the source
        bytes, the absolute source path (debug info embeds it), the compiler
        binary, every flag, the platform, and the include-related environment.
        """
        cache_dir = _object_cache_dir()
        if cache_dir is None:
            return None
        try:
            with open(src, "rb") as f:
                content = f.read()
        except OSError:
            return None
        h = hashlib.sha1()
        h.update(b"cpyte-objcache-v%d\0" % _OBJECT_CACHE_REVISION)
        h.update(os.path.abspath(src).encode("utf-8", "replace"))
        h.update(b"\0")
        h.update(_compiler_identity(self._cc).encode("utf-8", "replace"))
        h.update(b"\0")
        h.update(
            repr(
                (
                    opt_level,
                    bool(opt_size),
                    bool(debug),
                    bool(pic),
                    bool(eh),
                    bool(self._lto),
                    tuple(extra_flags),
                    sys.platform,
                )
            ).encode("utf-8", "replace")
        )
        h.update(b"\0")
        for name in _OBJECT_CACHE_ENV_KEYS:
            h.update(f"{name}={os.environ.get(name, '')}".encode("utf-8", "replace"))
            h.update(b"\0")
        h.update(content)
        # Quoted includes (sibling headers/sources) are part of the object too.
        for dep_path, dep_data in _local_include_closure(src, extra_flags):
            h.update(b"\0dep\0")
            h.update(dep_path.encode("utf-8", "replace"))
            h.update(b"\0")
            h.update(dep_data)
        return os.path.join(cache_dir, h.hexdigest() + ".o")

    @staticmethod
    def _store_cached_object(cache_path, output):
        """Publish *output* to *cache_path* atomically (tmp + os.replace)."""
        try:
            fd, tmp = tempfile.mkstemp(
                dir=os.path.dirname(cache_path), prefix=".tmp-", suffix=".o"
            )
            os.close(fd)
            try:
                shutil.copyfile(output, tmp)
                os.replace(tmp, cache_path)
            except OSError:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        except OSError:
            pass

    def link(
        self,
        objects,
        output,
        libraries=None,
        library_paths=None,
        shared=False,
        debug=False,
        opt_level=3,
        opt_size=False,
        frameworks=None,
        pic=False,
        check=True,
        extra_flags=(),
    ):
        cmd = [self._cc]
        if shared:
            cmd.append("-shared")
        if pic:
            cmd.append("-fPIC")
        if debug:
            cmd.append("-g")
        if self._lto:
            cmd.append("-flto")
        if opt_size:
            cmd.append("-Oz")
        elif opt_level is not None:
            cmd.append(f"-O{opt_level}")
        cmd.extend(extra_flags)
        cmd.extend(["-o", output] + list(objects))
        for lib in libraries or []:
            cmd.extend(["-l", lib])
        for path in library_paths or []:
            cmd.extend(["-L", path])
        for fw in frameworks or []:
            cmd.extend(["-framework", fw])
        if not shared:
            cmd.append("-lm")
        # Modern Linux distributions default the linker to building PIE
        # executables, but the compiler emits non-PIC objects on x86_64
        # (pic=False is the historical default there). A non-PIC object carries
        # absolute relocations (e.g. R_X86_64_32 against .rodata.str1.1) that
        # cannot be resolved in a PIE binary -> "can not be used when making a
        # PIE object". Disable PIE on every executable link; it is a harmless
        # no-op when the objects are already PIC (arm64/--cpu PIC builds).
        if sys.platform == "darwin" and not shared:
            cmd.append("-Wl,-dead_strip")
        elif sys.platform not in ("darwin", "win32") and not shared:
            cmd.append("-Wl,--gc-sections")
            cmd.append("-no-pie")
        r = subprocess.run(cmd, capture_output=True, text=True)
        if not check:
            return r.returncode == 0, r.stderr
        if r.returncode != 0:
            _cc_error("link error: ", r.stderr)
        return output


def build(
    objects,
    output=None,
    libraries=None,
    library_paths=None,
    shared=False,
    debug=False,
    opt_level=3,
    cc=None,
    frameworks=None,
    pic=False,
    lto=False,
):
    linker = Linker(cc, lto=lto)

    final_objects = []
    for src in objects:
        if src.endswith(".c"):
            obj = linker.compile_c(
                src, opt_level=opt_level, debug=debug, pic=pic, cache=True
            )
            final_objects.append(obj)
        else:
            final_objects.append(src)

    if output is None:
        base = None
        for o in objects:
            name = o.rsplit(".", 1)[0] if "." in o else o
            base = name
        output = base or "a.out"

    return linker.link(
        final_objects,
        output,
        libraries=libraries,
        library_paths=library_paths,
        shared=shared,
        debug=debug,
        opt_level=opt_level,
        frameworks=frameworks,
        pic=pic,
    )
