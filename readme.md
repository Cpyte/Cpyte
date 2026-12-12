NOTICE: It seems cpyte has been going through a lot of changes, including the OOP work which was quite fabulous and python-like. I liked how the syntax changes very interestingly and made the language better. However, after a lot of experimentation and many breaking changes, I've decided that the syntax lock is now settled. The language is being stabilized, and development will slow down as we focus on reliability and polish instead of constant churn. After that, improvements will be delivered through the @std/improvements package with the extension hook framework.

Check out the official documentation [here](https://gitea.5gnew.io.vn/Cpyte-Project/Cpyte/src/branch/main/source/cpyte/cpy_language_documentation.md).

## Install

- **PyPI:** `pip install cpyte` (installs the compiler; provides the `cpy` command).
- **CPM (stdlib/extensions):** install `cpyte-cpm` (`pip install cpyte-cpm`) then `cpm add @std/<package>` in a project.
- **GUI installer (Windows / Linux / macOS):** the [WEW-installer](https://github.com/Cpyte/Cpyte-installer) provides a one-shot PyQt6 MSI-style wizard (Next/Back + progress bar) that can install Python (if missing), `cpyte`, `cpyte-cpm`, selected `@std/*` packages, and a working C toolchain (including the immutable-distro/Bazzite Homebrew or per-user LLVM binary fallback).


## Package Extensions

Cpyte supports a package extension system that allows packages to extend the compiler with custom keywords, operators, and compiler hooks. Packages can provide:

- **Custom Keywords**: Add new language keywords via `package.json`
- **Custom Operators**: Define new operators for syntax extensions
- **Compiler Hooks**: Extend lexing, parsing, semantic analysis, and code generation
- **Runtime Extensions**: Add runtime code and libraries

### Package Structure

Packages are stored in `.cpm/modules/package_name/version/` and can include:

- `package.json` - Extension manifest declaring capabilities
- `parser_hooks.py` - Custom syntax extensions
- `semantic_hooks.py` - Custom type checking and analysis rules
- `codegen_hooks.py` - Custom LLVM IR generation
- `runtime_hooks.py` - Runtime code and libraries
- `*.cpy` - Main package entry point
- `*.ll` - Prebuilt LLVM IR

### Example Package

See `examples/example_package/` for a complete example package with:
- Custom keywords: `async`, `await`, `defer`
- Custom operator: `~~`
- Parser, semantic, codegen, and runtime hooks

### Using Extension Packages

**Canonical import style (preferred):**
```cpy
import std.collections
import std.collections.hash_map
```

Legacy `@...` imports (e.g. `import "@std/collections/hash_map"`) are still accepted for backward compatibility but are deprecated; `cpy format` rewrites them to the canonical dotted form.

```cpy
import std.your_package

# Use custom keywords and syntax from the package
async def my_function() -> Promise:
    # Custom syntax
    defer cleanup()
    return result
```

## Examples

You'll find comprehensive examples in the `examples/` directory that cover C imports, header imports, 64-bit support, and standard library usage:

| File | Description |
|------|-------------|
| `examples/c_import_example.cpy` | Importing and calling functions from C source files |
| `examples/example_math.c` | C source with math utility functions for the C import example |
| `examples/h_import_example.cpy` | Importing functions declared in C header files |
| `examples/example_functions.h` / `example_functions.c` | Header and implementation for the H import example |
| `examples/64bit_example.cpy` | Comprehensive `int64`/`uint64` arithmetic, hex literals, type promotion |
| `examples/c_library_imports.cpy` | Using built-in C libraries (stdio, stdlib, math, string, time) |
| `examples/mixed_features.cpy` | Combines C imports, H imports, 64-bit, structs, pointers, linked lists |
| `examples/mixed_helpers.c` / `mixed_helpers.h` | Supporting C/header files for the mixed features example |
| `examples/test.cpy` | macOS event tap example that intercepts keyboard events using ApplicationServices framework |
| `examples/example_package/` | Example package demonstrating extension capabilities with custom keywords, operators, and compiler hooks |

You can also import `.cpy` files — the examples show how to use `import "other.cpy"` to bring in public functions and structs from other Cpy files.

Run any example with:
```bash
cpy examples/<filename>.cpy
```

## Editor tooling

The `cpyte.lsp_server` module provides a pygls language server over stdio by
default (`--tcp` and `--ws` are also available):

```bash
python -m cpyte.lsp_server
```

It exposes diagnostics, cursor-aware completion (locals, members, globals,
imports, built-ins, types, keywords, and call snippets), hover, signature help,
formatting, document/workspace symbols, definition/references/implementation,
rename with safe quick fixes, folding ranges, inlay hints, and code actions.
Restart the language server after upgrading cpyte so it loads the new analyzer.

## Note
Cpyte is experimental software. The compiler is continuously tested with fuzzing and a regression corpus, and every release is published to PyPI and Gitea.

## Memory Management

Cpyte uses a **concurrent tri-color garbage collector** for automatic memory management. Heap-allocated objects (via `new`) are managed automatically — no manual `free` needed.

**Note:** The collector adds a small runtime overhead (~5-10%) compared to manual `malloc/free`. For performance-critical ecosystem projects or embedded use cases, this trade-off may be significant. The GC is required for safety but will slow down programs that do heavy heap allocation.

## Cross-Platform Runtime

The compiler is fully cross-platform. On every target OS (macOS, Linux, Windows) the C runtime (`runtime.c`), the GC runtime (`gc_runtime.c`), and any embedded `ccode:` blocks are **compiled from source** at JIT/AOT time for the host platform, rather than linking pre-built, OS-specific bitcode. This keeps native helpers and the garbage collector correct on each system:

- Portable threading: `pthread` on POSIX; native Windows threads + `CRITICAL_SECTION` on Windows.
- Portable stack scanning for the GC that works on macOS, Linux, and Windows.
- A portable sleep/yield helper replaces the POSIX-only `nanosleep`.

The compiler auto-discovers a C compiler (`clang` → `cc` → `gcc`) and system linker on the current platform, so `cpy`, `cpy build`, and `cpy --aot` all work without per-OS configuration.

## Continuous Integration

GitHub Actions (see `.github/workflows/code_quality.yml`) builds and runs a curated, cross-platform regression corpus on Ubuntu (x86_64 + arm64), macOS arm64, and Windows x86_64. The macOS x86_64 leg is intentionally absent: current llvmlite wheels and Apple clang IR attributes are incompatible for the JIT. `ci_test.py` AOT-compiles each program with the system linker and executes the result to exercise the full pipeline — lexer, parser, semantic analysis, LLVM codegen, the C and GC runtimes, and linking.

## CI Benchmark Results

The table below is updated by the benchmark CI job on `main`. It is a separate
measurement from any historical benchmark results and is collected on the
dedicated benchmark runner.

<!-- CPYTE_CI_BENCHMARKS_START -->
Latest run: [3dc091ea9e58](https://github.com/Cpyte/Cpyte/actions/runs/45900572667) · updated 2026-11-26 21:56 UTC

| Benchmark | C | Cpy | Python | Cpy/C | Python/C |
|---|---:|---:|---:|---:|---:|
| `array_sum` | 6.47ms | 6.34ms | 246.29ms | 0.98x | 38.04x |
| `bitwise_mix` | 2.59ms | 2.69ms | 685.20ms | 1.04x | 264.45x |
| `branch_mix` | 4.11ms | 4.36ms | 439.85ms | 1.06x | 107.15x |
| `call_overhead` | 2.60ms | 3.20ms | 353.22ms | 1.23x | 135.65x |
| `fib_iterative` | 16.41ms | 16.59ms | 11.101s | 1.01x | 676.41x |
| `fib_recursive` | 161.82ms | 826.00us | 7.258s | 0.01x | 44.86x |
| `float_math` | 5.75ms | 5.86ms | 247.33ms | 1.02x | 42.98x |
| `integer_mix` | 3.23ms | 3.17ms | 402.67ms | 0.98x | 124.59x |
| `loop_sum` | 688.00us | 783.00us | 2.813s | 1.14x | 4088.83x |
| `matrix_mult` | 3.82ms | 3.76ms | 1.830s | 0.98x | 479.03x |
| `mem_alloc` | 674.00us | 756.00us | 17.19ms | 1.12x | 25.51x |
| `prime_count` | 66.64ms | 77.56ms | 1.795s | 1.16x | 26.93x |
| `quicksort` | 1.87ms | 2.31ms | 29.38ms | 1.24x | 15.75x |
| `string_concat` | 740.00us | 831.00us | 25.77ms | 1.12x | 34.82x |

Process wall time includes startup. These are measurements from the dedicated `cpyte-official-runner-1`, not the historical benchmark figures elsewhere in this README; results can vary with host load and software versions.
<!-- CPYTE_CI_BENCHMARKS_END -->
