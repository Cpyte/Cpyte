"""Compile a C source file to stripped LLVM bitcode and embed it as
a compressed+base64 Python module, matching the pattern used by
_runtime_bc.py and _bignum_bc.py.

Optimization-friendly knobs
---------------------------
``-O N`` / ``--opt N`` (or env ``CPYTE_BC_OPT_LEVEL``) controls how hard the
embedded bitcode is pre-optimized:

* ``-O0`` embeds raw, un-optimized IR. The per-program pipeline in
  ``compiling.optimize`` then optimizes the runtime together with the user
  program after linking — the friendliest setup for whole-program inlining.
* ``-O3`` (default) emits a fast, self-contained module.

``--canonicalize`` additionally runs LLVM module passes (constant merge,
global dead-code elimination, dead-prototype stripping) on the emitted module,
shrinking it without touching externally-visible symbols.

GMP headers are resolved automatically from the ``gmp-*`` submodule in the
repository root, falling back to Homebrew, then common prefixes — so the
build no longer relies on a hardcoded ``/opt/homebrew/include``.

Usage:
    python source/cpyte/generate_bc.py source/cpyte/runtime.c   source/cpyte/_runtime_bc.py
    python source/cpyte/generate_bc.py source/cpyte/bignum.c    source/cpyte/_bignum_bc.py
    python source/cpyte/generate_bc.py -O0 source/cpyte/bignum.c source/cpyte/_bignum_bc.py
"""

import argparse
import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from llvmlite import binding

try:
    from .ui import print_ok
except ImportError:
    print_ok = print


# Newer clang versions print special floating-point constants using the
# LLVM 23 `+qnan` / `-qnan` / `+snan` / `-snan` / `+inf` / `-inf` syntax in
# the textual IR. The llvmlite binding bundled with cpyte tracks an older
# LLVM whose parser only understands hexadecimal bit patterns, so parsing
# clang output that contains one of those tokens dies with
# `expected value token` (e.g. `phi double [ +qnan, ... ]`). Rewrite each
# special constant to a hexadecimal bit pattern the parser accepts.
#
# The token is matched on its own (not only right after the type) because a
# `phi` prints its type once before the incoming list and the special constant
# can be in a later entry, e.g. `phi double [ 0.0, %a ], [ +qnan, %b ]`. The
# type is recovered by scanning left on the same line; clang never wraps an
# instruction, so the nearest type keyword is the constant's type.
_FP_SPECIAL_TOKEN_RE = re.compile(r"(?<![\w.])[+-](qnan|snan|inf)(?![\w.])")
_FP_TYPE_RE = re.compile(
    r"(?<![\w.])(float|double|half|bfloat|x86_fp80|fp128)(?![\w.])"
)

# LLVM accepts a hexadecimal bit pattern for a floating point constant but
# requires it to be exactly representable in the declared type.  `float`,
# `half` and `bfloat` literals are written with a double-width pattern; a
# quiet NaN or infinity round-trips exactly, but a signalling NaN must have
# its payload shifted/zeroed down to the narrower mantissa or the parser
# rejects it ("floating point constant invalid for type").  `x86_fp80` and
# `fp128` use their own native-width `0xK`/`0xL` encodings.
_FP_SPECIAL_BITS = {
    "double": {
        ("+", "qnan"): "0x7FF8000000000000",
        ("-", "qnan"): "0xFFF8000000000000",
        ("+", "snan"): "0x7FF0000000000001",
        ("-", "snan"): "0xFFF0000000000001",
        ("+", "inf"): "0x7FF0000000000000",
        ("-", "inf"): "0xFFF0000000000000",
    },
    "float": {
        ("+", "qnan"): "0x7FF8000000000000",
        ("-", "qnan"): "0xFFF8000000000000",
        ("+", "snan"): "0x7FF0000020000000",
        ("-", "snan"): "0xFFF0000020000000",
        ("+", "inf"): "0x7FF0000000000000",
        ("-", "inf"): "0xFFF0000000000000",
    },
    "half": {
        ("+", "qnan"): "0x7FF8000000000000",
        ("-", "qnan"): "0xFFF8000000000000",
        ("+", "snan"): "0x7FF0040000000000",
        ("-", "snan"): "0xFFF0040000000000",
        ("+", "inf"): "0x7FF0000000000000",
        ("-", "inf"): "0xFFF0000000000000",
    },
    "bfloat": {
        ("+", "qnan"): "0x7FF8000000000000",
        ("-", "qnan"): "0xFFF8000000000000",
        ("+", "snan"): "0x7FF0200000000000",
        ("-", "snan"): "0xFFF0200000000000",
        ("+", "inf"): "0x7FF0000000000000",
        ("-", "inf"): "0xFFF0000000000000",
    },
    "x86_fp80": {
        ("+", "qnan"): "0xK7FFFC0000000000000000",
        ("-", "qnan"): "0xKFFFFC0000000000000000",
        ("+", "snan"): "0xK7FFF8000000000000001",
        ("-", "snan"): "0xKFFFF8000000000000001",
        ("+", "inf"): "0xK7FFF8000000000000000",
        ("-", "inf"): "0xKFFFF8000000000000000",
    },
    "fp128": {
        ("+", "qnan"): "0xL7FFF8000000000000000000000000000",
        ("-", "qnan"): "0xLFFFF8000000000000000000000000000",
        ("+", "snan"): "0xL7FFF0000000000000000000000000001",
        ("-", "snan"): "0xLFFFF0000000000000000000000000001",
        ("+", "inf"): "0xL7FFF0000000000000000000000000000",
        ("-", "inf"): "0xLFFFF0000000000000000000000000000",
    },
}


def _rewrite_fp_special_constants(llvm_ir: str) -> str:
    """Replace LLVM 23 ``+qnan``-style tokens with parseable hex constants.

    LLVM string literals are skipped so a string whose contents happen to
    contain e.g. ``double +qnan`` is never rewritten.  The declared type is
    recovered from the nearest type keyword to the left on the same line, so
    both ``ret double +qnan`` and later ``phi`` entries work.
    """

    def _sub(match):
        segment = match.string
        line_start = segment.rfind("\n", 0, match.start()) + 1
        preceding_types = _FP_TYPE_RE.findall(segment[line_start : match.start()])
        type_name = preceding_types[-1] if preceding_types else "double"
        bits = _FP_SPECIAL_BITS[type_name][(match.group(0)[0], match.group(1))]
        return bits

    parts = llvm_ir.split('"')
    for i in range(0, len(parts), 2):
        parts[i] = _FP_SPECIAL_TOKEN_RE.sub(_sub, parts[i])
    return '"'.join(parts)


def _remove_probe_stack_ir(llvm_ir: str) -> str:
    llvm_ir = _rewrite_fp_special_constants(llvm_ir)
    return re.sub(r'\s+"probe-stack"="[^"]*"', "", llvm_ir)


def _repo_root() -> Path:
    """Repository root: source/cpyte/generate_bc.py -> <repo>/."""
    return Path(__file__).resolve().parents[2]


def _find_gmp_include(explicit: str | None = None) -> str | None:
    """Locate a directory containing ``gmp.h``.

    Resolution order:
      1. explicit ``--gmp-include`` / ``CPYTE_GMP_INCLUDE``
      2. the ``gmp-*`` submodule checked out in the repository root
      3. Homebrew's ``gmp`` formula (``brew --prefix gmp``)
      4. common prefixes (``/opt/homebrew/include``, ``/usr/local/include``,
         ``/usr/include``)
    """
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    # Honour the environment override even for library callers: the AOT
    # include/lib probes (_gmp_include_dir -> _runtime_extra_flags) resolve
    # through this function with no argument, so an explicit CI value
    # (e.g. a vcpkg prefix on Windows, whose headers live in no default path)
    # must be picked up here rather than only by generate_bc's argparse.
    env_include = os.environ.get("CPYTE_GMP_INCLUDE")
    if env_include:
        candidates.append(env_include)
    root = _repo_root()
    if root.is_dir():
        for d in sorted(root.glob("gmp-*")):
            candidates.append(str(d))
    brew = shutil.which("brew")
    if brew:
        try:
            prefix = subprocess.run(
                [brew, "--prefix", "gmp"], capture_output=True, text=True, timeout=10
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            prefix = ""
        if prefix:
            candidates.append(os.path.join(prefix, "include"))
    candidates.extend(["/opt/homebrew/include", "/usr/local/include", "/usr/include"])
    seen = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        if os.path.isfile(os.path.join(cand, "gmp.h")):
            return cand
    return None


def _needs_gmp_headers(c_path: str, gmp_include: str | None) -> bool:
    if gmp_include:
        return True
    try:
        with open(c_path, encoding="utf-8", errors="replace") as f:
            return "#include <gmp.h>" in f.read()
    except OSError:
        return False


def _canonicalize_module(mod) -> None:
    """Remove unused globals and merge identical constants from the module.

    Only safe, non-behavior-changing passes are used: externally-visible
    (linkonce/weak/external) symbols are never internalized, so linked-in
    user modules can still resolve them.
    """
    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    target = binding.Target.from_default_triple()
    target_machine = target.create_target_machine()
    pto = binding.create_pipeline_tuning_options(speed_level=0)
    pb = binding.create_pass_builder(target_machine, pto)
    pm = binding.create_new_module_pass_manager()
    pm.add_constant_merge_pass()
    pm.add_global_dead_code_eliminate_pass()
    pm.add_strip_dead_prototype_pass()
    pm.run(mod, pb)


def compile_to_bitcode(
    c_path: str,
    target_triple: str | None = None,
    cpu: str | None = None,
    opt_level: int = 3,
    opt_size: bool = False,
    gmp_include: str | None = None,
    canonicalize: bool = False,
) -> bytes:
    c_path = str(Path(c_path).resolve())
    clang_opt = max(0, min(int(opt_level), 3))
    with tempfile.TemporaryDirectory() as tmp:
        ll_path = Path(tmp) / "out.ll"
        cmd = [
            "clang",
            "-S",
            "-emit-llvm",
            "-o",
            str(ll_path),
            "-fno-stack-protector",
        ]
        if opt_size:
            cmd.append("-Oz")
        else:
            cmd.append(f"-O{clang_opt}")
        if _needs_gmp_headers(str(c_path), gmp_include):
            inc = _find_gmp_include(gmp_include)
            if inc:
                cmd.extend(["-I", inc])
        if target_triple:
            cmd.extend(["-target", target_triple])
        if cpu:
            cmd.append(f"-mcpu={cpu}")
        cmd.append(str(c_path))
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            from .linker import format_cc_diag

            print(f"clang error: {format_cc_diag(r.stderr)}", file=sys.stderr)
            raise SystemExit(r.returncode)
        text = ll_path.read_text()
        stripped = _remove_probe_stack_ir(text)
        mod = binding.parse_assembly(stripped)
        if canonicalize and clang_opt >= 1:
            _canonicalize_module(mod)
        raw = mod.as_bitcode()
    return raw


def make_module(source_c: str, out_py: str, module_name: str, **opts) -> None:
    target_triple = opts.pop("target_triple", None)
    if not target_triple:
        target_triple = binding.Target.from_default_triple().triple
    raw = compile_to_bitcode(source_c, target_triple, **opts)
    compressed = zlib.compress(raw)
    b64 = base64.b64encode(compressed).decode()
    lines = [b64[i : i + 80] for i in range(0, len(b64), 80)]
    body = "\n".join(f"    {line!r}" for line in lines)
    py_code = f"""import base64, zlib
from llvmlite import binding


_B64 = (
{body}
)

def load_{module_name}_bc():
    data = zlib.decompress(base64.b64decode(_B64))
    return binding.parse_bitcode(data)
"""
    Path(out_py).write_text(py_code)
    print_ok(f"Wrote {out_py}")


def _default_module_name(out_py: str) -> str:
    stem = Path(out_py).stem
    for suffix, name in (("_bignum_bc", "bignum"), ("_runtime_bc", "runtime")):
        if stem.endswith(suffix):
            return name
    return stem.replace("_", "")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Compile a C file to optimized, embedded LLVM bitcode."
    )
    parser.add_argument("source", help="input .c file")
    parser.add_argument("output", help="output .py module")
    parser.add_argument("module", nargs="?", help="module name (default: derived)")
    parser.add_argument(
        "-O",
        "--opt",
        type=int,
        default=int(os.environ.get("CPYTE_BC_OPT_LEVEL", 3)),
        help="clang optimization level 0-3 (default: 3, env CPYTE_BC_OPT_LEVEL)",
    )
    parser.add_argument(
        "--osize",
        action="store_true",
        help="optimize the embedded module for size (-Oz), ignoring speed",
    )
    parser.add_argument("--target", default=None, help="target triple (default: host)")
    parser.add_argument("--cpu", default=None, help="-mcpu value (e.g. apple-m1)")
    parser.add_argument(
        "--gmp-include",
        default=os.environ.get("CPYTE_GMP_INCLUDE"),
        help="explicit GMP include dir (default: auto-detect)",
    )
    parser.add_argument(
        "--canonicalize",
        action="store_true",
        help="run safe LLVM module passes to shrink the embedded module",
    )
    args = parser.parse_args(argv)

    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    module_name = args.module or _default_module_name(args.output)
    make_module(
        args.source,
        args.output,
        module_name,
        target_triple=args.target,
        cpu=args.cpu,
        opt_level=args.opt,
        opt_size=args.osize,
        gmp_include=args.gmp_include,
        canonicalize=args.canonicalize,
    )


if __name__ == "__main__":
    main()
