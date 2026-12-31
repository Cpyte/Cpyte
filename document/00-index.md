# Cpyte Compiler — Purpose & Line-by-Line Documentation

This is a split, purpose-oriented reference to the Cpyte compiler and its C runtime (**37 files**, **42,352 source lines**, **99 guide files**). Each guide file stays small enough for comfortable editing. Every function and C routine has a **Task / purpose** description, signature, side effects and call context, and every source line has an intent-focused `⟶` note explaining *why* the line exists rather than merely restating its syntax.

## How to read

Start with the [architecture overview](#architecture-overview) to see how the stages fit together, then open the guide for the module you are working on. Each module opens with a **Reading roadmap**; each function gives a **Task / purpose**, a short **Reading path** or **How it works** breakdown, signature, side effects and call context, followed by the exact numbered source text with a `⟶` intent note on every non-blank line. Blank separator lines are omitted for readability; domain terms are defined in the [concept glossary](#concept-glossary).

## Architecture overview

```text
  .cpy source
      │  lexar.py             tokens + INDENT/DEDENT + raw ccode:/llvm: blocks
      ▼
  token stream
      │  astparse.py          AST nodes (Program, FuncDef, ClassDef, expressions)
      ▼
  AST
      │  semantic_analasis.py scopes, type inference, OOP/RTTI, diagnostics, ownership
      ▼
  type-stamped AST
      │  bytecoding.py        LLVM IR: GEP, vtables, anc.grid, DynValue, GC barriers
      ▼
  LLVM IR module ──► compiling.py / linker.py / mainpie.py
      │  links runtime.c, gc_runtime.c, bignum.c, floats_runtime.c
      ▼
  MCJIT in-process execution  or  native AOT object/executable

  Supporting services: lsp_server.py (editor), formatter.py, clib.py (C imports),
  extension_hooks.py + package_manifest.py (CPM), optimizations.py, winjit_patch.py,
  elf2sef.py / sef.py / mksef.py / scorpion_abi.py (alternative targets),
  _runtime_bc.py / _bignum_bc.py (embedded bitcode blobs).
```

**Design invariants worth remembering.**

- Unknown types are hard codegen errors, never silent `i32` fallbacks; named structs use `module.context.get_identified_type` so their bodies appear in the emitted module.
- Typed pointer offsets lower to `getelementptr` (provenance-preserving) at every opt level; only pointer differences use `ptrtoint`/`sub`/`sdiv`.
- Virtual classes carry a vptr at struct field 0 with the class id in vtable slot 0; `anc.grid` stores ancestor class ids so `isinstance` and `as` are O(1). `sealed` classes are monomorphic with no vptr.
- `dynamic` values are boxed `{i32 kind, i64 payload}` slots shared by locals and hoisted globals; GC-managed `new` pointers must never be passed to libc `free`.
- OProof is a test-only oracle; no prover rewrite is wired into codegen.

## Concept glossary

| Term | Purpose in the compiler |
| --- | --- |
| `AsExpr` | safe runtime downcast (`x as T`) yielding `T*` or null via the RTTI grid |
| `BigNum` | sign-magnitude arbitrary-precision integer backed by GMP |
| `CPM` | Cpyte Package Manager (`@std/*` and third-party packages) |
| `CPYTE_GMP_INCLUDE` | environment override pointing to GMP headers |
| `CPYTE_OBJCACHE_DIR` | environment override for the content-addressed C object cache |
| `CastExpr` | explicit compile-time type conversion (`(T)x`) |
| `ClassDef` | AST node for a class (virtual by default, or `sealed`/`dataclass`) |
| `CompilerContext` | immutable-ish bundle of compiler options passed to extension hooks |
| `DEDENT` | synthetic token closing one or more indented blocks |
| `DYN_NONE` | tag marking an unbound/cleared dynamic slot |
| `DynValue` | boxed dynamic value `{i32 kind, i64 payload}` backing `dynamic` variables |
| `FuncDef` | AST node for a function/method definition |
| `GEP` | getelementptr: typed address calculation that preserves pointer provenance |
| `HookDispatcher` | central dispatcher enforcing hook loading, context and error policy |
| `HookStage` | enumeration of compiler hook invocation points |
| `INDENT` | synthetic token marking the start of an indented block |
| `MCJIT` | LLVM in-process JIT engine used for `cpy run` |
| `NewExpr` | heap allocation expression lowered to `gc_malloc`/`malloc` plus optional `__init__` |
| `PassManagerBuilder` | LLVM optimizer pipeline configured by `--opt` |
| `Program` | root AST container of top-level statements |
| `PropertyDef` | AST node holding `get:`/`set:` accessor bodies for a declared property |
| `StructDef` | AST node for a C-style struct layout |
| `Token` | lexeme together with its type, value, line and column for diagnostics |
| `TokenType` | enumeration classifying every lexeme kind (keywords, operators, indentation) |
| `VarDecl` | AST node for a typed or `auto` variable declaration |
| `_gc_new_names` | names known to hold GC-managed `new` pointers (must not be libc-freed) |
| `_heap_names` | names known to hold raw malloc/calloc/realloc pointers (freed by `del`/`free`) |
| `anc.grid` | ancestor class-id grid enabling O(1) `isinstance` and `as` checks |
| `auto` | inferred type keyword resolved during semantic analysis |
| `builder` | llvmlite IRBuilder emitting instructions at the current insertion block |
| `cpyte_obj_t` | GC object header preceding every managed allocation |
| `dataclass` | class modifier that synthesizes `__init__`, `__eq__`, and `__str__` |
| `del_kind` | semantic classification of `del` (static/dynamic/heap/slot) driving cleanup code |
| `dynamic` | runtime-typed value that can hold ints, strings, arrays or structs |
| `get_identified_type` | register/fetch a named LLVM struct type in the current module |
| `inferred_type` | semantic type string stamped on AST nodes for codegen |
| `ir.Constant` | compile-time LLVM constant that enables folding and static initializers |
| `ir.Function` | LLVM function declaration or definition |
| `ir.IRBuilder` | LLVM instruction builder |
| `ir.Module` | LLVM module holding all globals, functions and type definitions |
| `meta` | semantic side-table on AST nodes carrying dispatch/kind annotations |
| `register_emitter` | decorator registering a lowering handler by AST node type |
| `sealed` | monomorphic class modifier: no vptr/vtable, static dispatch only |
| `tlab` | thread-local allocation buffer reducing lock contention on allocation |
| `ugc` | embedded concurrent tri-color mark-and-sweep collector |
| `vtable` | per-virtual-class function-pointer table with the class id in slot 0 |
| `write_barrier` | store hook maintaining the GC tri-color invariant |

## Guide files

| File | Module / part | Doc lines | Size |
| --- | --- | ---: | ---: |
| [`001-lexar-py-purpose-line-by-line-guide-part-1.md`](001-lexar-py-purpose-line-by-line-guide-part-1.md) | lexar.py — purpose & line-by-line guide (part 1) | 42 | 65 KB |
| [`002-lexar-py-purpose-line-by-line-guide-part-2.md`](002-lexar-py-purpose-line-by-line-guide-part-2.md) | lexar.py — purpose & line-by-line guide (part 2) | 18 | 45 KB |
| [`003-astparse-py-purpose-line-by-line-guide-part-1.md`](003-astparse-py-purpose-line-by-line-guide-part-1.md) | astparse.py — purpose & line-by-line guide (part 1) | 80 | 54 KB |
| [`004-astparse-py-purpose-line-by-line-guide-part-2.md`](004-astparse-py-purpose-line-by-line-guide-part-2.md) | astparse.py — purpose & line-by-line guide (part 2) | 21 | 69 KB |
| [`005-astparse-py-purpose-line-by-line-guide-part-3.md`](005-astparse-py-purpose-line-by-line-guide-part-3.md) | astparse.py — purpose & line-by-line guide (part 3) | 23 | 79 KB |
| [`006-astparse-py-purpose-line-by-line-guide-part-4.md`](006-astparse-py-purpose-line-by-line-guide-part-4.md) | astparse.py — purpose & line-by-line guide (part 4) | 43 | 73 KB |
| [`007-astparse-py-purpose-line-by-line-guide-part-5.md`](007-astparse-py-purpose-line-by-line-guide-part-5.md) | astparse.py — purpose & line-by-line guide (part 5) | 97 | 50 KB |
| [`008-astparse-py-purpose-line-by-line-guide-part-6.md`](008-astparse-py-purpose-line-by-line-guide-part-6.md) | astparse.py — purpose & line-by-line guide (part 6) | 37 | 72 KB |
| [`009-astparse-py-purpose-line-by-line-guide-part-7.md`](009-astparse-py-purpose-line-by-line-guide-part-7.md) | astparse.py — purpose & line-by-line guide (part 7) | 59 | 65 KB |
| [`010-astparse-py-purpose-line-by-line-guide-part-8.md`](010-astparse-py-purpose-line-by-line-guide-part-8.md) | astparse.py — purpose & line-by-line guide (part 8) | 2 | 7 KB |
| [`011-semantic-analasis-py-purpose-line-by-line-guide-part-1.md`](011-semantic-analasis-py-purpose-line-by-line-guide-part-1.md) | semantic_analasis.py — purpose & line-by-line guide (part 1) | 48 | 59 KB |
| [`012-semantic-analasis-py-purpose-line-by-line-guide-part-2.md`](012-semantic-analasis-py-purpose-line-by-line-guide-part-2.md) | semantic_analasis.py — purpose & line-by-line guide (part 2) | 41 | 70 KB |
| [`013-semantic-analasis-py-purpose-line-by-line-guide-part-3.md`](013-semantic-analasis-py-purpose-line-by-line-guide-part-3.md) | semantic_analasis.py — purpose & line-by-line guide (part 3) | 17 | 36 KB |
| [`014-semantic-analasis-py-purpose-line-by-line-guide-part-4.md`](014-semantic-analasis-py-purpose-line-by-line-guide-part-4.md) | semantic_analasis.py — purpose & line-by-line guide (part 4) | 3 | 91 KB |
| [`015-semantic-analasis-py-purpose-line-by-line-guide-part-5.md`](015-semantic-analasis-py-purpose-line-by-line-guide-part-5.md) | semantic_analasis.py — purpose & line-by-line guide (part 5) | 31 | 70 KB |
| [`016-semantic-analasis-py-purpose-line-by-line-guide-part-6.md`](016-semantic-analasis-py-purpose-line-by-line-guide-part-6.md) | semantic_analasis.py — purpose & line-by-line guide (part 6) | 31 | 73 KB |
| [`017-semantic-analasis-py-purpose-line-by-line-guide-part-7.md`](017-semantic-analasis-py-purpose-line-by-line-guide-part-7.md) | semantic_analasis.py — purpose & line-by-line guide (part 7) | 11 | 50 KB |
| [`018-semantic-analasis-py-purpose-line-by-line-guide-part-8.md`](018-semantic-analasis-py-purpose-line-by-line-guide-part-8.md) | semantic_analasis.py — purpose & line-by-line guide (part 8) | 17 | 75 KB |
| [`019-semantic-analasis-py-purpose-line-by-line-guide-part-9.md`](019-semantic-analasis-py-purpose-line-by-line-guide-part-9.md) | semantic_analasis.py — purpose & line-by-line guide (part 9) | 19 | 60 KB |
| [`020-semantic-analasis-py-purpose-line-by-line-guide-part-10.md`](020-semantic-analasis-py-purpose-line-by-line-guide-part-10.md) | semantic_analasis.py — purpose & line-by-line guide (part 10) | 21 | 81 KB |
| [`021-semantic-analasis-py-purpose-line-by-line-guide-part-11.md`](021-semantic-analasis-py-purpose-line-by-line-guide-part-11.md) | semantic_analasis.py — purpose & line-by-line guide (part 11) | 31 | 67 KB |
| [`022-semantic-analasis-py-purpose-line-by-line-guide-part-12.md`](022-semantic-analasis-py-purpose-line-by-line-guide-part-12.md) | semantic_analasis.py — purpose & line-by-line guide (part 12) | 12 | 33 KB |
| [`023-bytecoding-py-purpose-line-by-line-guide-part-1.md`](023-bytecoding-py-purpose-line-by-line-guide-part-1.md) | bytecoding.py — purpose & line-by-line guide (part 1) | 40 | 67 KB |
| [`024-bytecoding-py-purpose-line-by-line-guide-part-2.md`](024-bytecoding-py-purpose-line-by-line-guide-part-2.md) | bytecoding.py — purpose & line-by-line guide (part 2) | 29 | 47 KB |
| [`025-bytecoding-py-purpose-line-by-line-guide-part-3.md`](025-bytecoding-py-purpose-line-by-line-guide-part-3.md) | bytecoding.py — purpose & line-by-line guide (part 3) | 15 | 88 KB |
| [`026-bytecoding-py-purpose-line-by-line-guide-part-4.md`](026-bytecoding-py-purpose-line-by-line-guide-part-4.md) | bytecoding.py — purpose & line-by-line guide (part 4) | 31 | 83 KB |
| [`027-bytecoding-py-purpose-line-by-line-guide-part-5.md`](027-bytecoding-py-purpose-line-by-line-guide-part-5.md) | bytecoding.py — purpose & line-by-line guide (part 5) | 39 | 78 KB |
| [`028-bytecoding-py-purpose-line-by-line-guide-part-6.md`](028-bytecoding-py-purpose-line-by-line-guide-part-6.md) | bytecoding.py — purpose & line-by-line guide (part 6) | 39 | 76 KB |
| [`029-bytecoding-py-purpose-line-by-line-guide-part-7.md`](029-bytecoding-py-purpose-line-by-line-guide-part-7.md) | bytecoding.py — purpose & line-by-line guide (part 7) | 31 | 64 KB |
| [`030-bytecoding-py-purpose-line-by-line-guide-part-8.md`](030-bytecoding-py-purpose-line-by-line-guide-part-8.md) | bytecoding.py — purpose & line-by-line guide (part 8) | 11 | 90 KB |
| [`031-bytecoding-py-purpose-line-by-line-guide-part-9.md`](031-bytecoding-py-purpose-line-by-line-guide-part-9.md) | bytecoding.py — purpose & line-by-line guide (part 9) | 49 | 69 KB |
| [`032-bytecoding-py-purpose-line-by-line-guide-part-10.md`](032-bytecoding-py-purpose-line-by-line-guide-part-10.md) | bytecoding.py — purpose & line-by-line guide (part 10) | 29 | 79 KB |
| [`033-bytecoding-py-purpose-line-by-line-guide-part-11.md`](033-bytecoding-py-purpose-line-by-line-guide-part-11.md) | bytecoding.py — purpose & line-by-line guide (part 11) | 23 | 85 KB |
| [`034-bytecoding-py-purpose-line-by-line-guide-part-12.md`](034-bytecoding-py-purpose-line-by-line-guide-part-12.md) | bytecoding.py — purpose & line-by-line guide (part 12) | 27 | 84 KB |
| [`035-bytecoding-py-purpose-line-by-line-guide-part-13.md`](035-bytecoding-py-purpose-line-by-line-guide-part-13.md) | bytecoding.py — purpose & line-by-line guide (part 13) | 23 | 77 KB |
| [`036-bytecoding-py-purpose-line-by-line-guide-part-14.md`](036-bytecoding-py-purpose-line-by-line-guide-part-14.md) | bytecoding.py — purpose & line-by-line guide (part 14) | 27 | 82 KB |
| [`037-bytecoding-py-purpose-line-by-line-guide-part-15.md`](037-bytecoding-py-purpose-line-by-line-guide-part-15.md) | bytecoding.py — purpose & line-by-line guide (part 15) | 41 | 75 KB |
| [`038-bytecoding-py-purpose-line-by-line-guide-part-16.md`](038-bytecoding-py-purpose-line-by-line-guide-part-16.md) | bytecoding.py — purpose & line-by-line guide (part 16) | 12 | 39 KB |
| [`039-compiling-py-purpose-line-by-line-guide-part-1.md`](039-compiling-py-purpose-line-by-line-guide-part-1.md) | compiling.py — purpose & line-by-line guide (part 1) | 34 | 71 KB |
| [`040-compiling-py-purpose-line-by-line-guide-part-2.md`](040-compiling-py-purpose-line-by-line-guide-part-2.md) | compiling.py — purpose & line-by-line guide (part 2) | 59 | 56 KB |
| [`041-compiling-py-purpose-line-by-line-guide-part-3.md`](041-compiling-py-purpose-line-by-line-guide-part-3.md) | compiling.py — purpose & line-by-line guide (part 3) | 17 | 41 KB |
| [`042-compiling-py-purpose-line-by-line-guide-part-4.md`](042-compiling-py-purpose-line-by-line-guide-part-4.md) | compiling.py — purpose & line-by-line guide (part 4) | 9 | 67 KB |
| [`043-compiling-py-purpose-line-by-line-guide-part-5.md`](043-compiling-py-purpose-line-by-line-guide-part-5.md) | compiling.py — purpose & line-by-line guide (part 5) | 12 | 48 KB |
| [`044-linker-py-purpose-line-by-line-guide-part-1.md`](044-linker-py-purpose-line-by-line-guide-part-1.md) | linker.py — purpose & line-by-line guide (part 1) | 29 | 51 KB |
| [`045-mainpie-py-purpose-line-by-line-guide-part-1.md`](045-mainpie-py-purpose-line-by-line-guide-part-1.md) | mainpie.py — purpose & line-by-line guide (part 1) | 28 | 75 KB |
| [`046-mainpie-py-purpose-line-by-line-guide-part-2.md`](046-mainpie-py-purpose-line-by-line-guide-part-2.md) | mainpie.py — purpose & line-by-line guide (part 2) | 21 | 68 KB |
| [`047-mainpie-py-purpose-line-by-line-guide-part-3.md`](047-mainpie-py-purpose-line-by-line-guide-part-3.md) | mainpie.py — purpose & line-by-line guide (part 3) | 5 | 24 KB |
| [`048-formatter-py-purpose-line-by-line-guide-part-1.md`](048-formatter-py-purpose-line-by-line-guide-part-1.md) | formatter.py — purpose & line-by-line guide (part 1) | 68 | 55 KB |
| [`049-formatter-py-purpose-line-by-line-guide-part-2.md`](049-formatter-py-purpose-line-by-line-guide-part-2.md) | formatter.py — purpose & line-by-line guide (part 2) | 38 | 34 KB |
| [`050-lsp-server-py-purpose-line-by-line-guide-part-1.md`](050-lsp-server-py-purpose-line-by-line-guide-part-1.md) | lsp_server.py — purpose & line-by-line guide (part 1) | 36 | 68 KB |
| [`051-lsp-server-py-purpose-line-by-line-guide-part-2.md`](051-lsp-server-py-purpose-line-by-line-guide-part-2.md) | lsp_server.py — purpose & line-by-line guide (part 2) | 45 | 60 KB |
| [`052-lsp-server-py-purpose-line-by-line-guide-part-3.md`](052-lsp-server-py-purpose-line-by-line-guide-part-3.md) | lsp_server.py — purpose & line-by-line guide (part 3) | 37 | 74 KB |
| [`053-lsp-server-py-purpose-line-by-line-guide-part-4.md`](053-lsp-server-py-purpose-line-by-line-guide-part-4.md) | lsp_server.py — purpose & line-by-line guide (part 4) | 15 | 77 KB |
| [`054-lsp-server-py-purpose-line-by-line-guide-part-5.md`](054-lsp-server-py-purpose-line-by-line-guide-part-5.md) | lsp_server.py — purpose & line-by-line guide (part 5) | 43 | 67 KB |
| [`055-lsp-server-py-purpose-line-by-line-guide-part-6.md`](055-lsp-server-py-purpose-line-by-line-guide-part-6.md) | lsp_server.py — purpose & line-by-line guide (part 6) | 16 | 49 KB |
| [`056-extension-hooks-py-purpose-line-by-line-guide-part-1.md`](056-extension-hooks-py-purpose-line-by-line-guide-part-1.md) | extension_hooks.py — purpose & line-by-line guide (part 1) | 76 | 54 KB |
| [`057-extension-hooks-py-purpose-line-by-line-guide-part-2.md`](057-extension-hooks-py-purpose-line-by-line-guide-part-2.md) | extension_hooks.py — purpose & line-by-line guide (part 2) | 79 | 56 KB |
| [`058-extension-hooks-py-purpose-line-by-line-guide-part-3.md`](058-extension-hooks-py-purpose-line-by-line-guide-part-3.md) | extension_hooks.py — purpose & line-by-line guide (part 3) | 55 | 65 KB |
| [`059-extension-hooks-py-purpose-line-by-line-guide-part-4.md`](059-extension-hooks-py-purpose-line-by-line-guide-part-4.md) | extension_hooks.py — purpose & line-by-line guide (part 4) | 24 | 22 KB |
| [`060-package-manifest-py-purpose-line-by-line-guide-part-1.md`](060-package-manifest-py-purpose-line-by-line-guide-part-1.md) | package_manifest.py — purpose & line-by-line guide (part 1) | 48 | 65 KB |
| [`061-package-manifest-py-purpose-line-by-line-guide-part-2.md`](061-package-manifest-py-purpose-line-by-line-guide-part-2.md) | package_manifest.py — purpose & line-by-line guide (part 2) | 10 | 11 KB |
| [`062-clib-py-purpose-line-by-line-guide-part-1.md`](062-clib-py-purpose-line-by-line-guide-part-1.md) | clib.py — purpose & line-by-line guide (part 1) | 26 | 75 KB |
| [`063-clib-py-purpose-line-by-line-guide-part-2.md`](063-clib-py-purpose-line-by-line-guide-part-2.md) | clib.py — purpose & line-by-line guide (part 2) | 29 | 57 KB |
| [`064-clib-py-purpose-line-by-line-guide-part-3.md`](064-clib-py-purpose-line-by-line-guide-part-3.md) | clib.py — purpose & line-by-line guide (part 3) | 18 | 40 KB |
| [`065-optimizations-py-purpose-line-by-line-guide-part-1.md`](065-optimizations-py-purpose-line-by-line-guide-part-1.md) | optimizations.py — purpose & line-by-line guide (part 1) | 40 | 68 KB |
| [`066-optimizations-py-purpose-line-by-line-guide-part-2.md`](066-optimizations-py-purpose-line-by-line-guide-part-2.md) | optimizations.py — purpose & line-by-line guide (part 2) | 10 | 8 KB |
| [`067-init-py-purpose-line-by-line-guide-part-1.md`](067-init-py-purpose-line-by-line-guide-part-1.md) | __init__.py — purpose & line-by-line guide (part 1) | 6 | 17 KB |
| [`068-main-py-purpose-line-by-line-guide-part-1.md`](068-main-py-purpose-line-by-line-guide-part-1.md) | __main__.py — purpose & line-by-line guide (part 1) | 2 | 1 KB |
| [`069-ui-py-purpose-line-by-line-guide-part-1.md`](069-ui-py-purpose-line-by-line-guide-part-1.md) | ui.py — purpose & line-by-line guide (part 1) | 37 | 21 KB |
| [`070-update-check-py-purpose-line-by-line-guide-part-1.md`](070-update-check-py-purpose-line-by-line-guide-part-1.md) | update_check.py — purpose & line-by-line guide (part 1) | 23 | 22 KB |
| [`071-generate-bc-py-purpose-line-by-line-guide-part-1.md`](071-generate-bc-py-purpose-line-by-line-guide-part-1.md) | generate_bc.py — purpose & line-by-line guide (part 1) | 20 | 30 KB |
| [`072-opreof-opt-py-purpose-line-by-line-guide-part-1.md`](072-opreof-opt-py-purpose-line-by-line-guide-part-1.md) | opreof_opt.py — purpose & line-by-line guide (part 1) | 13 | 16 KB |
| [`073-opreof-pipeline-py-purpose-line-by-line-guide-part-1.md`](073-opreof-pipeline-py-purpose-line-by-line-guide-part-1.md) | opreof_pipeline.py — purpose & line-by-line guide (part 1) | 27 | 48 KB |
| [`074-elf2sef-py-purpose-line-by-line-guide-part-1.md`](074-elf2sef-py-purpose-line-by-line-guide-part-1.md) | elf2sef.py — purpose & line-by-line guide (part 1) | 26 | 38 KB |
| [`075-elf2sef-py-purpose-line-by-line-guide-part-2.md`](075-elf2sef-py-purpose-line-by-line-guide-part-2.md) | elf2sef.py — purpose & line-by-line guide (part 2) | 3 | 45 KB |
| [`076-sef-py-purpose-line-by-line-guide-part-1.md`](076-sef-py-purpose-line-by-line-guide-part-1.md) | sef.py — purpose & line-by-line guide (part 1) | 30 | 66 KB |
| [`077-sef-py-purpose-line-by-line-guide-part-2.md`](077-sef-py-purpose-line-by-line-guide-part-2.md) | sef.py — purpose & line-by-line guide (part 2) | 14 | 14 KB |
| [`078-mksef-py-purpose-line-by-line-guide-part-1.md`](078-mksef-py-purpose-line-by-line-guide-part-1.md) | mksef.py — purpose & line-by-line guide (part 1) | 6 | 13 KB |
| [`079-scorpion-abi-py-purpose-line-by-line-guide-part-1.md`](079-scorpion-abi-py-purpose-line-by-line-guide-part-1.md) | scorpion_abi.py — purpose & line-by-line guide (part 1) | 7 | 21 KB |
| [`080-winjit-patch-py-purpose-line-by-line-guide-part-1.md`](080-winjit-patch-py-purpose-line-by-line-guide-part-1.md) | winjit_patch.py — purpose & line-by-line guide (part 1) | 9 | 40 KB |
| [`081-runtime-bc-py-purpose-line-by-line-guide-part-1.md`](081-runtime-bc-py-purpose-line-by-line-guide-part-1.md) | _runtime_bc.py — purpose & line-by-line guide (part 1) | 3 | 53 KB |
| [`082-bignum-bc-py-purpose-line-by-line-guide-part-1.md`](082-bignum-bc-py-purpose-line-by-line-guide-part-1.md) | _bignum_bc.py — purpose & line-by-line guide (part 1) | 3 | 27 KB |
| [`083-runtime-c-purpose-line-by-line-guide-part-1.md`](083-runtime-c-purpose-line-by-line-guide-part-1.md) | runtime.c — purpose & line-by-line guide (part 1) | 64 | 53 KB |
| [`084-runtime-c-purpose-line-by-line-guide-part-2.md`](084-runtime-c-purpose-line-by-line-guide-part-2.md) | runtime.c — purpose & line-by-line guide (part 2) | 53 | 55 KB |
| [`085-runtime-c-purpose-line-by-line-guide-part-3.md`](085-runtime-c-purpose-line-by-line-guide-part-3.md) | runtime.c — purpose & line-by-line guide (part 3) | 32 | 58 KB |
| [`086-gc-runtime-c-purpose-line-by-line-guide-part-1.md`](086-gc-runtime-c-purpose-line-by-line-guide-part-1.md) | gc_runtime.c — purpose & line-by-line guide (part 1) | 52 | 66 KB |
| [`087-gc-runtime-c-purpose-line-by-line-guide-part-2.md`](087-gc-runtime-c-purpose-line-by-line-guide-part-2.md) | gc_runtime.c — purpose & line-by-line guide (part 2) | 45 | 63 KB |
| [`088-gc-runtime-c-purpose-line-by-line-guide-part-3.md`](088-gc-runtime-c-purpose-line-by-line-guide-part-3.md) | gc_runtime.c — purpose & line-by-line guide (part 3) | 15 | 16 KB |
| [`089-gc-runtime-addition-c-purpose-line-by-line-guide-part-1.md`](089-gc-runtime-addition-c-purpose-line-by-line-guide-part-1.md) | gc_runtime_addition.c — purpose & line-by-line guide (part 1) | 13 | 8 KB |
| [`090-bignum-c-purpose-line-by-line-guide-part-1.md`](090-bignum-c-purpose-line-by-line-guide-part-1.md) | bignum.c — purpose & line-by-line guide (part 1) | 57 | 35 KB |
| [`091-floats-runtime-c-purpose-line-by-line-guide-part-1.md`](091-floats-runtime-c-purpose-line-by-line-guide-part-1.md) | floats_runtime.c — purpose & line-by-line guide (part 1) | 66 | 45 KB |
| [`092-floats-runtime-c-purpose-line-by-line-guide-part-2.md`](092-floats-runtime-c-purpose-line-by-line-guide-part-2.md) | floats_runtime.c — purpose & line-by-line guide (part 2) | 14 | 10 KB |
| [`093-runpy-runtime-c-purpose-line-by-line-guide-part-1.md`](093-runpy-runtime-c-purpose-line-by-line-guide-part-1.md) | runpy_runtime.c — purpose & line-by-line guide (part 1) | 64 | 50 KB |
| [`094-runpy-runtime-c-purpose-line-by-line-guide-part-2.md`](094-runpy-runtime-c-purpose-line-by-line-guide-part-2.md) | runpy_runtime.c — purpose & line-by-line guide (part 2) | 24 | 13 KB |
| [`095-runtime-scorpion-c-purpose-line-by-line-guide-part-1.md`](095-runtime-scorpion-c-purpose-line-by-line-guide-part-1.md) | runtime_scorpion.c — purpose & line-by-line guide (part 1) | 86 | 46 KB |
| [`096-runtime-scorpion-c-purpose-line-by-line-guide-part-2.md`](096-runtime-scorpion-c-purpose-line-by-line-guide-part-2.md) | runtime_scorpion.c — purpose & line-by-line guide (part 2) | 4 | 2 KB |
| [`097-winjit-stubs-c-purpose-line-by-line-guide-part-1.md`](097-winjit-stubs-c-purpose-line-by-line-guide-part-1.md) | winjit_stubs.c — purpose & line-by-line guide (part 1) | 25 | 18 KB |
| [`098-ugc-h-purpose-line-by-line-guide-part-1.md`](098-ugc-h-purpose-line-by-line-guide-part-1.md) | ugc.h — purpose & line-by-line guide (part 1) | 48 | 33 KB |
| [`099-bignum-protos-h-purpose-line-by-line-guide-part-1.md`](099-bignum-protos-h-purpose-line-by-line-guide-part-1.md) | bignum_protos.h — purpose & line-by-line guide (part 1) | 2 | 9 KB |

## Source file → guide map

| Source | Role | Guides |
| --- | --- | --- |
| `lexar.py` | Turns raw ` | [`001-lexar-py-purpose-line-by-line-guide-part-1.md`](001-lexar-py-purpose-line-by-line-guide-part-1.md), [`002-lexar-py-purpose-line-by-line-guide-part-2.md`](002-lexar-py-purpose-line-by-line-guide-part-2.md) |
| `astparse.py` | Defines the complete AST node hierarchy (`Program`, `FuncDef`, `ClassDef`, `BinOp`, `NewExpr`, `AsExpr`,  | [`003-astparse-py-purpose-line-by-line-guide-part-1.md`](003-astparse-py-purpose-line-by-line-guide-part-1.md), [`004-astparse-py-purpose-line-by-line-guide-part-2.md`](004-astparse-py-purpose-line-by-line-guide-part-2.md), [`005-astparse-py-purpose-line-by-line-guide-part-3.md`](005-astparse-py-purpose-line-by-line-guide-part-3.md), [`006-astparse-py-purpose-line-by-line-guide-part-4.md`](006-astparse-py-purpose-line-by-line-guide-part-4.md), [`007-astparse-py-purpose-line-by-line-guide-part-5.md`](007-astparse-py-purpose-line-by-line-guide-part-5.md), [`008-astparse-py-purpose-line-by-line-guide-part-6.md`](008-astparse-py-purpose-line-by-line-guide-part-6.md), [`009-astparse-py-purpose-line-by-line-guide-part-7.md`](009-astparse-py-purpose-line-by-line-guide-part-7.md), [`010-astparse-py-purpose-line-by-line-guide-part-8.md`](010-astparse-py-purpose-line-by-line-guide-part-8.md) |
| `semantic_analasis.py` | The semantic pass between parsing and LLVM lowering | [`011-semantic-analasis-py-purpose-line-by-line-guide-part-1.md`](011-semantic-analasis-py-purpose-line-by-line-guide-part-1.md), [`012-semantic-analasis-py-purpose-line-by-line-guide-part-2.md`](012-semantic-analasis-py-purpose-line-by-line-guide-part-2.md), [`013-semantic-analasis-py-purpose-line-by-line-guide-part-3.md`](013-semantic-analasis-py-purpose-line-by-line-guide-part-3.md), [`014-semantic-analasis-py-purpose-line-by-line-guide-part-4.md`](014-semantic-analasis-py-purpose-line-by-line-guide-part-4.md), [`015-semantic-analasis-py-purpose-line-by-line-guide-part-5.md`](015-semantic-analasis-py-purpose-line-by-line-guide-part-5.md), [`016-semantic-analasis-py-purpose-line-by-line-guide-part-6.md`](016-semantic-analasis-py-purpose-line-by-line-guide-part-6.md), [`017-semantic-analasis-py-purpose-line-by-line-guide-part-7.md`](017-semantic-analasis-py-purpose-line-by-line-guide-part-7.md), [`018-semantic-analasis-py-purpose-line-by-line-guide-part-8.md`](018-semantic-analasis-py-purpose-line-by-line-guide-part-8.md), [`019-semantic-analasis-py-purpose-line-by-line-guide-part-9.md`](019-semantic-analasis-py-purpose-line-by-line-guide-part-9.md), [`020-semantic-analasis-py-purpose-line-by-line-guide-part-10.md`](020-semantic-analasis-py-purpose-line-by-line-guide-part-10.md), [`021-semantic-analasis-py-purpose-line-by-line-guide-part-11.md`](021-semantic-analasis-py-purpose-line-by-line-guide-part-11.md), [`022-semantic-analasis-py-purpose-line-by-line-guide-part-12.md`](022-semantic-analasis-py-purpose-line-by-line-guide-part-12.md) |
| `bytecoding.py` | The LLVM IR backend | [`023-bytecoding-py-purpose-line-by-line-guide-part-1.md`](023-bytecoding-py-purpose-line-by-line-guide-part-1.md), [`024-bytecoding-py-purpose-line-by-line-guide-part-2.md`](024-bytecoding-py-purpose-line-by-line-guide-part-2.md), [`025-bytecoding-py-purpose-line-by-line-guide-part-3.md`](025-bytecoding-py-purpose-line-by-line-guide-part-3.md), [`026-bytecoding-py-purpose-line-by-line-guide-part-4.md`](026-bytecoding-py-purpose-line-by-line-guide-part-4.md), [`027-bytecoding-py-purpose-line-by-line-guide-part-5.md`](027-bytecoding-py-purpose-line-by-line-guide-part-5.md), [`028-bytecoding-py-purpose-line-by-line-guide-part-6.md`](028-bytecoding-py-purpose-line-by-line-guide-part-6.md), [`029-bytecoding-py-purpose-line-by-line-guide-part-7.md`](029-bytecoding-py-purpose-line-by-line-guide-part-7.md), [`030-bytecoding-py-purpose-line-by-line-guide-part-8.md`](030-bytecoding-py-purpose-line-by-line-guide-part-8.md), [`031-bytecoding-py-purpose-line-by-line-guide-part-9.md`](031-bytecoding-py-purpose-line-by-line-guide-part-9.md), [`032-bytecoding-py-purpose-line-by-line-guide-part-10.md`](032-bytecoding-py-purpose-line-by-line-guide-part-10.md), [`033-bytecoding-py-purpose-line-by-line-guide-part-11.md`](033-bytecoding-py-purpose-line-by-line-guide-part-11.md), [`034-bytecoding-py-purpose-line-by-line-guide-part-12.md`](034-bytecoding-py-purpose-line-by-line-guide-part-12.md), [`035-bytecoding-py-purpose-line-by-line-guide-part-13.md`](035-bytecoding-py-purpose-line-by-line-guide-part-13.md), [`036-bytecoding-py-purpose-line-by-line-guide-part-14.md`](036-bytecoding-py-purpose-line-by-line-guide-part-14.md), [`037-bytecoding-py-purpose-line-by-line-guide-part-15.md`](037-bytecoding-py-purpose-line-by-line-guide-part-15.md), [`038-bytecoding-py-purpose-line-by-line-guide-part-16.md`](038-bytecoding-py-purpose-line-by-line-guide-part-16.md) |
| `compiling.py` | Compilation and execution driver | [`039-compiling-py-purpose-line-by-line-guide-part-1.md`](039-compiling-py-purpose-line-by-line-guide-part-1.md), [`040-compiling-py-purpose-line-by-line-guide-part-2.md`](040-compiling-py-purpose-line-by-line-guide-part-2.md), [`041-compiling-py-purpose-line-by-line-guide-part-3.md`](041-compiling-py-purpose-line-by-line-guide-part-3.md), [`042-compiling-py-purpose-line-by-line-guide-part-4.md`](042-compiling-py-purpose-line-by-line-guide-part-4.md), [`043-compiling-py-purpose-line-by-line-guide-part-5.md`](043-compiling-py-purpose-line-by-line-guide-part-5.md) |
| `linker.py` | Thin wrapper around the system C compiler for compiling ` | [`044-linker-py-purpose-line-by-line-guide-part-1.md`](044-linker-py-purpose-line-by-line-guide-part-1.md) |
| `mainpie.py` | The `cpy` / `cpyte` CLI | [`045-mainpie-py-purpose-line-by-line-guide-part-1.md`](045-mainpie-py-purpose-line-by-line-guide-part-1.md), [`046-mainpie-py-purpose-line-by-line-guide-part-2.md`](046-mainpie-py-purpose-line-by-line-guide-part-2.md), [`047-mainpie-py-purpose-line-by-line-guide-part-3.md`](047-mainpie-py-purpose-line-by-line-guide-part-3.md) |
| `formatter.py` | Pretty-prints a parsed AST back to canonical ` | [`048-formatter-py-purpose-line-by-line-guide-part-1.md`](048-formatter-py-purpose-line-by-line-guide-part-1.md), [`049-formatter-py-purpose-line-by-line-guide-part-2.md`](049-formatter-py-purpose-line-by-line-guide-part-2.md) |
| `lsp_server.py` | Language Server Protocol server built on pygls | [`050-lsp-server-py-purpose-line-by-line-guide-part-1.md`](050-lsp-server-py-purpose-line-by-line-guide-part-1.md), [`051-lsp-server-py-purpose-line-by-line-guide-part-2.md`](051-lsp-server-py-purpose-line-by-line-guide-part-2.md), [`052-lsp-server-py-purpose-line-by-line-guide-part-3.md`](052-lsp-server-py-purpose-line-by-line-guide-part-3.md), [`053-lsp-server-py-purpose-line-by-line-guide-part-4.md`](053-lsp-server-py-purpose-line-by-line-guide-part-4.md), [`054-lsp-server-py-purpose-line-by-line-guide-part-5.md`](054-lsp-server-py-purpose-line-by-line-guide-part-5.md), [`055-lsp-server-py-purpose-line-by-line-guide-part-6.md`](055-lsp-server-py-purpose-line-by-line-guide-part-6.md) |
| `extension_hooks.py` | CPM package extension mechanism: `HookStage`, `HookDispatcher`, `CompilerContext`, and import-scoped hook loading | [`056-extension-hooks-py-purpose-line-by-line-guide-part-1.md`](056-extension-hooks-py-purpose-line-by-line-guide-part-1.md), [`057-extension-hooks-py-purpose-line-by-line-guide-part-2.md`](057-extension-hooks-py-purpose-line-by-line-guide-part-2.md), [`058-extension-hooks-py-purpose-line-by-line-guide-part-3.md`](058-extension-hooks-py-purpose-line-by-line-guide-part-3.md), [`059-extension-hooks-py-purpose-line-by-line-guide-part-4.md`](059-extension-hooks-py-purpose-line-by-line-guide-part-4.md) |
| `package_manifest.py` | Parses CPM `manifest` metadata, resolves installed `@std/*` / package versions, locates ` | [`060-package-manifest-py-purpose-line-by-line-guide-part-1.md`](060-package-manifest-py-purpose-line-by-line-guide-part-1.md), [`061-package-manifest-py-purpose-line-by-line-guide-part-2.md`](061-package-manifest-py-purpose-line-by-line-guide-part-2.md) |
| `clib.py` | Resolves `import` of C libraries by locating `libclang`, parsing headers into C declarations, and mapping C types to Cpyte types (plus a hand-written table of common libc/libm symbols) | [`062-clib-py-purpose-line-by-line-guide-part-1.md`](062-clib-py-purpose-line-by-line-guide-part-1.md), [`063-clib-py-purpose-line-by-line-guide-part-2.md`](063-clib-py-purpose-line-by-line-guide-part-2.md), [`064-clib-py-purpose-line-by-line-guide-part-3.md`](064-clib-py-purpose-line-by-line-guide-part-3.md) |
| `optimizations.py` | Pure helper functions for the emitter's optimization lanes: constant folding of integer expressions with correct 64-bit width tracking, Fibonacci pattern recognition with a small lookup table, power-of-two/log2 helpers, and loop alias-risk/invariant analysis | [`065-optimizations-py-purpose-line-by-line-guide-part-1.md`](065-optimizations-py-purpose-line-by-line-guide-part-1.md), [`066-optimizations-py-purpose-line-by-line-guide-part-2.md`](066-optimizations-py-purpose-line-by-line-guide-part-2.md) |
| `__init__.py` | Single-sources `__version__` (used by `cpy --version` and `pyproject | [`067-init-py-purpose-line-by-line-guide-part-1.md`](067-init-py-purpose-line-by-line-guide-part-1.md) |
| `__main__.py` | Allows `python -m cpyte` to dispatch into the CLI entry point | [`068-main-py-purpose-line-by-line-guide-part-1.md`](068-main-py-purpose-line-by-line-guide-part-1.md) |
| `ui.py` | ANSI color/style helpers and consistent terminal status messages for the CLI | [`069-ui-py-purpose-line-by-line-guide-part-1.md`](069-ui-py-purpose-line-by-line-guide-part-1.md) |
| `update_check.py` | Queries the release registry for newer versions and prints upgrade notices | [`070-update-check-py-purpose-line-by-line-guide-part-1.md`](070-update-check-py-purpose-line-by-line-guide-part-1.md) |
| `generate_bc.py` | Developer tool that compiles the C runtime sources to LLVM bitcode, compresses and base64-encodes them, and regenerates `_runtime_bc | [`071-generate-bc-py-purpose-line-by-line-guide-part-1.md`](071-generate-bc-py-purpose-line-by-line-guide-part-1.md) |
| `opreof_opt.py` | Reference-only OProof expression-rewrite experiments | [`072-opreof-opt-py-purpose-line-by-line-guide-part-1.md`](072-opreof-opt-py-purpose-line-by-line-guide-part-1.md) |
| `opreof_pipeline.py` | Reference-only OProof verification pipeline used by the test oracle `test/test_opreof_proofs | [`073-opreof-pipeline-py-purpose-line-by-line-guide-part-1.md`](073-opreof-pipeline-py-purpose-line-by-line-guide-part-1.md) |
| `elf2sef.py` | Converts ELF executables into the project's SEF simple-executable format | [`074-elf2sef-py-purpose-line-by-line-guide-part-1.md`](074-elf2sef-py-purpose-line-by-line-guide-part-1.md), [`075-elf2sef-py-purpose-line-by-line-guide-part-2.md`](075-elf2sef-py-purpose-line-by-line-guide-part-2.md) |
| `sef.py` | Defines SEF headers, segment records, and reader/writer logic | [`076-sef-py-purpose-line-by-line-guide-part-1.md`](076-sef-py-purpose-line-by-line-guide-part-1.md), [`077-sef-py-purpose-line-by-line-guide-part-2.md`](077-sef-py-purpose-line-by-line-guide-part-2.md) |
| `mksef.py` | CLI helper to assemble SEF images from components | [`078-mksef-py-purpose-line-by-line-guide-part-1.md`](078-mksef-py-purpose-line-by-line-guide-part-1.md) |
| `scorpion_abi.py` | riscv32 Scorpion target ABI constants and mangling/calling-convention helpers | [`079-scorpion-abi-py-purpose-line-by-line-guide-part-1.md`](079-scorpion-abi-py-purpose-line-by-line-guide-part-1.md) |
| `winjit_patch.py` | Windows JIT support: patches unresolved runtime symbols and installs the GCC stub needed by MCJIT on Windows hosts | [`080-winjit-patch-py-purpose-line-by-line-guide-part-1.md`](080-winjit-patch-py-purpose-line-by-line-guide-part-1.md) |
| `_runtime_bc.py` | Generated module holding the zlib-compressed, base64-encoded LLVM bitcode of the C runtime; `load_runtime_bc()` decodes and parses it into an `llvmlite` module | [`081-runtime-bc-py-purpose-line-by-line-guide-part-1.md`](081-runtime-bc-py-purpose-line-by-line-guide-part-1.md) |
| `_bignum_bc.py` | Generated module holding the zlib-compressed, base64-encoded LLVM bitcode of the GMP/MPFR bignum runtime; `load_bignum_bc()` decodes and parses it | [`082-bignum-bc-py-purpose-line-by-line-guide-part-1.md`](082-bignum-bc-py-purpose-line-by-line-guide-part-1.md) |
| `runtime.c` | Core C runtime linked into every program: console input/output, `str`/`dynamic` operations, exception unwinding helpers, dynamic-slot tables, and builtin support functions called from emitted LLVM IR | [`083-runtime-c-purpose-line-by-line-guide-part-1.md`](083-runtime-c-purpose-line-by-line-guide-part-1.md), [`084-runtime-c-purpose-line-by-line-guide-part-2.md`](084-runtime-c-purpose-line-by-line-guide-part-2.md), [`085-runtime-c-purpose-line-by-line-guide-part-3.md`](085-runtime-c-purpose-line-by-line-guide-part-3.md) |
| `gc_runtime.c` | Concurrent tri-color mark GC wrapping the embedded `ugc` collector: background collector thread, conservative stack scanning, object tracking, TLAB allocator, and write barrier preserving the tri-color invariant | [`086-gc-runtime-c-purpose-line-by-line-guide-part-1.md`](086-gc-runtime-c-purpose-line-by-line-guide-part-1.md), [`087-gc-runtime-c-purpose-line-by-line-guide-part-2.md`](087-gc-runtime-c-purpose-line-by-line-guide-part-2.md), [`088-gc-runtime-c-purpose-line-by-line-guide-part-3.md`](088-gc-runtime-c-purpose-line-by-line-guide-part-3.md) |
| `gc_runtime_addition.c` | Extra GC support hooks layered on `gc_runtime | [`089-gc-runtime-addition-c-purpose-line-by-line-guide-part-1.md`](089-gc-runtime-addition-c-purpose-line-by-line-guide-part-1.md) |
| `bignum.c` | GMP/MPFR-backed runtime for `big` and `ubig`: each value is a heap-allocated `__mpz_struct`, arithmetic returns fresh values without mutating operands, and `ubigint_*` implements unsigned semantics (underflow-checked subtraction, magnitude bitwise ops) | [`090-bignum-c-purpose-line-by-line-guide-part-1.md`](090-bignum-c-purpose-line-by-line-guide-part-1.md) |
| `floats_runtime.c` | MPFR-backed floating-point runtime helpers used by emitted IR | [`091-floats-runtime-c-purpose-line-by-line-guide-part-1.md`](091-floats-runtime-c-purpose-line-by-line-guide-part-1.md), [`092-floats-runtime-c-purpose-line-by-line-guide-part-2.md`](092-floats-runtime-c-purpose-line-by-line-guide-part-2.md) |
| `runpy_runtime.c` | Runtime support for `runpy` / embedded script execution | [`093-runpy-runtime-c-purpose-line-by-line-guide-part-1.md`](093-runpy-runtime-c-purpose-line-by-line-guide-part-1.md), [`094-runpy-runtime-c-purpose-line-by-line-guide-part-2.md`](094-runpy-runtime-c-purpose-line-by-line-guide-part-2.md) |
| `runtime_scorpion.c` | riscv32 Scorpion target runtime primitives (syscalls, IO, heap) | [`095-runtime-scorpion-c-purpose-line-by-line-guide-part-1.md`](095-runtime-scorpion-c-purpose-line-by-line-guide-part-1.md), [`096-runtime-scorpion-c-purpose-line-by-line-guide-part-2.md`](096-runtime-scorpion-c-purpose-line-by-line-guide-part-2.md) |
| `winjit_stubs.c` | Windows JIT helper stubs such as the `___chkstk_ms` inline-asm symbol | [`097-winjit-stubs-c-purpose-line-by-line-guide-part-1.md`](097-winjit-stubs-c-purpose-line-by-line-guide-part-1.md) |
| `ugc.h` | Public header of the embedded ugc collector: types, macros, and API declarations | [`098-ugc-h-purpose-line-by-line-guide-part-1.md`](098-ugc-h-purpose-line-by-line-guide-part-1.md) |
| `bignum_protos.h` | Prototypes shared between the bignum implementation and generated code | [`099-bignum-protos-h-purpose-line-by-line-guide-part-1.md`](099-bignum-protos-h-purpose-line-by-line-guide-part-1.md) |

