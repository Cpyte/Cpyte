"""Function-pointer signature helpers shared by parser, semantic and codegen.

cpyte stores function pointers in ordinary pointer types (typically `void*` /
`*void`), while semantic analysis and the LSP track the *call signature*
associated with a symbol:

    *void c = (*a)(int, str) -> int

`c` has LLVM storage type `void*`, but behaves as `fn(int, str) -> int` for
calls (`c(...)`, `(*c)(...)`), assignability checks and editor hover.

Canonical signature string: ``fn(<param types>) -> <return type>``.
"""

from __future__ import annotations


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split `text` on `sep`, ignoring separators inside <>, () or []."""
    parts: list[str] = []
    depth_angle = depth_paren = depth_bracket = 0
    current: list[str] = []
    for ch in text:
        if ch == "<":
            depth_angle += 1
        elif ch == ">":
            depth_angle = max(0, depth_angle - 1)
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
        if (
            ch == sep
            and depth_angle == 0
            and depth_paren == 0
            and depth_bracket == 0
        ):
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    tail = "".join(current).strip()
    if tail or parts:
        parts.append(tail)
    return parts


def fn_type_str(params: list[str] | tuple[str, ...], ret: str) -> str:
    """Build a canonical function-pointer signature string."""
    return f"fn({', '.join(params)}) -> {ret}"


def fn_params_str(params, param_names=None) -> str:
    """Render source-style function-pointer parameters, preserving names if given."""
    if not param_names:
        return ", ".join(params)
    return ", ".join(
        f"{name}: {ptype}" if name else ptype
        for name, ptype in zip(param_names, params)
    )


def is_fn_type(t) -> bool:
    return isinstance(t, str) and t.startswith("fn(")


def parse_fn_type_str(t) -> tuple[list[str], str] | None:
    """Parse ``fn(p1, p2) -> ret`` into ``([p1, p2], ret)``.

    Returns None for anything that is not a well-formed canonical signature.
    """
    if not is_fn_type(t):
        return None
    inner = t[3:]
    depth_paren = depth_angle = depth_bracket = 0
    close = -1
    for i, ch in enumerate(inner):
        if ch == "(":
            depth_paren += 1
        elif ch == ")":
            if depth_paren == 0:
                close = i
                break
            depth_paren -= 1
        elif ch == "<":
            depth_angle += 1
        elif ch == ">":
            depth_angle = max(0, depth_angle - 1)
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
    if close < 0:
        return None
    params_str = inner[:close].strip()
    rest = inner[close + 1 :].strip()
    if not rest.startswith("->"):
        return None
    ret = rest[2:].strip()
    if not ret:
        return None
    params = [] if not params_str else split_top_level(params_str)
    return params, ret


def fn_type_matches(a: str, b: str, resolve=None) -> bool:
    """Compare two canonical signatures, optionally resolving type aliases."""
    pa = parse_fn_type_str(a)
    pb = parse_fn_type_str(b)
    if pa is None or pb is None:
        return False
    ap, ar = pa
    bp, br = pb
    if resolve is not None:
        ap = [resolve(p) for p in ap]
        bp = [resolve(p) for p in bp]
        ar = resolve(ar)
        br = resolve(br)
    return ap == bp and ar == br
