#!/usr/bin/env python3
"""Regression checks for compiler API and pointer arithmetic semantics."""

import ctypes
import hashlib
import os
import re
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llvmlite import binding as llvm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "source"))

from cpyte import CpyteCompileError, emit_program, parse_and_analyze  # noqa: E402
from cpyte import compiling, sef  # noqa: E402
from cpyte.astparse import parse_file  # noqa: E402
from cpyte.formatter import format_source  # noqa: E402
from cpyte.lexar import Lexer  # noqa: E402
from cpyte.extension_hooks import (  # noqa: E402
    CompilerContext,
    HookDispatcher,
    HookInvocationError,
    HookLoadError,
    HookLoader,
    HookRegistry,
    RuntimeHook,
)
from cpyte.package_manifest import (  # noqa: E402
    cpm_module_roots,
    iter_cpm_version_dirs,
    reset_global_registry,
    sort_cpm_versions,
)


def compile_program(source):
    parsed, generic_instantiations, _ = parse_and_analyze(
        source, enable_extensions=False
    )
    module, _, _ = emit_program(
        parsed,
        generic_instantiations=generic_instantiations,
        enable_extensions=False,
    )
    llvm.parse_assembly(str(module)).verify()
    return str(module)


def test_extensions_disabled_api():
    ir = compile_program("public main() -> int:\n    return 0\n")
    assert 'define i32 @"main"' in ir


def test_runtime_hook_legacy_signature_is_supported_with_notice():
    class LegacyRuntimeHook(RuntimeHook):
        def get_runtime_code(self):  # noqa: N802 - legacy signature by design
            return "int hook_legacy(void) { return 7; }"

    registry = HookRegistry()
    hook = LegacyRuntimeHook("legacy-runtime")
    registry.register(hook)
    dispatcher = HookDispatcher(registry)

    assert dispatcher.runtime_code(CompilerContext()) == [
        "int hook_legacy(void) { return 7; }"
    ]
    errors = registry.take_errors()
    assert len(errors) == 1
    assert isinstance(errors[0].exception, DeprecationWarning)
    assert "context" in str(errors[0].exception)

    # The deprecation is reported once per hook/method.
    dispatcher.runtime_code(CompilerContext())
    assert registry.take_errors() == []


def test_hook_failures_warn_by_default_and_are_hard_in_strict_mode():
    class BrokenRuntimeHook(RuntimeHook):
        def get_runtime_code(self, context):
            raise RuntimeError("hook exploded")

    registry = HookRegistry()
    registry.register(BrokenRuntimeHook("broken-runtime"))
    dispatcher = HookDispatcher(registry)

    assert dispatcher.runtime_code(CompilerContext()) == []
    errors = registry.take_errors()
    assert len(errors) == 1
    assert "hook exploded" in errors[0].describe()

    registry.set_strict(True)
    try:
        dispatcher.runtime_code(CompilerContext())
    except HookInvocationError as exc:
        assert "hook exploded" in str(exc)
    else:
        raise AssertionError("strict mode did not surface the hook failure")


def test_missing_hook_file_is_always_a_hard_error():
    with tempfile.TemporaryDirectory() as root:
        try:
            HookLoader.load_hooks_from_package(
                "broken",
                root,
                ["does_not_exist.py"],
                HookRegistry(),
                CompilerContext(),
            )
        except HookLoadError:
            return
        raise AssertionError("missing hook file was not a hard error")


def test_integer_pointer_arithmetic():
    compile_program(
        "public main() -> int:\n"
        "    char* p = 0\n"
        "    int64 offset = 1\n"
        "    p = p + offset\n"
        "    p = offset + p\n"
        "    p = p - offset\n"
        "    int distance = p - p\n"
        "    return distance\n"
    )


def test_imported_module_constants_and_globals_reach_codegen():
    with tempfile.TemporaryDirectory() as root:
        module_path = Path(root) / "lib.cpy"
        main_path = Path(root) / "main.cpy"
        module_path.write_text(
            "uint64 (BIT) = 0x8000000000000000\n"
            "int G = 5\n"
            "public def f(x: uint64) -> bool:\n"
            "    return (x & BIT) != 0\n"
            "public def g() -> int:\n"
            "    return G\n"
        )
        source = 'import "lib.cpy"\n' "public main() -> uint64:\n" "    return BIT\n"
        main_path.write_text(source)
        parsed, generics, _ = parse_and_analyze(
            source, filepath=str(main_path), enable_extensions=False
        )
        module, _, _ = emit_program(
            parsed,
            generic_instantiations=generics,
            enable_extensions=False,
        )
        ir_text = str(module)
        llvm.parse_assembly(ir_text).verify()

        assert "__global_G" in ir_text
        assert "__cpyte_const_init" in ir_text
        assert 'define i1 @"f"' in ir_text
        assert 'define i32 @"g"' in ir_text
        assert "store i32 5" in ir_text


def test_typed_pointer_arithmetic_uses_gep():
    ir = compile_program(
        "public helper(p: int*) -> int*:\n"
        "    return p + 1\n"
        "public helper_fp(p: double*, n: int64) -> double*:\n"
        "    return p + n\n"
        "public helper_back(p: int*, n: int64) -> int*:\n"
        "    return p - n\n"
        "public diff(a: int*, b: int*) -> int:\n"
        "    return a - b\n"
    )

    def fn_body(name):
        marker = f'@"{name}"('
        start = ir.index(marker)
        start = ir.rfind("define ", 0, start)
        end = ir.index("\n}", start) + 2
        return ir[start:end]

    # GEP applies the element-size scaling itself, so there is no raw-address
    # round trip and no manual `mul` in the emitted IR.
    for name, elem in (("helper", "i32"), ("helper_fp", "double")):
        body = fn_body(name)
        assert f"getelementptr {elem}" in body
        assert "ptrtoint" not in body
        assert "inttoptr" not in body
        assert "mul i64" not in body

    back = fn_body("helper_back")
    assert "getelementptr i32" in back
    assert "sub i64 0" in back
    assert "inttoptr" not in back

    # Only pointer differences still need raw addresses and an element-size
    # division; int is i32, so the divisor must be 4.
    diff = fn_body("diff")
    assert "ptrtoint" in diff
    assert "sdiv i64" in diff
    assert ", 4" in diff


def test_invalid_pointer_arithmetic_is_rejected():
    invalid_programs = (
        "public main() -> int:\n"
        "    char* p = 0\n"
        "    float offset = 1.5\n"
        "    p = p + offset\n"
        "    return 0\n",
        "public main() -> int:\n"
        "    char* p = 0\n"
        "    bool offset = true\n"
        "    p = p + offset\n"
        "    return 0\n",
        "public main() -> int:\n"
        "    char* p = 0\n"
        "    int offset = 1\n"
        "    p = offset - p\n"
        "    return 0\n",
    )
    for source in invalid_programs:
        try:
            parse_and_analyze(source, enable_extensions=False)
        except CpyteCompileError:
            continue
        raise AssertionError(f"invalid pointer expression was accepted:\n{source}")


def test_invalid_hex_literal_is_lexer_error():
    try:
        parse_and_analyze(
            "public main() -> int:\n    return 0x\n",
            enable_extensions=False,
        )
    except CpyteCompileError as exc:
        assert "requires at least one digit" in str(exc)
    else:
        raise AssertionError("0x without hexadecimal digits was accepted")


def test_cpm_versions_use_semver_order():
    versions = ["2.9.0", "2.10.0", "2.10.0-beta.2", "2.10.0-beta.11"]
    assert sort_cpm_versions(versions) == [
        "2.10.0",
        "2.10.0-beta.11",
        "2.10.0-beta.2",
        "2.9.0",
    ]
    with tempfile.TemporaryDirectory() as root:
        package = os.path.join(root, "pkg")
        for version in ("2.9.0", "2.10.0"):
            os.makedirs(os.path.join(package, version))
        result = list(iter_cpm_version_dirs(root))
        assert result[0][1].endswith(os.path.join("pkg", "2.10.0"))


def _write_cpm_package(root, package_path, name, version, source=None):
    version_dir = os.path.join(root, package_path, version)
    os.makedirs(version_dir, exist_ok=True)
    with open(os.path.join(version_dir, "package.json"), "w") as f:
        f.write(f'{{"name": "{name}", "version": "{version}"}}')
    if source is not None:
        with open(os.path.join(version_dir, f"{name}.cpy"), "w") as f:
            f.write(source)


def _lsp_server(source):
    try:
        from cpyte import lsp_server
    except ImportError:  # pragma: no cover - pygls is an optional dependency
        return None, None
    ls = SimpleNamespace(
        workspace_root=None,
        workspace=SimpleNamespace(
            get_text_document=lambda _uri: SimpleNamespace(source=source)
        ),
    )
    return lsp_server, ls


def _complete(lsp_server, ls, line, col, uri="file:///tmp/completion.cpy"):
    params = SimpleNamespace(
        text_document=SimpleNamespace(uri=uri),
        position=SimpleNamespace(line=line, character=col),
    )
    return lsp_server.completions(ls, params).items


def test_cpm_module_roots_include_global_and_workspace():
    with tempfile.TemporaryDirectory() as tmp:
        workspace = os.path.join(tmp, "project")
        home = os.path.join(tmp, "home")
        roots = cpm_module_roots(workspace_root=workspace, home=home)
        assert roots == [
            os.path.join(workspace, ".cpm", "modules"),
            os.path.join(home, ".cpm", "modules"),
        ]
        # Without a workspace, a source file next to a .cpm dir is used as the
        # project-local root; the global root is still searched afterwards.
        filedir = os.path.join(tmp, "src")
        roots = cpm_module_roots(filedir=filedir, home=home)
        assert roots == [
            os.path.normpath(os.path.join(filedir, "..", ".cpm", "modules")),
            os.path.join(home, ".cpm", "modules"),
        ]


def _parse_with_roots(source, roots, filepath=None, workspace_root=None):
    """Analyze ``source`` with CPM roots replaced by ``roots``."""

    def roots_for(*_args, **_kwargs):
        return roots

    with (
        patch("cpyte.mainpie.cpm_module_roots", roots_for),
        patch("cpyte.semantic_analasis.cpm_module_roots", roots_for),
    ):
        reset_global_registry()
        try:
            parsed, generics, _ = parse_and_analyze(
                source,
                filepath=filepath,
                workspace_root=workspace_root,
                enable_extensions=True,
            )
            module, _, _ = emit_program(
                parsed,
                generic_instantiations=generics,
                enable_extensions=True,
            )
            return str(module)
        finally:
            reset_global_registry()


def test_global_cpm_import_resolves_without_workspace():
    with tempfile.TemporaryDirectory() as tmp:
        global_root = os.path.join(tmp, "global_modules")
        _write_cpm_package(
            global_root,
            os.path.join("@std", "demo"),
            "demo",
            "1.0",
            "public def demo_value() -> int:\n    return 7\n",
        )
        # Extension-only global packages must import cleanly too.
        _write_cpm_package(
            global_root, os.path.join("@std", "extonly"), "extonly", "1.0"
        )
        _write_cpm_package(
            global_root,
            "plain",
            "plain",
            "1.0",
            "public def plain_value() -> int:\n    return 3\n",
        )

        source = (
            "import std.demo\n"
            "import std.extonly\n"
            'import "plain"\n'
            "public def main() -> int:\n"
            "    return demo_value() + plain_value()\n"
        )
        ir = _parse_with_roots(
            source, [global_root], filepath=os.path.join(tmp, "probe.cpy")
        )
        assert 'define i32 @"demo_value"' in ir
        assert 'define i32 @"plain_value"' in ir


def test_workspace_cpm_package_wins_over_global_and_dot_form_imports():
    with tempfile.TemporaryDirectory() as tmp:
        global_root = os.path.join(tmp, "global_modules")
        workspace_root = os.path.join(tmp, "project")
        local_root = os.path.join(workspace_root, ".cpm", "modules")
        _write_cpm_package(
            global_root,
            os.path.join("@std", "demo"),
            "demo",
            "1.0",
            "public def global_demo() -> int:\n    return 1\n",
        )
        _write_cpm_package(
            local_root,
            os.path.join("@std", "demo"),
            "demo",
            "2.0",
            "public def local_demo() -> int:\n    return 2\n",
        )

        source = "import std.demo\npublic def main() -> int:\n    return local_demo()\n"
        ir = _parse_with_roots(
            source,
            [local_root, global_root],
            filepath=os.path.join(workspace_root, "probe.cpy"),
            workspace_root=workspace_root,
        )
        assert 'define i32 @"local_demo"' in ir
        assert "global_demo" not in ir


def test_deep_std_extension_import_is_still_skipped():
    # `std.<pkg>.<sub>` (and legacy `@std.<pkg>.<sub>`) is resolved at runtime;
    # it must not be reported as a missing CPM package.
    parse_and_analyze(
        "import std.math.foo\npublic def main() -> int:\n    return 0\n",
        enable_extensions=False,
    )


def test_lsp_import_completions_include_global_cpm_packages():
    try:
        from cpyte import lsp_server
    except ImportError:  # pragma: no cover - optional editor dependency
        return
    with tempfile.TemporaryDirectory() as tmp:
        global_root = os.path.join(tmp, "global_modules")
        _write_cpm_package(
            global_root, os.path.join("@std", "lspdemo"), "lspdemo", "1.0", ""
        )

        def roots_for(*_args, **_kwargs):
            return [global_root]

        with patch("cpyte.lsp_server.cpm_module_roots", roots_for):
            labels = [
                item.label
                for item in lsp_server._import_dir_completions("@std/", None, None)
            ]
        assert any("lspdemo" in label for label in labels)


def test_semantic_lints_see_reads_in_compound_contexts():
    lsp_server, _ = _lsp_server("")
    if lsp_server is None:
        return
    source = """class Error:
    int code

def get(x: int) -> int:
    return x

def f(n: int) -> int:
    int limit = get(n)
    int total = 0
    for i in range(limit):
        total = total + i
    switch total:
        case 0:
            total = 1
        default:
            total = 2
    int[2] values
    int index = 1
    values[index] = total
    try:
        total = total + values[index]
    except Error:
        total = 0
    return total
"""
    _tokens, parsed, analyzer, error = lsp_server._analyze(source)
    assert error is None
    assert parsed
    assert analyzer is not None
    assert [d.message for d in analyzer.reporter.diagnostics if d.code == "W1001"] == []


def test_w1001_diagnostic_points_at_name_and_has_rename_quickfix():
    lsp_server, ls = _lsp_server("")
    if lsp_server is None:
        return
    source = "def f() -> int:\n    int unused = 1\n    return 0\n"
    uri = "file:///tmp/w1001.cpy"
    ls.workspace.get_text_document = lambda _uri: SimpleNamespace(source=source)
    diagnostics = lsp_server._analyze_bundle(source)[4]
    warning = next(d for d in diagnostics if d.code == "W1001")
    assert (warning.range.start.line, warning.range.start.character) == (1, 8)
    assert (warning.range.end.line, warning.range.end.character) == (1, 14)
    assert "Help: read it, remove it" in warning.message
    assert "rename it to `_unused`" in warning.message

    params = SimpleNamespace(
        text_document=SimpleNamespace(uri=uri), range=warning.range
    )
    actions = lsp_server.code_action(ls, params) or []
    rename = next(a for a in actions if a.title == "Rename to `_unused`")
    edit = rename.edit.changes[uri][0]
    assert (edit.range.start.character, edit.range.end.character) == (8, 14)
    assert edit.new_text == "_unused"


def test_undeclared_call_suggests_close_function_name():
    source = """def total() -> int:
    return 7

def main() -> int:
    return totl()
"""
    try:
        parse_and_analyze(source, enable_extensions=False)
    except CpyteCompileError as exc:
        message = str(exc)
    else:
        raise AssertionError("undeclared call was not rejected")
    assert "did you mean `total`?" in message
    assert "call target must be a function defined in scope" in message


def test_lsp_completion_prefix_at_cursor_and_call_snippet():
    lsp_server, ls = _lsp_server("")
    if lsp_server is None:
        return
    source = """class Thing:
    int value

def add(a: int, b: int) -> int:
    return a + b

def main() -> int:
    Thing* p = new Th
    int x = ad
    return x
"""
    ls.workspace.get_text_document = lambda _uri: SimpleNamespace(source=source)
    type_items = _complete(lsp_server, ls, 7, len("    Thing* p = new Th"))
    assert [item.label for item in type_items] == ["Thing"]

    expression_items = _complete(lsp_server, ls, 8, len("    int x = ad"))
    add = next(item for item in expression_items if item.label == "add")
    assert add.insert_text == "add(${1:a},${2:b})"


def test_lsp_completion_resolves_member_and_call_chains():
    lsp_server, _ = _lsp_server("")
    if lsp_server is None:
        return
    template = """class Inner:
    int value
    def show(self: Inner*) -> int:
        return self.value

class Outer:
    Inner* inner
    def get(self: Outer*) -> Inner*:
        return self.inner

def make() -> Outer*:
    return new Outer()

def main() -> int:
    Outer* o = new Outer()
    {expression}
    return 0
"""

    def items_for(expression):
        source = template.format(expression=expression)
        server, ls = _lsp_server(source)
        return _complete(server, ls, 15, len("    " + expression))

    field_items = items_for("o.inner.va")
    value = next(item for item in field_items if item.label == "value")
    assert value.detail == "field: int"

    call_items = items_for("o.get().")
    by_label = {item.label: item for item in call_items}
    assert set(by_label) == {"value", "show"}
    assert by_label["show"].insert_text == "show()"

    function_items = items_for("make().ge")
    get = next(item for item in function_items if item.label == "get")
    assert get.insert_text == "get()"


def test_lsp_bare_and_quoted_import_completions():
    lsp_server, _ = _lsp_server("")
    if lsp_server is None:
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "modules")
        _write_cpm_package(root, os.path.join("@std", "lspdemo"), "lspdemo", "1.0", "")

        def complete(source):
            server, ls = _lsp_server(source)
            with patch("cpyte.lsp_server.cpm_module_roots", lambda *_a, **_k: [root]):
                return _complete(server, ls, 0, len(source.rstrip("\n")))

        bare = complete("import std.\n")
        module = next(item for item in bare if item.label == "std.lspdemo")
        assert module.text_edit.new_text == "std.lspdemo"

        partial = complete("import std.lsp\n")
        assert any(item.label == "std.lspdemo" for item in partial)

        quoted = complete('import "@std/l\n')
        path = next(item for item in quoted if item.label == "@std/lspdemo/")
        assert path.insert_text == "lspdemo/"


def test_lsp_hover_renders_decorators_as_source_text():
    lsp_server, ls = _lsp_server("")
    if lsp_server is None:
        return
    source = """def timer(n int) -> decorated:
    code()
    result = result + n

@timer(10)
def compute() -> int:
    return 42
"""
    ls.workspace.get_text_document = lambda _uri: SimpleNamespace(source=source)
    params = SimpleNamespace(
        text_document=SimpleNamespace(uri="file:///tmp/decorator.cpy"),
        position=SimpleNamespace(line=5, character=5),
    )
    hover = lsp_server.hover(ls, params)
    content = getattr(getattr(hover, "contents", None), "value", "")
    assert "decorators: @timer(10)" in content
    assert "Variable(" not in content


def test_compound_index_assignment_evaluates_index_once():
    ir = compile_program(
        "def idx() -> int:\n"
        "    return 0\n"
        "public main() -> int:\n"
        "    int[2] values\n"
        "    values[idx()] += 1\n"
        "    return 0\n"
    )
    assert ir.count('call i32 @"idx"()') == 1


def test_zero_multiplication_preserves_call_side_effects():
    ir = compile_program(
        "def side() -> int:\n"
        "    print(7)\n"
        "    return 3\n"
        "public main() -> int:\n"
        "    return 0 * side()\n"
    )
    assert ir.count('call i32 @"side"()') == 1


def test_logical_constants_short_circuit_without_duplicate_calls():
    ir = compile_program(
        "def side() -> int:\n"
        "    return 1\n"
        "public main() -> int:\n"
        "    print(0 and side())\n"
        "    print(1 and side())\n"
        "    print(1 or side())\n"
        "    print(0 or side())\n"
        "    return 0\n"
    )
    # Only the two reachable RHS expressions should remain in the IR.
    assert ir.count('call i32 @"side"()') == 2


def test_string_concat_uses_native_memcpy_intrinsic():
    ir = compile_program(
        "def prefix(s: str) -> str:\n"
        '    return "prefix" + s\n'
        "public main() -> int:\n"
        '    print(prefix("x"))\n'
        "    return 0\n"
    )
    assert "llvm.memcpy" in ir
    assert "str_concat_const_gc" not in ir


def test_gc_manages_compiler_generated_arrays():
    ir = compile_program(
        "public main() -> int:\n"
        "    int[] values = new int[4]\n"
        "    append(values, 9)\n"
        "    return values[0]\n"
    )
    assert 'call i8* @"gc_array_alloc"' in ir
    assert 'call i8* @"gc_array_reserve"' in ir


def test_counted_loop_unrolling_preserves_integer_wraparound():
    ir = compile_program(
        "public main() -> int:\n"
        "    int i = 2147483647\n"
        "    while i <= 2147483647:\n"
        "        i = i + 1\n"
        "    return i\n"
    )
    assert "while.cond:" in ir
    assert "while.body:" in ir


def test_mul_power_of_two_strength_reduction_never_shifts_out_of_range():
    # ``x * (2**k ± 1)`` and ``x * 2**k`` are lowered to shifts. When ``k``
    # reaches the operand's bit width the shifted term is 0 modulo the type,
    # so the reduction must fall back to ``±x`` / ``0`` instead of emitting
    # ``shl iN %x, k`` with ``k >= N`` (an LLVM poison value). All the
    # multipliers below used to hit that path.
    ir = compile_program(
        "def by_pow2(x: int) -> int:\n"
        "    return x * 4294967296\n"  # 2**32 -> 0
        "def by_minus1(x: int) -> int:\n"
        "    return x * 4294967295\n"  # 2**32 - 1 -> -x
        "def by_plus1(x: int) -> int:\n"
        "    return x * 4294967297\n"  # 2**32 + 1 -> x
        "def by_valid(x: int) -> int:\n"
        "    return x * 2147483649\n"  # 2**31 + 1 -> valid shl by 31
        "public main() -> int:\n"
        "    return by_valid(3)\n"
    )
    for width, amount in re.findall(r"shl i(\d+) %[^,]+, (\d+)", ir):
        assert int(amount) < int(width), f"out-of-range shl i{width} by {amount}"
    # The k < width cases must still reduce to shifts, not be dropped.
    assert re.search(r"shl i32 %[^,]+, 31", ir)
    # 2**k - 1 becomes a plain negation at i32 width.
    assert "sub i32 0, %" in ir


def test_auto_type_inference_compiles():
    # `auto` infers its type from the initializer / return value; semantic
    # stamps the concrete type onto the AST before codegen, so these programs
    # lower to valid IR (an unresolved `auto` would fail llvm_type).
    ir = compile_program(
        "struct P:\n"
        "    int x\n"
        "class C:\n"
        "    int n\n"
        "    def __init__(n: int):\n"
        "        this.n = n\n"
        "    def get() -> auto:\n"
        "        return this.n\n"
        "def add(a: int, b: int) -> auto:\n"
        "    return a + b\n"
        "public def main() -> int:\n"
        "    auto i = 5\n"
        "    auto d = 3.5\n"
        '    auto s = "hi"\n'
        "    auto p = new P\n"
        "    auto c = new C(7)\n"
        "    auto t = add(1, 2)\n"
        "    print(i)\n"
        "    print(d)\n"
        "    print(s)\n"
        "    print(p.x)\n"
        "    print(c.get())\n"
        "    print(t)\n"
        "    return 0\n"
    )
    assert 'define i32 @"main"' in ir
    assert 'define i32 @"C.get"' in ir


def test_auto_inference_errors_are_diagnostics():
    invalid_programs = (
        (
            "public def main() -> int:\n    auto y\n    return 0\n",
            "needs an initializer",
        ),
        (
            (
                "def f(a: int) -> auto:\n"
                "    if a:\n"
                "        return 1\n"
                '    return "x"\n'
                "public def main() -> int:\n    return f(1)\n"
            ),
            "conflicting return types",
        ),
        (
            "struct S:\n    auto x\npublic def main() -> int:\n    return 0\n",
            "struct fields have no initializer",
        ),
        (
            "class C:\n    auto n\npublic def main() -> int:\n    return 0\n",
            "class fields have no initializer",
        ),
        (
            (
                "def f(x: auto) -> int:\n    return 0\n"
                "public def main() -> int:\n    return 0\n"
            ),
            "parameters have no initializer",
        ),
        (
            (
                "def nothing() -> void:\n    return\n"
                "public def main() -> int:\n"
                "    auto z = nothing()\n    return 0\n"
            ),
            "has no concrete type",
        ),
        (
            "public def main() -> int:\n    auto w = (auto)5\n    return 0\n",
            "cannot be used as a cast target",
        ),
    )
    for source, needle in invalid_programs:
        try:
            parse_and_analyze(source, enable_extensions=False)
        except CpyteCompileError as exc:
            assert needle in str(exc), f"{needle!r} not in:\n{exc}"
            continue
        raise AssertionError(f"invalid `auto` program was accepted:\n{source}")


def test_sef_checker_rejects_truncated_relocation_records():
    data = bytearray(
        sef.pack_segments(
            [
                {"type": "text", "data": b"\0" * 4},
                {"type": sef.SEG_RELOC, "data": b"\0" * 12},
            ],
            entry=0,
            flags=sef.SEF_FLAG_DYNAMIC,
        )
    )
    reloc_size_offset = sef.HEADER_SIZE + sef.SEGMENT_SIZE + 8
    size = struct.unpack_from("<I", data, reloc_size_offset)[0]
    data.append(0)
    struct.pack_into("<I", data, reloc_size_offset, size + 1)

    findings = sef.check(bytes(data))
    assert any(
        level == "fail" and "RELOC" in message and "multiple of 12" in message
        for level, message in findings
    )


def test_optimizer_pipeline_and_loop_execution():
    ir = """
        define i64 @accumulate(i64 %n, ptr %count) {
        entry:
            store i64 0, ptr %count
            br label %condition
        condition:
            %i = phi i64 [0, %entry], [%next, %backedge]
            %sum = phi i64 [0, %entry], [%total, %backedge]
            %more = icmp slt i64 %i, %n
            br i1 %more, label %body, label %exit
        body:
            %product = mul i64 %i, 17
            %offset = add i64 %product, 3
            %value = srem i64 %offset, 97
            %total = add i64 %sum, %value
            %next = add i64 %i, 1
            store i64 %next, ptr %count
            %stop = icmp eq i64 %next, 113
            br i1 %stop, label %early, label %backedge
        backedge:
            br label %condition
        early:
            ret i64 %total
        exit:
            ret i64 %sum
        }
    """
    cases = (
        (0, False, 0, 0, 0),
        (1, False, 1, 0, 0),
        (2, False, 1, 0, 1),
        (3, False, 2, 1, 2),
        (0, True, 1, 1, 0),
        (2, True, 1, 1, 1),
        (3, True, 1, 1, 1),
    )
    for level, size, defaults, customs, functions in cases:
        mod = llvm.parse_assembly(ir)
        mod.verify()
        with (
            patch.object(
                llvm.PassBuilder,
                "getModulePassManager",
                autospec=True,
                side_effect=llvm.PassBuilder.getModulePassManager,
            ) as default_pipeline,
            patch.object(
                llvm,
                "create_new_module_pass_manager",
                wraps=llvm.create_new_module_pass_manager,
            ) as custom_pipeline,
            patch.object(
                llvm.PassBuilder,
                "getFunctionPassManager",
                autospec=True,
                side_effect=llvm.PassBuilder.getFunctionPassManager,
            ) as function_pipeline,
            patch(
                "cpyte.extension_hooks.get_global_hook_registry",
                return_value=SimpleNamespace(get=lambda stage: []),
            ),
        ):
            compiling.optimize(mod, level, opt_size=size)
            assert default_pipeline.call_count == defaults, (level, size)
            assert custom_pipeline.call_count == customs, (level, size)
            assert function_pipeline.call_count == functions, (level, size)
        mod.verify()
        with llvm.create_mcjit_compiler(
            mod, compiling.make_target_machine(opt=level)
        ) as engine:
            engine.finalize_object()
            accumulate = ctypes.CFUNCTYPE(
                ctypes.c_int64, ctypes.c_int64, ctypes.POINTER(ctypes.c_int64)
            )(engine.get_function_address("accumulate"))
            for n in (-1, 0, 1, 17, 112, 113, 114, 1000):
                count = ctypes.c_int64(-1)
                iterations = min(max(n, 0), 113)
                expected = sum((i * 17 + 3) % 97 for i in range(iterations))
                assert accumulate(n, ctypes.byref(count)) == expected, (level, size, n)
                assert count.value == iterations, (level, size, n)


def test_optimized_runtime_cache_revision():
    content = b"int answer(void) { return 42; }\n"
    triple = compiling.host_target().triple
    key = hashlib.sha1(content + triple.encode() + b"-O0").hexdigest()
    raw_ir = "; raw runtime\ndefine i32 @answer() { ret i32 42 }\n"
    legacy_ir = "; old optimizer\ndefine i32 @answer() { ret i32 1 }\n"
    with tempfile.TemporaryDirectory() as root:
        src = Path(root) / "runtime.c"
        src.write_bytes(content)
        cache = Path(root) / "cpyte_rtcache"
        cache.mkdir()
        raw_path = cache / (key + ".ll")
        raw_path.write_text(raw_ir)
        legacy_path = cache / (key + ".opt3o0.ll")
        legacy_path.write_text(legacy_ir)
        with (
            patch("tempfile.gettempdir", return_value=root),
            patch.object(
                compiling.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=raw_ir),
            ) as clang,
            patch.object(compiling, "optimize", wraps=compiling.optimize) as optimize,
        ):
            for level in (None, 0):
                result, error = compiling._cached_c_ir(
                    "clang", str(src), triple, jit_opt_level=level
                )
                assert result == raw_ir and error is None
            clang.assert_not_called()
            optimize.assert_not_called()
            for level, size in ((3, False), (2, False), (3, True)):
                result, error = compiling._cached_c_ir(
                    "clang",
                    str(src),
                    triple,
                    jit_opt_level=level,
                    jit_opt_size=size,
                )
                assert error is None and result not in (raw_ir, legacy_ir)
                llvm.parse_assembly(result).verify()
                optimize.assert_called_with(
                    optimize.call_args.args[0], level, opt_size=size
                )
                assert "ret i32 42" in result
                suffix = (
                    f".opt{level}o{int(size)}.r{compiling._OPTIMIZER_CACHE_REVISION}.ll"
                )
                assert (cache / (key + suffix)).read_text() == result
                calls = clang.call_count, optimize.call_count
                warm, error = compiling._cached_c_ir(
                    "clang",
                    str(src),
                    triple,
                    jit_opt_level=level,
                    jit_opt_size=size,
                )
                assert error is None and warm == result
                assert (clang.call_count, optimize.call_count) == calls
            assert clang.call_count == optimize.call_count == 3
            with patch.object(
                compiling,
                "_OPTIMIZER_CACHE_REVISION",
                compiling._OPTIMIZER_CACHE_REVISION + 1,
            ):
                compiling._cached_c_ir("clang", str(src), triple, jit_opt_level=3)
            assert clang.call_count == optimize.call_count == 4
        assert raw_path.read_text() == raw_ir
        assert legacy_path.read_text() == legacy_ir


def test_clang_special_float_constants_are_parseable():
    """Newer clang prints `+qnan`/`-qnan`/`+inf`/`-inf`/`+snan`/`-snan`.

    llvmlite's bundled LLVM parser only accepts hexadecimal bit patterns, so
    clang -emit-llvm output containing a NaN/inf constant used to fail the JIT
    with `expected value token` (seen as `phi double [ +qnan, ... ]`).
    `_remove_probe_stack_ir` must rewrite every special token while leaving
    string literals untouched.
    """
    from cpyte.generate_bc import _remove_probe_stack_ir

    ir = (
        "; clang -emit-llvm output\n"
        '@label = private constant [13 x i8] c"double +qnan\\00"\n'
        "define double @nan_d() {\n  ret double +qnan\n}\n"
        "define float @nan_f() {\n  ret float -qnan\n}\n"
        "define double @inf_d() {\n  ret double +inf\n}\n"
        "define float @inf_f() {\n  ret float -inf\n}\n"
        "define double @snan_d() {\n  ret double +snan\n}\n"
        "define float @snan_f() {\n  ret float -snan\n}\n"
        "define half @snan_h() {\n  ret half +snan\n}\n"
        "define bfloat @snan_bf() {\n  ret bfloat -snan\n}\n"
        "define x86_fp80 @nan_x() {\n  ret x86_fp80 +qnan\n}\n"
        "define x86_fp80 @inf_x() {\n  ret x86_fp80 -inf\n}\n"
        "define fp128 @snan_q() {\n  ret fp128 +snan\n}\n"
        "define double @phi_d(i1 %c) {\n"
        "entry:\n  br i1 %c, label %a, label %b\n"
        "a:\n  br label %join\n"
        "b:\n  br label %join\n"
        "join:\n"
        "  %r = phi double [ 0.000000e+00, %a ], [ +qnan, %b ]\n"
        "  ret double %r\n"
        "}\n"
        "define float @phi_f(i1 %c) {\n"
        "entry:\n  br i1 %c, label %a, label %b\n"
        "a:\n  br label %join\n"
        "b:\n  br label %join\n"
        "join:\n"
        "  %r = phi float [ 0.000000e+00, %a ], [ +snan, %b ]\n"
        "  ret float %r\n"
        "}\n"
        "define x86_fp80 @phi_x(i1 %c) {\n"
        "entry:\n  br i1 %c, label %a, label %b\n"
        "a:\n  br label %join\n"
        "b:\n  br label %join\n"
        "join:\n"
        "  %r = phi x86_fp80 [ 0xK3FFF8000000000000000, %a ], [ +qnan, %b ]\n"
        "  ret x86_fp80 %r\n"
        "}\n"
    )
    rewritten = _remove_probe_stack_ir(ir)
    for type_name in (
        "double",
        "float",
        "half",
        "bfloat",
        "x86_fp80",
        "fp128",
    ):
        for token in ("+qnan", "-qnan", "+inf", "-inf", "+snan", "-snan"):
            assert f"ret {type_name} {token}" not in rewritten, (type_name, token)
    # No special token may survive outside a quoted string.
    unquoted = "".join(rewritten.split('"')[::2])
    for token in ("+qnan", "-qnan", "+inf", "-inf", "+snan", "-snan"):
        assert token not in unquoted, token
    # String contents must survive verbatim.
    assert 'c"double +qnan\\00"' in rewritten
    assert "ret double 0x7FF8000000000000" in rewritten
    assert "ret float 0xFFF8000000000000" in rewritten
    assert "ret double 0x7FF0000000000000" in rewritten
    assert "ret float 0xFFF0000000000000" in rewritten
    # A signalling NaN payload must fit the declared type exactly.
    assert "ret double 0x7FF0000000000001" in rewritten
    assert "ret float 0xFFF0000020000000" in rewritten
    assert "ret half 0x7FF0040000000000" in rewritten
    assert "ret bfloat 0xFFF0200000000000" in rewritten
    assert "ret x86_fp80 0xK7FFFC0000000000000000" in rewritten
    assert "ret x86_fp80 0xKFFFF8000000000000000" in rewritten
    assert "ret fp128 0xL7FFF0000000000000000000000000001" in rewritten
    # The type of a later phi entry comes from the phi itself.
    assert "phi double [ 0.000000e+00, %a ], [ 0x7FF8000000000000, %b ]" in rewritten
    assert "phi float [ 0.000000e+00, %a ], [ 0x7FF0000020000000, %b ]" in rewritten
    assert (
        "phi x86_fp80 [ 0xK3FFF8000000000000000, %a ], "
        "[ 0xK7FFFC0000000000000000, %b ]" in rewritten
    )
    llvm.parse_assembly(rewritten).verify()


def test_linker_object_cache_reuses_and_invalidates():
    """AOT runtime objects are cached by content, compiler and flags.

    `cpy build` used to recompile runtime.c/gc_runtime.c/runpy_runtime.c on
    every invocation. Repeat builds should reuse the identical object, while a
    changed source, a changed flag set or the opt-out env var must recompile.
    """
    import shutil

    from cpyte import linker as linker_mod

    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        return
    real_run = linker_mod.subprocess.run
    with tempfile.TemporaryDirectory() as root:
        header = Path(root) / "tiny.h"
        header.write_text("static int tiny_bias(void){return 1;}\n")
        src = Path(root) / "tiny.c"
        src.write_text(
            '#include "tiny.h"\nint tiny_add(int a, int b){return a+b+tiny_bias();}\n'
        )
        cache_dir = os.path.join(root, "objcache")
        env = {"CPYTE_OBJCACHE_DIR": cache_dir}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("CPYTE_NO_OBJCACHE", None)
            linker = linker_mod.Linker(cc)
            calls = []

            def counting_run(*args, **kwargs):
                calls.append(args)
                return real_run(*args, **kwargs)

            with patch.object(linker_mod.subprocess, "run", side_effect=counting_run):
                first = os.path.join(root, "a.o")
                linker.compile_c(str(src), output=first, opt_level=2, cache=True)
                assert os.path.getsize(first) > 0
                assert len(calls) == 1

                # same content + flags -> served from cache, no compiler call
                second = os.path.join(root, "b.o")
                linker.compile_c(str(src), output=second, opt_level=2, cache=True)
                assert len(calls) == 1
                assert Path(first).read_bytes() == Path(second).read_bytes()

                # different optimization level -> separate cache entry
                linker.compile_c(
                    str(src),
                    output=os.path.join(root, "c.o"),
                    opt_level=1,
                    cache=True,
                )
                assert len(calls) == 2

                # edited source -> recompiled
                src.write_text(
                    '#include "tiny.h"\n'
                    "int tiny_sub(int a, int b){return a-b-tiny_bias();}\n"
                )
                linker.compile_c(
                    str(src),
                    output=os.path.join(root, "d.o"),
                    opt_level=2,
                    cache=True,
                )
                assert len(calls) == 3

                # edited quoted include -> recompiled (gc_runtime.c pulls in
                # ugc.h / gc_runtime_addition.c the same way)
                header.write_text("static int tiny_bias(void){return 2;}\n")
                linker.compile_c(
                    str(src),
                    output=os.path.join(root, "d2.o"),
                    opt_level=2,
                    cache=True,
                )
                assert len(calls) == 4

                # angle-bracket project headers resolve through -I and are
                # tracked too (system headers are intentionally not followed)
                src2 = Path(root) / "tiny2.c"
                src2.write_text(
                    "#include <tiny.h>\n"
                    "int tiny_mul(int a, int b){return a*b*tiny_bias();}\n"
                )
                inc = f"-I{root}"
                linker.compile_c(
                    str(src2),
                    output=os.path.join(root, "f.o"),
                    opt_level=2,
                    extra_flags=(inc,),
                    cache=True,
                )
                assert len(calls) == 5
                linker.compile_c(
                    str(src2),
                    output=os.path.join(root, "f2.o"),
                    opt_level=2,
                    extra_flags=(inc,),
                    cache=True,
                )
                assert len(calls) == 5
                header.write_text("static int tiny_bias(void){return 3;}\n")
                linker.compile_c(
                    str(src2),
                    output=os.path.join(root, "f3.o"),
                    opt_level=2,
                    extra_flags=(inc,),
                    cache=True,
                )
                assert len(calls) == 6

                # opt-out env disables the cache
                os.environ["CPYTE_NO_OBJCACHE"] = "1"
                try:
                    linker.compile_c(
                        str(src2),
                        output=os.path.join(root, "e.o"),
                        opt_level=2,
                        extra_flags=(inc,),
                        cache=True,
                    )
                finally:
                    del os.environ["CPYTE_NO_OBJCACHE"]
                assert len(calls) == 7

            entries = [p for p in Path(cache_dir).iterdir() if p.suffix == ".o"]
            assert len(entries) >= 2
            assert not list(Path(cache_dir).glob(".tmp-*"))


def test_binary_operators_associate_left_except_power():
    """Same-precedence chains must fold left; only ``**`` folds right.

    The recursive Pratt parser used to pass the operator's own precedence to
    its right-hand side, so ``a - b + c`` built ``a - (b + c)``. The iterative
    deep-expression fallback already added the ``+ 1``, which meant the two
    parsers produced different trees for the same source.
    """
    from cpyte.astparse import BinOp, parse_expression
    from cpyte.lexar import Lexer

    def shape(src):
        """(left op right) written back out as a string."""

        def render(node):
            if isinstance(node, BinOp):
                return f"({render(node.left)} {node.op.name} {render(node.right)})"
            return getattr(node, "name", None) or getattr(node, "value", None)

        return render(parse_expression(Lexer(src).tokens, 0)[0])

    assert shape("a - b + c") == "((a MINUS b) PLUS c)"
    assert shape("a - b - c") == "((a MINUS b) MINUS c)"
    assert shape("a * b / c") == "((a STAR b) SLASH c)"
    assert shape("a / b * c") == "((a SLASH b) STAR c)"
    assert shape("a - b + c - d") == "(((a MINUS b) PLUS c) MINUS d)"
    assert shape("1 << 3 >> 2") == "((1 SHL 3) SHR 2)"

    # precedence still dominates associativity
    assert shape("a - b * c") == "(a MINUS (b STAR c))"
    assert shape("a + b | c") == "((a PLUS b) PIPE c)"

    # `**` is the one right-associative operator
    assert shape("2 ** 3 ** 2") == "(2 POW (3 POW 2))"

    # the recursive and iterative parsers must agree on associativity
    from cpyte.astparse import _parse_expr_iterative

    deep = "(" * 200 + "a - b + c" + ")" * 200
    deep_tokens = Lexer(deep).tokens
    # start inside the run of parens, at the first token of the inner expression
    offset = next(
        i for i, t in enumerate(deep_tokens) if getattr(t, "value", None) == "a"
    )
    iterative = _parse_expr_iterative(deep_tokens, offset, 0)[0]

    def render(node):
        if isinstance(node, BinOp):
            return f"({render(node.left)} {node.op.name} {render(node.right)})"
        return getattr(node, "name", None) or getattr(node, "value", None)

    assert render(iterative) == "((a MINUS b) PLUS c)"


def test_top_level_globals_are_module_globals():
    # A top-level NON-const variable must become an LLVM module global so a
    # function body (emitted before `main`'s top-level statements) can read and
    # write it. It used to be folded into `main` as an alloca, so a function
    # referencing it failed codegen with `Undefined variable`.
    ir = compile_program(
        "int G = 5\n"
        "\n"
        "def read_g() -> int:\n"
        "    return G\n"
        "\n"
        "def set_g(v int) -> void:\n"
        "    G = v\n"
        "\n"
        "def main() -> int:\n"
        "    return read_g()\n"
    )
    assert '@"__global_G" = global i32 0' in ir
    # The initializer still runs in `main` (store into the global) ...
    assert 'store i32 5, i32* @"__global_G"' in ir
    # ... and function bodies read/write the same module global, not an alloca.
    assert 'load i32, i32* @"__global_G"' in ir
    assert 'store i32 %"v.1", i32* @"__global_G"' in ir


def test_type_aliases_and_small_integer_types_compile():
    ir = compile_program(
        "type MyInt = int\n"
        "type MyInt2 = MyInt\n"
        "type IntPtr = MyInt*\n"
        "type Small = small\n"
        "type USmall = usmall\n"
        "type Medium = medium\n"
        "type UMedium = umedium\n"
        "type Large = large\n"
        "type ULarge = ularge\n"
        "def add(a: MyInt2, b: MyInt) -> MyInt:\n"
        "    return a + b\n"
        "MyInt g = 3\n"
        "IntPtr p = &g\n"
        "bit b = 1\n"
        "ubit ub = 1\n"
        "byte by = -5\n"
        "ubyte uby = 250\n"
        "short sh = -300\n"
        "ushort ush = 65000\n"
        "small sm = -300\n"
        "usmall usm = 65000\n"
        "medium med = -50000\n"
        "umedium umed = 4000000000\n"
        "uint ui = 4000000000\n"
        "int8 i8 = -120\n"
        "int16 i16 = -1000\n"
        "int32 i32 = -50000\n"
        "long lo = 9000000000\n"
        "ulong ulo = 18000000000000000000\n"
        "large lar = 9000000000\n"
        "ularge ular = 18000000000000000000\n"
        "def main() -> MyInt:\n"
        "    return add(g, 2)\n"
    )
    assert 'define i32 @"add"' in ir
    assert 'define i32 @"main"' in ir
    for decl in (
        "global i1",
        "global i8",
        "global i16",
        "global i32",
        "global i64",
    ):
        assert decl in ir
    assert 'call void @"print_int"' not in ir  # no prints in this program


def test_formatter_preserves_list_and_keyword_arguments():
    source = (
        "def f(a: int = 1, b: int = 2) -> int:\n"
        "    return a + b\n"
        "\n"
        "class Empty:\n"
        "    pass\n"
        "\n"
        "f(b=2, a=[1][0])\n"
    )
    result = format_source(source)
    assert not result.errors, result.errors
    assert "a: int = 1" in result.formatted
    assert "class Empty:\n    pass" in result.formatted
    assert format_source(result.formatted).formatted == result.formatted


def test_type_alias_rejects_non_type_targets():
    from cpyte.semantic_analasis import SemanticAnalyzer

    for src, expected in (
        ("int x = 5\ntype Bad = x\n", "is not a type"),
        ("type A = B\ntype B = A\nA x = 3\n", "cyclic type alias"),
        ("type Bad = auto\n", "`auto` cannot be used"),
    ):
        analyzer = SemanticAnalyzer(src)
        ok = analyzer.analyze(parse_file(Lexer(src).get_tokens())[0])
        assert not ok
        msgs = [d.message for d in analyzer.reporter.diagnostics]
        assert any(expected in m for m in msgs), (src, msgs)


def test_functionptr_declaration_and_indirect_call():
    src = """
def add(a: int, b: int) -> int:
    return a + b

def main() -> int:
    functionptr (*c)(int, int) -> int = add
    c = add
    return c(3, 4) + (*c)(5, 6)
"""
    ir = compile_program(src)
    assert "alloca i32 (i32, i32)*" in ir
    assert "call i32 %" in ir
    assert format_source(src).errors == []

    # The declared signature must match the target function.
    from cpyte.semantic_analasis import SemanticAnalyzer

    bad = src.replace(
        "functionptr (*c)(int, int) -> int = add",
        "functionptr (*c)(int, str) -> int = add",
    )
    analyzer = SemanticAnalyzer(bad)
    assert not analyzer.analyze(parse_file(Lexer(bad).get_tokens())[0])
    assert any(
        "cannot be initialized with" in d.message for d in analyzer.reporter.diagnostics
    )


def test_functionptr_named_args_in_args_section():
    src = """
def add(a: int, b: int) -> int:
    return a + b

struct Callbacks:
    functionptr (*binary)(left: int, right: int) -> int

def main() -> int:
    functionptr (*c)(left: int, right: int) -> int = add
    *void sugar = (*add)(lhs: int, rhs: int) -> int
    Callbacks* table = new Callbacks
    table.binary = add
    return c(3, 4) + sugar(5, 6) + table.binary(7, 8)
"""
    ir = compile_program(src)
    assert "alloca i32 (i32, i32)*" in ir
    formatted = format_source(src)
    assert formatted.errors == [], formatted.errors
    for line in (
        "functionptr (*c)(left: int, right: int) -> int = add",
        "(*add)(lhs: int, rhs: int) -> int",
        "functionptr (*binary)(left: int, right: int) -> int",
    ):
        assert line in formatted.formatted, formatted.formatted
    assert format_source(formatted.formatted).errors == []

    from cpyte.semantic_analasis import SemanticAnalyzer

    bad = src.replace(
        "(left: int, right: int) -> int = add", "(left: int, right: str) -> int = add"
    )
    analyzer = SemanticAnalyzer(bad)
    assert not analyzer.analyze(parse_file(Lexer(bad).get_tokens())[0])
    assert any(
        "cannot be initialized with" in d.message for d in analyzer.reporter.diagnostics
    )


def test_lsp_functionptr_named_args_hover_and_signature():
    try:
        from types import SimpleNamespace
        from lsprotocol import types as lsp
        from cpyte import lsp_server
    except Exception:
        return

    src = """def add(a: int, b: int) -> int:
    return a + b

struct Callbacks:
    functionptr (*binary)(left: int, right: int) -> int

def main() -> int:
    functionptr (*c)(left: int, right: int) -> int = add
    Callbacks* cb = new Callbacks
    cb.binary = add
    c(1, 2)
    cb.binary(3, 4)
    return 0
"""

    class FakeServer:
        workspace_root = None
        _analysis_cache = {}
        _pending_analysis = {}
        _analysis_generation = {}
        _analysis_locks = {}

        def __init__(self):
            self.workspace = SimpleNamespace(get_text_document=self.get_text_document)

        def get_text_document(self, uri):
            return SimpleNamespace(source=src, uri=uri)

    ls = FakeServer()
    uri = "file:///tmp/fnptr_lsp.cpy"

    # Hover on local fnptr variable `c`.
    hover = lsp_server.hover(
        ls,
        lsp.HoverParams(
            text_document=lsp.TextDocumentIdentifier(uri=uri),
            position=lsp.Position(line=10, character=4),
        ),
    )
    assert hover is not None
    assert "c(left: int, right: int) -> int" in hover.contents.value
    assert "function pointer" in hover.contents.value

    # Hover on fnptr struct field `cb.binary`.
    hover = lsp_server.hover(
        ls,
        lsp.HoverParams(
            text_document=lsp.TextDocumentIdentifier(uri=uri),
            position=lsp.Position(line=9, character=8),
        ),
    )
    assert hover is not None
    assert "binary(left: int, right: int) -> int" in hover.contents.value

    # Signature help on direct fnptr call.
    sig = lsp_server.signature_help(
        ls,
        lsp.SignatureHelpParams(
            text_document=lsp.TextDocumentIdentifier(uri=uri),
            position=lsp.Position(line=10, character=6),
            context=None,
        ),
    )
    assert sig is not None
    assert sig.signatures[0].label == "c(left: int, right: int) -> int"
    assert [p.label for p in sig.signatures[0].parameters] == ["left", "right"]

    # Signature help on member fnptr call.
    line = src.splitlines()[11]
    sig = lsp_server.signature_help(
        ls,
        lsp.SignatureHelpParams(
            text_document=lsp.TextDocumentIdentifier(uri=uri),
            position=lsp.Position(line=11, character=line.find("(") + 1),
            context=None,
        ),
    )
    assert sig is not None
    assert sig.signatures[0].label == "binary(left: int, right: int) -> int"
    assert [p.label for p in sig.signatures[0].parameters] == ["left", "right"]

def test_union_and_fixed_array_field_codegen():
    src = """
union U:
    int i
    int j

struct Buf:
    int data[4]
    int n

def main() -> int:
    U u
    u.i = 42
    Buf b
    b.n = 3
    b.data[0] = 7
    b.data[1] = b.data[0] + b.n
    return u.i + b.data[1]
"""
    ir = compile_program(src)
    assert "getelementptr" in ir



def test_uefi_abi_and_entry_emission():
    src = """#uefi

def bump(x: int) -> int:
    return x + 1

def main() -> int:
    functionptr (*f)(int) -> int = bump
    uefi_print("HELLO")
    return f(41) + EFI_SUCCESS
"""
    from cpyte import mainpie

    src, uefi = mainpie._detect_uefi(src)
    assert uefi
    parsed, generics = mainpie._compile(
        src, uefi=True, no_gc=True, enable_extensions=False
    )
    module, _ = mainpie._emit(
        parsed,
        generic_instantiations=generics,
        no_userspace=True,
        no_gc=True,
        uefi=True,
        enable_extensions=False,
    )
    ir = str(module)
    llvm.parse_assembly(ir).verify()
    assert 'define win64cc i32 @"efi_main"' in ir
    assert '@"__cpyte_uefi_image"' in ir and '@"__cpyte_uefi_system_table"' in ir
    assert "call win64cc" in ir
    assert '@"uefi_print"' in ir and '@"uefi_exit_boot_services"' in ir
    assert "printf" not in ir and '@"gc_init"' not in ir
    assert format_source(src).errors == []

def test_functionptr_varargs_marker_parses():
    src = """
def add(a: int) -> int:
    return a

def main() -> int:
    functionptr (*p)(a: int, ...) -> int = add
    return p(1)
"""
    ir = compile_program(src)
    assert "alloca i32 (i32, ...)*" in ir or "alloca i32 (i32)*" in ir
    formatted = format_source(src)
    assert formatted.errors == [], formatted.errors
    assert "functionptr" in formatted.formatted



def test_union_fixed_array_and_bitfield_codegen():
    src = """
union U:
    int i
    int j

struct Buf:
    int data[4]
    int n

struct Bits:
    uint32 a : 3
    uint32 b : 5
    uint32 c : 8

def main() -> int:
    U u
    u.i = 42
    Buf b
    b.n = 3
    b.data[0] = 7
    b.data[1] = b.data[0] + b.n
    Bits bits
    bits.a = 5
    bits.b = 17
    bits.c = bits.a + bits.b
    return u.i + b.data[1] + bits.c
"""
    ir = compile_program(src)
    llvm.parse_assembly(ir).verify()
    # union stores through same base pointer; fixed array uses gep; bitfields use shifts/masks
    assert "getelementptr" in ir
    assert "and i32" in ir or "shl i32" in ir


def test_lsp_cached_sdk_probes_and_parse_only_handlers():
    try:
        from cpyte import lsp_server as L
        from cpyte import semantic_analasis as S
    except ImportError:  # pragma: no cover - optional editor dependency
        return

    # Calling the helpers directly ensures their caches are populated for the
    # whole process; the LSP would otherwise spawn 3 compiler probes per edit.
    assert S._get_multiarch() == S._get_multiarch()
    assert S._get_sdk_paths() == S._get_sdk_paths()
    assert S._get_multiarch.cache_info().hits >= 1
    assert S._get_sdk_paths.cache_info().hits >= 1

    src = (
        "struct Pair:\n"
        "    int a\n"
        "    int b\n"
        "\n"
        "def main() -> int:\n"
        "    int x = 1\n"
        "    return x\n"
    )
    L._PARSE_CACHE.clear()
    ls = SimpleNamespace(
        workspace_root=None,
        _analysis_cache={},
        workspace=SimpleNamespace(
            get_text_document=lambda _uri: SimpleNamespace(source=src)
        ),
    )
    uri = "file:///tmp/parseonly.cpy"
    symbols = L.document_symbols(ls, SimpleNamespace(text_document=SimpleNamespace(uri=uri)))
    folds = L.folding_range(ls, SimpleNamespace(text_document=SimpleNamespace(uri=uri)))
    assert symbols and any(s.name == "Pair" for s in symbols)
    assert folds and any(f.start_line == 4 for f in folds)
    # Parse-only requests must never trigger full semantic analysis.
    assert uri not in ls._analysis_cache
    assert L._PARSE_CACHE


def test_lsp_single_flight_analysis_cache():
    try:
        from cpyte import lsp_server as L
    except ImportError:  # pragma: no cover - optional editor dependency
        return

    src = "def main() -> int:\n    return 0\n"
    ls = SimpleNamespace(
        workspace_root=None,
        _analysis_cache={},
        workspace=SimpleNamespace(
            get_text_document=lambda _uri: SimpleNamespace(source=src)
        ),
    )
    uri = "file:///tmp/singleflight.cpy"
    calls = []
    started = threading.Event()

    def slow_bundle(*args, **kwargs):
        calls.append(1)
        started.set()
        time.sleep(0.05)
        return (src, [], [], None, [], None)

    with patch.object(L, "_analyze_bundle", side_effect=slow_bundle):
        out = []
        first = threading.Thread(target=lambda: out.append(L._get_bundle(ls, uri)))
        first.start()
        assert started.wait(timeout=5)
        second = threading.Thread(target=lambda: out.append(L._get_bundle(ls, uri)))
        second.start()
        first.join(timeout=10)
        second.join(timeout=10)
    assert len(calls) == 1
    assert len(out) == 2 and out[0] is out[1]


def test_lsp_scopes_and_nested_function_ranges():
    try:
        from cpyte import lsp_server as L
    except ImportError:  # pragma: no cover - optional editor dependency
        return

    src = """class Base:
    int id
    def get(self: Base*) -> int:
        return self.id

def main() -> int:
    if true:
        int x = 1
    return 0
"""
    _, parsed, _, _ = L._analyze(src)
    # Class body ends at its last member; top-level after it is not "type".
    assert L._scope_at(parsed, 2) == "type"
    assert L._scope_at(parsed, 5) == "top"
    assert L._scope_at(parsed, 6) == "function"
    assert L._scope_at(parsed, 8) == "function"
    # Nested statements extend the containing function's range.
    assert L._find_containing_function(parsed, 9).name == "main"

    # Top-level keywords must reappear below a class body.
    ls = SimpleNamespace(
        workspace_root=None,
        _analysis_cache={},
        workspace=SimpleNamespace(
            get_text_document=lambda _uri: SimpleNamespace(source=src)
        ),
    )
    items = L.completions(ls, SimpleNamespace(
        text_document=SimpleNamespace(uri="file:///tmp/scope.cpy"),
        position=SimpleNamespace(line=4, character=0),
    )).items
    assert any(i.label == "def" for i in items)


def test_lsp_signature_help_bracket_depth_and_member_fnptr_completions():
    try:
        from cpyte import lsp_server as L
    except ImportError:  # pragma: no cover - optional editor dependency
        return

    src = """class Base:
    int inherited

class Child(Base):
    int own

struct Callbacks:
    functionptr (*binary)(left: int, right: int) -> int

def take(a: int, arr: int[3], b: int) -> int:
    return a + b

def main() -> int:
    Callbacks* cb = new Callbacks
    Child* ch = new Child
    cb.binary = take
    take(1, [2, 3, 4], 5)
    ch.in
    return 0
"""
    ls = SimpleNamespace(
        workspace_root=None,
        _analysis_cache={},
        workspace=SimpleNamespace(
            get_text_document=lambda _uri: SimpleNamespace(source=src)
        ),
    )
    uri = "file:///tmp/lspdepth.cpy"

    def pos(line, text):
        return SimpleNamespace(
            text_document=SimpleNamespace(uri=uri),
            position=SimpleNamespace(line=line, character=len(text)),
        )

    # Commas inside `[2, 3, 4]` must not advance signature-help's parameter.
    sh = L.signature_help(ls, pos(16, "    take(1, [2, 3, 4], "))
    assert sh is not None and sh.active_parameter == 2
    assert "a: int" in sh.signatures[0].label

    items = L.completions(ls, pos(15, "    cb.bi")).items
    binary = next((i for i in items if i.label == "binary"), None)
    assert binary is not None
    assert "left: int, right: int" in (binary.detail or "")
    assert "left" in (binary.insert_text or "")

    items = L.completions(ls, pos(17, "    ch.in")).items
    assert any(i.label == "inherited" for i in items)


def test_lsp_lazy_package_indexing_and_imported_ast_reuse():
    try:
        from cpyte import lsp_server as L
        from cpyte import semantic_analasis as S
        from cpyte.package_manifest import iter_cpm_version_dirs
    except ImportError:  # pragma: no cover - optional editor dependency
        return

    with tempfile.TemporaryDirectory() as tmp:
        cpm = os.path.join(tmp, ".cpm", "modules")
        os.makedirs(os.path.join(cpm, "@team"))
        for i in range(12):
            d = os.path.join(cpm, "@team", f"pkg{i}", "1.0.0")
            os.makedirs(d)
            with open(os.path.join(d, "package.json"), "w") as f:
                f.write('{"name":"pkg%d","version":"1.0.0","capabilities":{}}' % i)
            with open(os.path.join(d, "main.cpy"), "w") as f:
                f.write(f"public def pkg{i}_fn() -> int:\n    return {i}\n")

        # Filtered package iteration never inspects unrelated packages.
        found = dict(iter_cpm_version_dirs(cpm, {"pkg3"}))
        assert len(found) == 1 and found["@team/pkg3"].endswith("1.0.0")
        assert dict(iter_cpm_version_dirs(cpm, set())) == {}

        big = "\n".join(
            f"public def helper{i}(a: int) -> int:\n    return a + {i}"
            for i in range(150)
        ) + "\n"
        big_path = os.path.join(tmp, "helpers.cpy")
        with open(big_path, "w") as f:
            f.write(big)

        src = (
            "import helpers.cpy\n"
            "import team.pkg3.main\n"
            "def main() -> int:\n"
            "    return helper0(1) + pkg3_fn()\n"
        )
        assert L._source_import_packages(src) == {"pkg3"}

        L._MANIFEST_LOADED.pop(tmp, None)
        L._PARSE_CACHE.clear()
        L._load_manifest_keywords(tmp, src)
        assert L._MANIFEST_LOADED.get(tmp) == {"pkg3"}

        L._analyze_bundle(src, filepath=os.path.join(tmp, "main.cpy"), workspace_root=tmp)
        patched = src + "\n# edit\n"
        lex_calls = []
        real_get_tokens = S.Lexer.get_tokens

        def counting_get_tokens(self):
            if getattr(self, "source", None) == big:
                lex_calls.append(1)
            return real_get_tokens(self)

        with patch.object(S.Lexer, "get_tokens", counting_get_tokens):
            L._analyze_bundle(
                patched, filepath=os.path.join(tmp, "main.cpy"), workspace_root=tmp
            )
        assert not lex_calls, "unchanged imported module must not be re-lexed"

        # A new import loads only the newly needed package.
        new_src = "import team.pkg7.main\ndef main() -> int:\n    return pkg7_fn()\n"
        L._load_manifest_keywords(tmp, new_src)
        assert L._MANIFEST_LOADED.get(tmp) == {"pkg3", "pkg7"}


if __name__ == "__main__":
    test_extensions_disabled_api()
    test_runtime_hook_legacy_signature_is_supported_with_notice()
    test_hook_failures_warn_by_default_and_are_hard_in_strict_mode()
    test_missing_hook_file_is_always_a_hard_error()
    test_integer_pointer_arithmetic()
    test_imported_module_constants_and_globals_reach_codegen()
    test_typed_pointer_arithmetic_uses_gep()
    test_invalid_pointer_arithmetic_is_rejected()
    test_invalid_hex_literal_is_lexer_error()
    test_cpm_versions_use_semver_order()
    test_cpm_module_roots_include_global_and_workspace()
    test_global_cpm_import_resolves_without_workspace()
    test_workspace_cpm_package_wins_over_global_and_dot_form_imports()
    test_deep_std_extension_import_is_still_skipped()
    test_lsp_import_completions_include_global_cpm_packages()
    test_semantic_lints_see_reads_in_compound_contexts()
    test_w1001_diagnostic_points_at_name_and_has_rename_quickfix()
    test_undeclared_call_suggests_close_function_name()
    test_lsp_completion_prefix_at_cursor_and_call_snippet()
    test_lsp_completion_resolves_member_and_call_chains()
    test_lsp_bare_and_quoted_import_completions()
    test_lsp_hover_renders_decorators_as_source_text()
    test_compound_index_assignment_evaluates_index_once()
    test_zero_multiplication_preserves_call_side_effects()
    test_counted_loop_unrolling_preserves_integer_wraparound()
    test_mul_power_of_two_strength_reduction_never_shifts_out_of_range()
    test_auto_type_inference_compiles()
    test_auto_inference_errors_are_diagnostics()
    test_sef_checker_rejects_truncated_relocation_records()
    test_optimizer_pipeline_and_loop_execution()
    test_optimized_runtime_cache_revision()
    test_clang_special_float_constants_are_parseable()
    test_linker_object_cache_reuses_and_invalidates()
    test_binary_operators_associate_left_except_power()
    test_top_level_globals_are_module_globals()
    test_type_aliases_and_small_integer_types_compile()
    test_type_alias_rejects_non_type_targets()
    test_functionptr_declaration_and_indirect_call()
    test_functionptr_named_args_in_args_section()
    test_lsp_functionptr_named_args_hover_and_signature()
    test_uefi_abi_and_entry_emission()
    test_functionptr_varargs_marker_parses()
    test_union_fixed_array_and_bitfield_codegen()
    test_lsp_cached_sdk_probes_and_parse_only_handlers()
    test_lsp_single_flight_analysis_cache()
    test_lsp_scopes_and_nested_function_ranges()
    test_lsp_signature_help_bracket_depth_and_member_fnptr_completions()
    test_lsp_lazy_package_indexing_and_imported_ast_reuse()
    print("Compiler regression tests passed.")
