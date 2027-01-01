"""Parse Cpyte tokens into the syntax-tree nodes consumed by later stages.

The parser owns grammar decisions and source locations. Semantic meaning,
symbol resolution, and LLVM lowering are handled by separate compiler stages.
"""

import re
from typing import Any

from .fnptr import fn_type_str
from .int_types import INT_TYPE_INFO
from .lexar import Lexer, Token, TokenType, _unescape_run

# `T[N]` (fixed-size array type, e.g. `int[5]`, `dynamic[1]`) vs `T[]`
# (dynamic array type). A fixed-array suffix carries a numeric literal size;
# in `dynamic[1]` the `dynamic` is the element type, NOT a marker for a
# runtime-typed array.
_FIXED_ARRAY_RE = re.compile(r"^(.*?)\[(\d+)\]$")

# Set by parse_file() so expression dispatch respects --no-userspace too.
_parser_extensions_enabled = True

try:
    from .extension_hooks import get_global_hook_dispatcher
except ImportError:  # pragma: no cover - extension_hooks is always shipped
    get_global_hook_dispatcher = None  # type: ignore[assignment]

# User-declared type names (structs, type aliases, classes) collected in a
# pre-scan so bare-name casts like `(MyInt)x` are recognized as casts at parse
# time. Reset per parse_file().
_user_type_names: set[str] = set()


def _pre_scan_user_types(tokens):
    """Collect identifiers declared as struct/type/class so the parser can
    recognize casts to user-defined types even without a pointer suffix."""
    global _user_type_names
    names = set()
    i = 0
    n = len(tokens)
    while i < n:
        t = tokens[i]
        if t.type == TokenType.KEYWORD and t.value in ("struct", "union", "type", "class"):
            j = i + 1
            if j < n and tokens[j].type == TokenType.IDENTIFIER:
                names.add(tokens[j].value)
                i = j + 1
                continue
        i += 1
    _user_type_names = names
    return names


def _loc(node):
    token = getattr(node, "_token", None)
    if token:
        return f"L{token.line}:{token.column}"
    return "<unknown>"


class Node:
    """Base class for all AST nodes."""

    __slots__ = ()


class Number(Node):
    inferred_type: str | None
    __slots__ = ("_token", "inferred_type", "is_bool", "is_char", "value")

    def __init__(
        self, value: str, token=None, is_bool: bool = False, is_char: bool = False
    ):
        self.value = value
        self._token = token
        self.inferred_type = None
        self.is_bool = is_bool
        self.is_char = is_char

    def __repr__(self):
        return f"Number({self.value})"


class String(Node):
    __slots__ = ("_token", "inferred_type", "value")

    def __init__(self, value: str, token=None):
        self.value = value
        self._token = token

    def __repr__(self):
        return f"String({self.value})"


class FString(Node):
    __slots__ = ("_token", "inferred_type", "parts")

    def __init__(self, parts: list, token=None):
        self.parts = parts
        self._token = token

    def __repr__(self):
        return f"FString({self.parts})"


class Variable(Node):
    __slots__ = (
        "_dunder_via",
        "_token",
        "const_value",
        "dynamic",
        "inferred_type",
        "name",
    )

    def __init__(self, name: str, token=None):
        self.name = name
        self._token = token
        self.const_value = None
        self._dunder_via = None

    def __repr__(self):
        return f"Variable({self.name})"

    @property
    def token(self):
        return self._token


class ListLit(Node):
    __slots__ = ("_token", "inferred_type", "items")

    def __init__(self, items: list, token=None):
        self.items = items
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"ListLit({self.items})"


class Call(Node):
    __slots__ = (
        "_token",
        "args",
        "callee",
        "inferred_type",
        "meta",
        "param_types",
    )

    def __init__(self, callee, args: list, token=None):
        self.callee = callee
        self.args = args
        self._token = token
        self.inferred_type = None
        self.param_types = None
        self.meta = None

    def __repr__(self):
        return f"Call({self.callee}, {self.args})"


class Index(Node):
    inferred_type: str | None
    __slots__ = ("_token", "index", "inferred_type", "obj")

    def __init__(self, obj, index, token=None):
        self.obj = obj
        self.index = index
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"Index({self.obj}, {self.index})"


class Attr(Node):
    inferred_type: str | None
    __slots__ = (
        "_enum_member_value",
        "_token",
        "inferred_type",
        "meta",
        "name",
        "obj",
    )

    def __init__(self, obj, name: str, token=None):
        self.obj = obj
        self.name = name
        self._token = token
        self._enum_member_value = None
        self.inferred_type = None
        self.meta = None

    def __repr__(self):
        return f"Attr({self.obj}, {self.name})"


class UnaryOp(Node):
    inferred_type: str | None
    __slots__ = ("_token", "inferred_type", "op", "operand")

    def __init__(self, op: TokenType, operand, token=None):
        self.op = op
        self.operand = operand
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"UnaryOp({self.op.name}, {self.operand})"


class BinOp(Node):
    inferred_type: str | None
    __slots__ = ("_token", "inferred_type", "left", "op", "right")

    def __init__(self, left, op: TokenType, right, token=None):
        self.left = left
        self.op = op
        self.right = right
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"BinOp({self.left}, {self.op.name}, {self.right})"


class KeywordArg(Node):
    """A call argument written as `name=value`.

    Semantic analysis resolves it against the callee's parameter list and
    rewrites the call's `args` into a plain positional list, so code
    generation only ever sees ordinary expressions.
    """

    __slots__ = ("_token", "inferred_type", "name", "value")

    def __init__(self, name: str, value, token=None):
        self.name = name
        self.value = value
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"KeywordArg({self.name}={self.value})"


class IfExp(Node):
    """Python conditional expression: `body if cond else orelse`.

    Precedence sits below `or` (as in CPython's grammar: the body and the
    condition are `or_test`s, only the else-branch may nest another ternary),
    so it is parsed by a thin wrapper around _parse_binary rather than inside
    the binary loop.
    """

    inferred_type: str | None
    __slots__ = ("_token", "body", "cond", "inferred_type", "orelse")

    def __init__(self, body, cond, orelse, token=None):
        self.body = body
        self.cond = cond
        self.orelse = orelse
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"IfExp({self.body}, {self.cond}, {self.orelse})"


class CCode(Node):
    inferred_type: str | None
    __slots__ = (
        "_token",
        "includes",
        "inferred_type",
        "src_file",
        "src_line",
        "symbols",
        "value",
        "var_names",
    )

    def __init__(self, value: str, token=None):
        self.value = value
        self._token = token
        self.inferred_type = None
        self.symbols = None
        self.var_names = None
        self.includes = None
        self.src_file = None
        self.src_line = None

    def __repr__(self):
        return f"CCode({self.value!r})"


class LLVMblock(Node):
    inferred_type: str | None
    __slots__ = ("_token", "inferred_type", "is_unsafe", "value")

    def __init__(self, value: str, is_unsafe: bool, token=None):
        self.value = value
        self._token = token
        self.is_unsafe = is_unsafe
        self.inferred_type = None

    def __repr__(self):
        return f"LLVM({self.value!r})"


class Llvm(Node):
    inferred_type: str | None
    __slots__ = ("_token", "inferred_type", "symbols", "unsafe", "value", "var_names")

    def __init__(self, value: str, unsafe: bool = False, token=None):
        self.value = value
        self.unsafe = unsafe
        self._token = token
        self.inferred_type = None
        self.symbols = None
        self.var_names = None

    def __repr__(self):
        return f"Llvm({self.value!r}, unsafe={self.unsafe})"


_PREC = {
    TokenType.POW: 80,
    TokenType.STAR: 70,
    TokenType.SLASH: 70,
    TokenType.SLASH_SLASH: 70,
    TokenType.PERCENT: 70,
    TokenType.PLUS: 60,
    TokenType.MINUS: 60,
    TokenType.SHL: 50,
    TokenType.SHR: 50,
    TokenType.GREATER: 40,
    TokenType.LESS: 40,
    TokenType.GREATER_EQ: 40,
    TokenType.LESS_EQ: 40,
    TokenType.EQ_EQ: 40,
    TokenType.NOT_EQ: 40,
    TokenType.AMPERSAND: 30,
    TokenType.CARET: 20,
    TokenType.PIPE: 10,
    TokenType.AND: 5,
    TokenType.OR: 3,
}

_BINARY_OPS = set(_PREC.keys())

# `in` is lexed as a generic KEYWORD (shared with if/while/for etc.), but as an
# infix operator it denotes dynamic-list membership. It gets comparison-level
# precedence (same as ==/!=) so `x in list` binds looser than arithmetic but
# tighter than `and`/`or`. It is NOT added to _BINARY_OPS (which is keyed by
# TokenType, and every KEYWORD shares TokenType.KEYWORD); instead both the
# recursive and iterative binary parsers special-case it via _is_in_infix below.
IN_PREC = 40


def _is_in_infix(tokens: list[Token], pos: int) -> bool:
    tok = tokens[pos] if pos < len(tokens) else None
    return bool(tok is not None and tok.type == TokenType.KEYWORD and tok.value == "in")


# Maximum nesting depth for recursive expression parsing. Past this limit the
# parser switches to a fully-iterative Pratt fallback (_parse_expr_iterative)
# so that pathologically deep expressions can never overflow the interpreter
# stack. Kept well below Python's default recursion limit (1000): each nesting
# level costs up to ~6 interpreter frames.
_EXPR_DEPTH_LIMIT = 120

_expr_depth = 0

_UNARY_PREFIX_TYPES = {
    TokenType.MINUS,
    TokenType.PLUS,
    TokenType.NOT,
    TokenType.TILDE,
    TokenType.POW,
    TokenType.STAR,
    TokenType.AMPERSAND,
    TokenType.MINUS_MINUS,
}


def _skip_expr_newlines(tokens: list[Token], pos: int) -> int:
    while pos < len(tokens) and tokens[pos].type in (
        TokenType.NEWLINE,
        TokenType.INDENT,
        TokenType.DEDENT,
    ):
        pos += 1
    return pos


def _wrap_unary_prefixes(prefixes, node):
    """Apply a collected run of unary prefix operators to a node, outside-in.

    Mirrors the recursive _parse_unary wrapping exactly: the outermost prefix is
    applied last. POW denotes the double-deref `**x`.
    """
    for op in reversed(prefixes):
        if op.type == TokenType.STAR:
            node = Deref(node, token=op)
        elif op.type == TokenType.AMPERSAND:
            node = AddrOf(node, token=op)
        elif op.type == TokenType.POW:
            inner = Deref(node)
            node = Deref(inner)
        else:
            node = UnaryOp(op.type, node, token=op)
    return node


class ParseError(Exception):
    def __init__(self, msg: str, token: Token | None = None):
        self.token = token
        loc = f" at L{token.line}:{token.column}" if token else ""
        super().__init__(f"{msg}{loc}")


class TernaryParseError(ParseError):
    """A malformed conditional expression.

    A distinct subclass because statement dispatch speculatively tries
    `parse_var_decl` inside `except ParseError: pass` (to tell `int x` from an
    `int(x)` call). Without a dedicated type that bare `except` would swallow
    the real diagnostic and the user would just see "Expected newline after
    statement". Re-raised ahead of the general handler where it matters.
    """


def _prec(tok: Token) -> int:
    return _PREC.get(tok.type, 0)


def parse_expression(tokens: list[Token], pos: int = 0):
    return _parse_ternary(tokens, pos)


def _parse_ternary(tokens: list[Token], pos: int):
    """`body if cond else orelse` — Python's conditional expression.

    Sits below `or` in precedence, so it wraps the whole binary parse instead
    of joining the operator loop. Only the else-branch recurses (matching
    CPython's `or_test ['if' or_test 'else' ternary]`), which makes
    `a if b else c if d else e` right-associative.

    Living outside _parse_binary means the depth-limit iterative fallback in
    there is inherited for free: a deep ternary still parses because the `if`
    check happens after control returns from the iterative parser.
    """
    body, pos = _parse_binary(tokens, pos, 0)
    if pos < len(tokens) and tokens[pos].type == TokenType.QUESTION:
        # C-style `cond ? then : orelse`. The middle branch may itself be a
        # conditional (excluded from the else branch's right-associativity),
        # so it is parsed with the full ternary grammar.
        tok = tokens[pos]
        pos += 1
        pos = _skip_expr_newlines(tokens, pos)
        then, pos = _parse_ternary(tokens, pos)
        pos = _skip_expr_newlines(tokens, pos)
        if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
            raise TernaryParseError('Expected ":" in conditional expression', tok)
        pos += 1
        pos = _skip_expr_newlines(tokens, pos)
        orelse, pos = _parse_ternary(tokens, pos)
        return IfExp(then, body, orelse, token=tok), pos
    if not _is_ternary_if(tokens, pos):
        return body, pos
    tok = tokens[pos]
    pos += 1
    cond, pos = _parse_binary(tokens, pos, 0)
    pos = _skip_expr_newlines(tokens, pos)
    if pos >= len(tokens) or not (
        tokens[pos].type == TokenType.KEYWORD and tokens[pos].value == "else"
    ):
        raise TernaryParseError('Expected "else" in conditional expression', tok)
    pos += 1
    orelse, pos = _parse_ternary(tokens, pos)
    return IfExp(body, cond, orelse, token=tok), pos


def _is_ternary_if(tokens: list[Token], pos: int) -> bool:
    return (
        pos < len(tokens)
        and tokens[pos].type == TokenType.KEYWORD
        and tokens[pos].value == "if"
    )


def _parse_binary(tokens: list[Token], pos: int, min_prec: int):
    global _expr_depth
    _expr_depth += 1
    try:
        if _expr_depth > _EXPR_DEPTH_LIMIT:
            return _parse_expr_iterative(tokens, pos, min_prec)

        left, pos = _parse_unary(tokens, pos)

        while pos < len(tokens) and (
            (tokens[pos].type in _BINARY_OPS and _prec(tokens[pos]) >= min_prec)
            or (_is_in_infix(tokens, pos) and IN_PREC >= min_prec)
        ):
            op = tokens[pos]
            pos += 1
            while pos < len(tokens) and tokens[pos].type in (
                TokenType.NEWLINE,
                TokenType.INDENT,
                TokenType.DEDENT,
            ):
                pos += 1
            # `**` is the one right-associative operator (2 ** 3 ** 2 is
            # 2 ** (3 ** 2)); everything else binds left, which means parsing
            # the right-hand side one level tighter so `a - b + c` folds to
            # `(a - b) + c` rather than `a - (b + c)`.
            if op.type == TokenType.KEYWORD:
                next_prec = IN_PREC + 1
            elif op.type == TokenType.POW:
                next_prec = _prec(op)
            else:
                next_prec = _prec(op) + 1
            right, pos = _parse_binary(tokens, pos, next_prec)
            left = BinOp(left, op.type, right, token=op)

        return left, pos
    finally:
        _expr_depth -= 1


def _parse_unary(tokens: list[Token], pos: int):
    pos = _skip_expr_newlines(tokens, pos)
    if pos >= len(tokens):
        raise ParseError("Unexpected end of expression")

    prefixes = []
    while pos < len(tokens) and tokens[pos].type in _UNARY_PREFIX_TYPES:
        prefixes.append(tokens[pos])
        pos += 1

    node, pos = _parse_atom(tokens, pos)
    node, pos = _parse_postfix(tokens, pos, node)
    return _wrap_unary_prefixes(prefixes, node), pos


def _try_parse_cast_type(tokens, pos):
    """Try to parse a type name for a C-style cast like (int), (size_t*), (float[]).
    Also accepts user-defined types (structs / type aliases / classes) as cast
    targets, e.g. ``(Point*)p`` or ``(MyInt)x``.

    Returns (type_string, new_pos) on success, or (None, original_pos) if not a cast.
    The returned type string retains pointer/array/ref suffixes, so ``(int*)x``
    decodes to a pointer cast rather than silently degrading to ``int``.
    """
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        return None, pos
    name = tokens[pos].value
    base = name
    pos += 1
    has_suffix = False
    while pos < len(tokens):
        t = tokens[pos].type
        if t == TokenType.STAR:
            base = _type_to_str(base) + "*"
            has_suffix = True
            pos += 1
        elif t == TokenType.POW:
            base = _type_to_str(base) + "**"
            has_suffix = True
            pos += 1
        elif t == TokenType.LBRACKET:
            if pos + 1 < len(tokens) and tokens[pos + 1].type == TokenType.RBRACKET:
                base = _type_to_str(base) + "[]"
                has_suffix = True
                pos += 2
            elif (
                isinstance(base, str)
                and pos + 2 < len(tokens)
                and tokens[pos + 1].type == TokenType.NUMBER
                and tokens[pos + 2].type == TokenType.RBRACKET
            ):
                # Fixed-size array cast target `(int[5])`, `(dynamic[1])`.
                size = tokens[pos + 1].value
                base = f"{base}[{size}]"
                has_suffix = True
                pos += 3
            else:
                break
        elif t == TokenType.AMPERSAND:
            base = _type_to_str(base) + "&"
            has_suffix = True
            pos += 1
        else:
            break
    # A bare (no-suffix) name is accepted as a cast target only when it is a
    # known builtin type or a user-declared type. Otherwise leave it to the
    # normal parenthesized-expression/call path to avoid ambiguity.
    if not has_suffix and name not in _TYPE_NAMES and name not in _user_type_names:
        return None, pos
    return base, pos


def _try_parse_fnptr_ref(tokens: list[Token], pos: int):
    """Parse `(*a)(p1, p2) -> ret` into a FuncPtrRef, or return (None, pos).

    This is the RHS of a function-pointer declaration such as::

        *void c = (*a)(int, str) -> int

    The leading `*` on the declaration is sugar: the actual LLVM type is the
    function pointer `int (*)(int, str)` described by this signature.
    """
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        return None, pos
    if (
        pos + 3 >= len(tokens)
        or tokens[pos + 1].type != TokenType.STAR
        or tokens[pos + 2].type
        not in (TokenType.IDENTIFIER, TokenType.KEYWORD)
        or tokens[pos + 3].type != TokenType.RPAREN
    ):
        return None, pos
    tok = tokens[pos]
    func_name = tokens[pos + 2].value
    assert func_name is not None
    i = pos + 4
    if i >= len(tokens) or tokens[i].type != TokenType.LPAREN:
        return None, pos
    names: list[str | None] = []
    try:
        params, i = _parse_fn_params(tokens, i, names)
        if params is None or i >= len(tokens) or tokens[i].type != TokenType.RETURNTYPE:
            return None, pos
        ret_val, i = parse_type(tokens, i + 1)
    except ParseError:
        return None, pos
    ret = _type_to_str(ret_val) if isinstance(ret_val, tuple) else ret_val
    return FuncPtrRef(func_name, params, ret, token=tok, param_names=names), i


def _parse_atom(tokens: list[Token], pos: int):
    tok = tokens[pos]

    if _parser_extensions_enabled and get_global_hook_dispatcher is not None:
        parsed = get_global_hook_dispatcher().parse_expression(
            tokens, pos, _make_parser_ctx(tokens, pos)
        )
        if parsed is not None:
            return parsed

    if tok.type == TokenType.KEYWORD and tok.value == "borrow":
        pos += 1
        mutable = False
        if (
            pos < len(tokens)
            and tokens[pos].type == TokenType.KEYWORD
            and tokens[pos].value == "mut"
        ):
            mutable = True
            pos += 1
        if pos >= len(tokens):
            raise ParseError("Expected expression after `borrow`", tok)
        operand, pos = parse_expression(tokens, pos)
        return BorrowExpr(operand, mutable=mutable, token=tok), pos

    if tok.type == TokenType.KEYWORD and tok.value == "move":
        pos += 1
        if pos >= len(tokens):
            raise ParseError("Expected expression after `move`", tok)
        operand, pos = parse_expression(tokens, pos)
        return MoveExpr(operand, token=tok), pos

    if tok.type == TokenType.NUMBER and tok.value == "67":
        pos += 1
        if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise ParseError('Expected ")" after 67()', tok)
            return Signed67(token=tok), pos + 1
        pos -= 1
        return Number("67", token=tok), pos + 1

    if tok.type == TokenType.NUMBER:
        assert tok.value is not None
        return Number(tok.value, token=tok), pos + 1

    if tok.type == TokenType.STRING:
        assert tok.value is not None
        return String(tok.value, token=tok), pos + 1

    if tok.type == TokenType.CHAR:
        assert tok.value is not None
        return Number(tok.value, token=tok, is_char=True), pos + 1

    if tok.type == TokenType.FSTRING:
        assert tok.value is not None
        parts = []
        for kind, payload in _split_fstring(tok.value):
            if kind == "lit":
                parts.append(
                    (
                        "lit",
                        payload
                        if getattr(tok, "raw", False)
                        else _unescape_run(payload),
                    )
                )
            else:
                expr_tokens = Lexer(payload + "\n").get_tokens()
                expr_node, _ = parse_expression(expr_tokens, 0)
                parts.append(("expr", expr_node))
        return FString(parts, token=tok), pos + 1

    if tok.type == TokenType.IDENTIFIER:
        assert tok.value is not None
        return Variable(tok.value, token=tok), pos + 1

    if tok.type == TokenType.KEYWORD and tok.value in (
        "true",
        "false",
        "True",
        "False",
        "null",
    ):
        if tok.value in ("true", "True"):
            val = "1"
        elif tok.value in ("false", "False"):
            val = "0"
        else:
            val = "0"
        return Number(
            val,
            token=tok,
            is_bool=tok.value in ("true", "True", "false", "False"),
        ), pos + 1

    if tok.type == TokenType.KEYWORD and tok.value == "input":
        pos += 1
        if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise ParseError('Expected ")" after input()', tok)
            return Input(token=tok), pos + 1
        raise ParseError('Expected "(" after input', tok)

    if tok.type == TokenType.KEYWORD and tok.value == "input_str":
        pos += 1
        if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise ParseError('Expected ")" after input_str()', tok)
            return InputStr(token=tok), pos + 1
        raise ParseError('Expected "(" after input_str', tok)

    if tok.type == TokenType.KEYWORD and tok.value == "input_big":
        pos += 1
        if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise ParseError('Expected ")" after input_big()', tok)
            return InputBig(token=tok), pos + 1
        raise ParseError('Expected "(" after input_big', tok)

    if tok.type == TokenType.KEYWORD and tok.value == "new":
        pos += 1
        base_type, pos = parse_type(tokens, pos)
        type_str = (
            _type_to_str(base_type) if isinstance(base_type, tuple) else base_type
        )
        size = None
        if pos < len(tokens) and tokens[pos].type == TokenType.LBRACKET:
            pos += 1
            size, pos = parse_expression(tokens, pos)
            if pos >= len(tokens) or tokens[pos].type != TokenType.RBRACKET:
                raise ParseError('Expected "]"', tok)
            pos += 1
        else:
            # `new int[5]` collapsed into the type string `int[5]` by parse_type;
            # recover the base type and the numeric size.
            m = _FIXED_ARRAY_RE.match(type_str)
            if m is not None:
                type_str = m.group(1)
                size = Number(m.group(2), token=tok)
        args = None
        if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
            # `new X(a, b, ...)` — constructor arguments for a class type.
            pos += 1
            args = []
            if pos < len(tokens) and tokens[pos].type != TokenType.RPAREN:
                while True:
                    arg, pos = parse_expression(tokens, pos)
                    args.append(arg)
                    if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                        pos += 1
                        continue
                    break
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise ParseError("Expected ')' after constructor arguments", tok)
            pos += 1
        return NewExpr(type_str, size, token=tok, args=args), pos

    if tok.type == TokenType.KEYWORD and tok.value == "asm":
        return parse_inline_asm(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "sizeof":
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
            raise ParseError('Expected "("', tok)
        pos += 1
        type_expr, pos = parse_type(tokens, pos)
        if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
            raise ParseError('Expected ")"', tok)
        pos += 1
        type_str = (
            _type_to_str(type_expr) if isinstance(type_expr, tuple) else type_expr
        )
        return SizeOf(type_str, token=tok), pos

    if tok.type == TokenType.LPAREN:
        fp, fp_end = _try_parse_fnptr_ref(tokens, pos)
        if fp is not None:
            return fp, fp_end
        save = pos + 1
        tp, tp_end = _try_parse_cast_type(tokens, save)
        if tp is not None:
            if tp_end < len(tokens) and tokens[tp_end].type == TokenType.RPAREN:
                after = tp_end + 1
                if after < len(tokens) and tokens[after].type not in (
                    TokenType.NEWLINE,
                    TokenType.RPAREN,
                    TokenType.RBRACKET,
                    TokenType.COMMA,
                    TokenType.COLON,
                    TokenType.EOF,
                ):
                    # Parse only the immediate cast operand (unary/postfix), NOT
                    # a greedy full expression. `(size_t)1 > cap` must mean
                    # `((size_t)1) > cap`; greedy parsing here made it
                    # `(size_t)(1 > cap)`, silently re-associating binary ops
                    # that follow the cast and corrupting comparisons like
                    # `b.bits + (size_t)1 > b.cap` (the bitvector grow bug).
                    expr, expr_pos = _parse_unary(tokens, after)
                    return CastExpr(tp, expr, token=tok), expr_pos
        pos = save
        node, pos = parse_expression(tokens, pos)
        if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
            raise ParseError("Expected closing parenthesis", tok)
        return node, pos + 1

    if tok.type == TokenType.LBRACKET:
        return _parse_list_literal(tokens, pos, tok)

    raise ParseError(
        f'Unexpected token in expression: {tok.type.name} "{tok.value}"', tok
    )


def _parse_list_literal(tokens, pos, tok):
    """Parse a `[item, item, ...]` literal starting at the opening bracket."""
    pos += 1
    items = []
    if pos < len(tokens) and tokens[pos].type != TokenType.RBRACKET:
        while True:
            item, pos = parse_expression(tokens, pos)
            items.append(item)
            if pos >= len(tokens):
                raise ParseError("Unterminated list literal", tok)
            if tokens[pos].type == TokenType.COMMA:
                pos += 1
                if pos < len(tokens) and tokens[pos].type == TokenType.RBRACKET:
                    break
                continue
            if tokens[pos].type == TokenType.RBRACKET:
                break
            raise ParseError('Expected "," or "]" in list literal', tokens[pos])
    if pos >= len(tokens) or tokens[pos].type != TokenType.RBRACKET:
        raise ParseError('Expected "]"', tok)
    return ListLit(items, token=tok), pos + 1


def _split_fstring(content: str) -> list:
    """Split raw f-string content into parts.

    Returns a list mixing tuples:
      ('lit', literal_text)      -- verbatim text
      ('expr', expression_text)  -- raw source of an interpolated {expr}
    Handles {{ }} escaping and brace-balanced expressions containing strings.
    """
    parts: list = []
    literal: list[str] = []
    i = 0
    n = len(content)

    def flush_literal():
        if literal:
            parts.append(("lit", "".join(literal)))
            literal.clear()

    while i < n:
        ch = content[i]
        if ch == "{":
            if i + 1 < n and content[i + 1] == "{":
                literal.append("{")
                i += 2
                continue
            flush_literal()
            expr_chars: list[str] = []
            depth = 1
            i += 1
            expr_quote = None
            while i < n:
                c = content[i]
                if expr_quote is not None:
                    expr_chars.append(c)
                    if c == "\\" and i + 1 < n:
                        expr_chars.append(content[i + 1])
                        i += 2
                        continue
                    if c == expr_quote:
                        expr_quote = None
                    i += 1
                    continue
                if c in ('"', "'"):
                    expr_quote = c
                    expr_chars.append(c)
                    i += 1
                    continue
                if c == "{":
                    depth += 1
                    expr_chars.append(c)
                    i += 1
                    continue
                if c == "}":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                    expr_chars.append(c)
                    i += 1
                    continue
                expr_chars.append(c)
                i += 1
            expr = "".join(expr_chars).strip()
            parts.append(("expr", expr))
            continue
        if ch == "}":
            if i + 1 < n and content[i + 1] == "}":
                literal.append("}")
                i += 2
                continue
            literal.append(ch)
            i += 1
            continue
        literal.append(ch)
        i += 1

    flush_literal()
    return parts


def _parse_call_args(tokens: list[Token], pos: int, callee):
    tok = tokens[pos]
    pos += 1
    args = []
    while pos < len(tokens) and tokens[pos].type != TokenType.RPAREN:
        # `name=value` is a keyword argument; a bare `name` is positional.
        if (
            tokens[pos].type == TokenType.IDENTIFIER
            and pos + 1 < len(tokens)
            and tokens[pos + 1].type == TokenType.EQUAL
        ):
            name_tok = tokens[pos]
            pos += 2
            value, pos = parse_expression(tokens, pos)
            args.append(KeywordArg(name_tok.value, value, token=name_tok))
        else:
            arg, pos = parse_expression(tokens, pos)
            args.append(arg)
        if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
            pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
        raise ParseError(
            'Expected ")" after arguments', tokens[pos] if pos < len(tokens) else None
        )
    return Call(callee, args, token=tok), pos + 1


def _parse_postfix(tokens: list[Token], pos: int, node):
    while pos < len(tokens) and (
        tokens[pos].type
        in (
            TokenType.LPAREN,
            TokenType.LBRACKET,
            TokenType.DOT,
        )
        or (tokens[pos].type == TokenType.KEYWORD and tokens[pos].value == "as")
    ):
        tok = tokens[pos]
        if tok.type == TokenType.KEYWORD and tok.value == "as":
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
                raise ParseError(
                    "Expected a class name after 'as'",
                    tokens[pos] if pos < len(tokens) else None,
                )
            name = tokens[pos].value
            assert name is not None
            pos += 1
            node = AsExpr(name, node, token=tok)
        elif tok.type == TokenType.LPAREN:
            node, pos = _parse_call_args(tokens, pos, node)
        elif tok.type == TokenType.LBRACKET:
            pos += 1
            index, pos = parse_expression(tokens, pos)
            if pos >= len(tokens) or tokens[pos].type != TokenType.RBRACKET:
                raise ParseError(
                    'Expected "]"', tokens[pos] if pos < len(tokens) else None
                )
            pos += 1
            node = Index(node, index, token=tok)
        elif tok.type == TokenType.DOT:
            pos += 1
            if pos >= len(tokens) or tokens[pos].type not in (
                TokenType.IDENTIFIER,
                TokenType.KEYWORD,
            ):
                raise ParseError(
                    "Expected attribute name",
                    tokens[pos] if pos < len(tokens) else None,
                )
            name = tokens[pos].value
            assert name is not None
            pos += 1
            node = Attr(node, name, token=tok)
    return node, pos


def _parse_expr_iterative(tokens: list[Token], pos: int, min_prec: int):
    """Fully-iterative Pratt parser used when recursion depth is exceeded.

    Produces exactly the same AST as the recursive _parse_binary/_parse_unary/
    _parse_postfix/_parse_atom combination (same associativity, precedence and
    postfix wrapping), but never recurses into the interpreter: nested parens,
    calls, indexes and right-associative chains are all handled through an
    explicit continuation stack, so arbitrarily deep expressions are safe.
    """
    vals: list = []
    frames: list = [("binary", min_prec)]

    while frames:
        frame = frames.pop()
        kind = frame[0]

        if kind == "binary":
            _, mp = frame
            frames.append(("binary_loop", mp))
            frames.append(("unary", []))

        elif kind == "unary":
            prefixes = frame[1]
            pos = _skip_expr_newlines(tokens, pos)
            if pos >= len(tokens):
                raise ParseError("Unexpected end of expression")
            while pos < len(tokens) and tokens[pos].type in _UNARY_PREFIX_TYPES:
                prefixes.append(tokens[pos])
                pos += 1
            frames.append(("postfix", prefixes))
            frames.append(("atom",))

        elif kind == "atom":
            tok = tokens[pos]
            if tok.type == TokenType.NUMBER and tok.value == "67":
                pos += 1
                if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
                    pos += 1
                    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                        raise ParseError('Expected ")" after 67()', tok)
                    pos += 1
                    vals.append(Signed67(token=tok))
                    continue
                vals.append(Number("67", token=tok))
                continue
            if tok.type == TokenType.NUMBER:
                assert tok.value is not None
                pos += 1
                vals.append(Number(tok.value, token=tok))
                continue
            if tok.type == TokenType.STRING:
                assert tok.value is not None
                pos += 1
                vals.append(String(tok.value, token=tok))
                continue
            if tok.type == TokenType.IDENTIFIER:
                assert tok.value is not None
                pos += 1
                vals.append(Variable(tok.value, token=tok))
                continue
            if tok.type == TokenType.KEYWORD and tok.value in (
                "true",
                "false",
                "True",
                "False",
                "null",
            ):
                val = "1" if tok.value in ("true", "True") else "0"
                pos += 1
                vals.append(
                    Number(
                        val,
                        token=tok,
                        is_bool=tok.value in ("true", "True", "false", "False"),
                    )
                )
                continue
            if tok.type == TokenType.KEYWORD and tok.value == "input":
                pos += 1
                if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
                    pos += 1
                    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                        raise ParseError('Expected ")" after input()', tok)
                    pos += 1
                    vals.append(Input(token=tok))
                    continue
                raise ParseError('Expected "(" after input', tok)
            if tok.type == TokenType.KEYWORD and tok.value == "input_str":
                pos += 1
                if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
                    pos += 1
                    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                        raise ParseError('Expected ")" after input_str()', tok)
                    pos += 1
                    vals.append(InputStr(token=tok))
                    continue
                raise ParseError('Expected "(" after input_str', tok)
            if tok.type == TokenType.KEYWORD and tok.value == "input_big":
                pos += 1
                if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
                    pos += 1
                    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                        raise ParseError('Expected ")" after input_big()', tok)
                    pos += 1
                    vals.append(InputBig(token=tok))
                    continue
                raise ParseError('Expected "(" after input_big', tok)
            if tok.type == TokenType.KEYWORD and tok.value == "new":
                pos += 1
                base_type, pos = parse_type(tokens, pos)
                type_str = (
                    _type_to_str(base_type)
                    if isinstance(base_type, tuple)
                    else base_type
                )
                if pos < len(tokens) and tokens[pos].type == TokenType.LBRACKET:
                    pos += 1
                    frames.append(("new_size_done", tok, type_str))
                    frames.append(("binary", 0))
                    continue
                m = _FIXED_ARRAY_RE.match(type_str)
                if m is not None:
                    type_str = m.group(1)
                    vals.append(
                        NewExpr(type_str, Number(m.group(2), token=tok), token=tok)
                    )
                else:
                    vals.append(NewExpr(type_str, None, token=tok))
                continue
            if tok.type == TokenType.KEYWORD and tok.value == "asm":
                node, pos = parse_inline_asm(tokens, pos)
                vals.append(node)
                continue
            if tok.type == TokenType.KEYWORD and tok.value == "sizeof":
                pos += 1
                if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
                    raise ParseError('Expected "("', tok)
                pos += 1
                type_expr, pos = parse_type(tokens, pos)
                if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                    raise ParseError('Expected ")"', tok)
                pos += 1
                type_str = (
                    _type_to_str(type_expr)
                    if isinstance(type_expr, tuple)
                    else type_expr
                )
                vals.append(SizeOf(type_str, token=tok))
                continue
            if tok.type == TokenType.LBRACKET:
                node, pos = _parse_list_literal(tokens, pos, tok)
                vals.append(node)
                continue

            if tok.type == TokenType.LPAREN:
                fp, fp_end = _try_parse_fnptr_ref(tokens, pos)
                if fp is not None:
                    pos = fp_end
                    vals.append(fp)
                    continue
                pos += 1
                frames.append(("paren_rparen", tok))
                frames.append(("binary", 0))
                continue
            raise ParseError(
                f'Unexpected token in expression: {tok.type.name} "{tok.value}"', tok
            )

        elif kind == "paren_rparen":
            tok = frame[1]
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise ParseError("Expected closing parenthesis", tok)
            pos += 1

        elif kind == "new_size_done":
            tok, type_str = frame[1], frame[2]
            size = vals.pop()
            if pos >= len(tokens) or tokens[pos].type != TokenType.RBRACKET:
                raise ParseError('Expected "]"', tok)
            pos += 1
            vals.append(NewExpr(type_str, size, token=tok))

        elif kind == "postfix":
            prefixes = frame[1]
            node = vals.pop()
            while pos < len(tokens) and (
                tokens[pos].type
                in (
                    TokenType.LPAREN,
                    TokenType.LBRACKET,
                    TokenType.DOT,
                )
                or (tokens[pos].type == TokenType.KEYWORD and tokens[pos].value == "as")
            ):
                ptok = tokens[pos]
                if ptok.type == TokenType.KEYWORD and ptok.value == "as":
                    pos += 1
                    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
                        raise ParseError(
                            "Expected a class name after 'as'",
                            tokens[pos] if pos < len(tokens) else None,
                        )
                    name = tokens[pos].value
                    assert name is not None
                    pos += 1
                    node = AsExpr(name, node, token=ptok)
                elif ptok.type == TokenType.LPAREN:
                    pos += 1
                    frames.append(("call_done", prefixes))
                    frames.append(("callargs", node, [], ptok))
                    break
                elif ptok.type == TokenType.LBRACKET:
                    pos += 1
                    frames.append(("index_done", prefixes, node, ptok))
                    frames.append(("binary", 0))
                    break
                else:
                    pos += 1
                    if pos >= len(tokens) or tokens[pos].type not in (
                        TokenType.IDENTIFIER,
                        TokenType.KEYWORD,
                    ):
                        raise ParseError(
                            "Expected attribute name",
                            tokens[pos] if pos < len(tokens) else None,
                        )
                    name = tokens[pos].value
                    assert name is not None
                    pos += 1
                    node = Attr(node, name, token=ptok)
            else:
                vals.append(_wrap_unary_prefixes(prefixes, node))

        elif kind == "call_done":
            prefixes = frame[1]
            frames.append(("postfix", prefixes))

        elif kind == "callargs":
            callee, args, call_tok = frame[1], frame[2], frame[3]
            if pos >= len(tokens):
                raise ParseError('Expected ")" after arguments', None)
            if tokens[pos].type == TokenType.RPAREN:
                pos += 1
                vals.append(Call(callee, args, token=call_tok))
                continue
            frames.append(("callarg_done", callee, args, call_tok))
            frames.append(("binary", 0))

        elif kind == "callarg_done":
            callee, args, call_tok = frame[1], frame[2], frame[3]
            args.append(vals.pop())
            if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                pos += 1
            frames.append(("callargs", callee, args, call_tok))

        elif kind == "index_done":
            prefixes, base, tok = frame[1], frame[2], frame[3]
            index = vals.pop()
            if pos >= len(tokens) or tokens[pos].type != TokenType.RBRACKET:
                raise ParseError(
                    'Expected "]"', tokens[pos] if pos < len(tokens) else None
                )
            pos += 1
            vals.append(Index(base, index, token=tok))
            frames.append(("postfix", prefixes))

        elif kind == "binary_loop":
            mp = frame[1]
            in_here = _is_in_infix(tokens, pos)
            if pos < len(tokens) and (
                (tokens[pos].type in _BINARY_OPS and _prec(tokens[pos]) >= mp)
                or (in_here and IN_PREC >= mp)
            ):
                op = tokens[pos]
                pos += 1
                pos = _skip_expr_newlines(tokens, pos)
                if op.type == TokenType.KEYWORD:
                    next_prec = IN_PREC + 1
                elif op.type == TokenType.POW:
                    next_prec = _prec(op)
                else:
                    next_prec = _prec(op) + 1
                frames.append(("binary_combine", mp, op))
                frames.append(("binary", next_prec))

        elif kind == "binary_combine":
            mp, op = frame[1], frame[2]
            right = vals.pop()
            left = vals.pop()
            vals.append(BinOp(left, op.type, right, token=op))
            frames.append(("binary_loop", mp))

    node = vals.pop()
    return node, pos


def parse_file(tokens: list[Token], pos: int = 0, enable_extensions: bool = True):
    """Parse tokens from ``pos`` and return the AST plus the next token index."""
    global _parser_extensions_enabled
    _parser_extensions_enabled = enable_extensions
    _pre_scan_user_types(tokens)
    nodes = []
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.EOF,
        TokenType.DEDENT,
    ):
        while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1

        if pos >= len(tokens) or tokens[pos].type in (TokenType.EOF, TokenType.DEDENT):
            break

        parsed = None
        if enable_extensions and get_global_hook_dispatcher is not None:
            parsed = get_global_hook_dispatcher().parse_statement(
                tokens, pos, _make_parser_ctx(tokens, pos)
            )
        if parsed is not None:
            node, pos = parsed
            nodes.append(node)
        else:
            node, pos = _parse_standard_statement(tokens, pos)
            nodes.append(node)

    return nodes, pos


_parser_ctx = None


def _make_parser_ctx(tokens, pos):
    """Build a lazily-cached CompilerContext for parser hooks."""
    global _parser_ctx
    if _parser_ctx is None:
        from .extension_hooks import CompilerContext

        _parser_ctx = CompilerContext(data={"astparse": _get_module_ref()})
    _parser_ctx.data["tokens"] = tokens
    _parser_ctx.data["pos"] = pos
    return _parser_ctx


def _get_module_ref():
    import sys

    return sys.modules.get(__name__)


def _parse_standard_statement(tokens: list[Token], pos: int):
    """Parse a statement using standard grammar (non-hooked)."""
    tok = tokens[pos]
    if tok.type == TokenType.AT_SIGN:
        node, pos = parse_at_def(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "def":
        node, pos = parse_def(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value in (
        "public",
        "private",
        "static",
        "virtual",
        "override",
    ):
        node, pos = parse_decorated_def(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "sealed":
        # `sealed class X:` — a closed, monomorphic class (no vtable).
        node, pos = parse_sealed_class(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "dataclass":
        # `dataclass class X:` — auto-synthesized `__init__`/`__eq__`/`__str__`.
        node, pos = parse_dataclass_class(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value in ("interface", "protocol"):
        # `interface I:` or `protocol I:` (minimal)
        node, pos = parse_protocol_class(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "class":
        node, pos = parse_class(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "struct":
        node, pos = parse_struct_def(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "union":
        node, pos = parse_struct_def(tokens, pos, is_union=True)
    elif tok.type == TokenType.KEYWORD and tok.value == "if":
        node, pos = parse_if(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "return":
        node, pos = parse_return(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "while":
        node, pos = parse_while(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "for":
        node, pos = parse_for(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "import":
        node, pos = parse_import(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "print":
        node, pos = parse_print(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "break":
        node, pos = parse_break(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "continue":
        node, pos = parse_continue(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "del":
        node, pos = parse_del(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "assert":
        node, pos = parse_assert(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "asm":
        node, pos = parse_inline_asm(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "ccode":
        node, pos = parse_ccode(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "llvm":
        node, pos = parse_llvm(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "unsafe":
        node, pos = parse_llvm(tokens, pos, unsafe=True)
    elif tok.type == TokenType.KEYWORD and tok.value == "switch":
        node, pos = parse_switch(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "try":
        node, pos = parse_try(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "raise":
        node, pos = parse_raise(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "enum":
        node, pos = parse_enum(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "type":
        node, pos = parse_type_alias(tokens, pos)
    elif tok.type == TokenType.KEYWORD and tok.value == "functionptr":
        node, pos = parse_functionptr_decl(tokens, pos)
    elif (tok.type == TokenType.IDENTIFIER and pos + 1 < len(tokens)) or (
        tok.type == TokenType.STAR
    ):
        if (
            tok.type == TokenType.STAR
            or tok.value in _TYPE_NAMES
            or _looks_like_type(tokens, pos)
        ):
            try:
                save = pos
                node, pos = parse_var_decl(tokens, pos)
                if node is None:
                    pos = save
                    node, pos = parse_expr_stmt(tokens, pos)
            except TernaryParseError:
                # Genuine error, not the `int x` vs `int(x)` ambiguity.
                raise
            except ParseError:
                pos = save
                node, pos = parse_expr_stmt(tokens, pos)
        else:
            node, pos = parse_expr_stmt(tokens, pos)
    else:
        node, pos = parse_expr_stmt(tokens, pos)

    return node, pos


def _parse_func_with_visibility(
    tokens: list[Token], pos: int, visibility: str | None, tok: Token
):
    if (
        pos < len(tokens)
        and tokens[pos].type == TokenType.KEYWORD
        and tokens[pos].value == "def"
    ):
        pos += 1
    name, pos = _parse_func_name(tokens, pos)
    params, const_params, defaults, pos = _parse_func_params(tokens, pos)
    rettype, pos = _parse_func_rettype(tokens, pos)
    body, pos = parse_suite(tokens, pos)
    return FuncDef(
        name,
        params,
        body,
        rettype,
        visibility,
        const_params=const_params,
        defaults=defaults,
        token=tok,
    ), pos


def _parse_func_name(tokens: list[Token], pos: int):
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected function name", tokens[pos] if pos < len(tokens) else None
        )
    name = tokens[pos].value
    assert name is not None
    return name, pos + 1


def _parse_func_params(tokens: list[Token], pos: int):
    """Parse a parameter list into (types, const-view names, defaults, pos).

    `defaults` maps a parameter name to the AST of its default expression, for
    parameters written as `name: T = expr`. A parameter with a default may be
    omitted (or passed by keyword) at the call site.
    """
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        raise ParseError('Expected "("', tokens[pos] if pos < len(tokens) else None)
    pos += 1
    params = {}
    const_params = []
    defaults = {}
    saw_default = False
    while pos < len(tokens) and tokens[pos].type != TokenType.RPAREN:
        tok = tokens[pos]
        is_const_view = tok.type == TokenType.LPAREN
        if is_const_view:
            # Constant-view parameter: `(name)` gives a read-only view of the
            # argument. It is only const internally — it never becomes a module
            # constant and never shadows a real one.
            pos += 1
        if pos >= len(tokens) or tokens[pos].type not in (
            TokenType.IDENTIFIER,
            TokenType.KEYWORD,
        ):
            pos += 1
            continue
        param_name = tokens[pos].value
        pos += 1
        if is_const_view:
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise ParseError(
                    'Expected ")" to close constant-view parameter name',
                    tokens[pos] if pos < len(tokens) else tok,
                )
            pos += 1
            const_params.append(param_name)
        if pos < len(tokens) and tokens[pos].type == TokenType.COLON:
            pos += 1
        if pos < len(tokens) and tokens[pos].type not in (
            TokenType.COMMA,
            TokenType.RPAREN,
            TokenType.EQUAL,
        ):
            param_type, pos = parse_type(tokens, pos)
            param_type_str = (
                _type_to_str(param_type)
                if isinstance(param_type, tuple)
                else param_type
            )
            params[param_name] = param_type_str
        else:
            params[param_name] = "int"
        # Optional default value: `name: T = expr`. Once one parameter has a
        # default every later parameter must have one too, so that omitting
        # trailing arguments can never leave a hole.
        has_default = pos < len(tokens) and tokens[pos].type == TokenType.EQUAL
        if has_default:
            saw_default = True
            pos += 1
            default_expr, pos = parse_expression(tokens, pos)
            defaults[param_name] = default_expr
        elif saw_default:
            raise ParseError(
                f"parameter `{param_name}` has no default value but follows "
                "a parameter that does",
                tok,
            )
        if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
            pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
        raise ParseError('Expected ")"', tokens[pos] if pos < len(tokens) else None)
    return params, const_params, defaults, pos + 1


def _parse_func_rettype(tokens: list[Token], pos: int):
    rettype = None
    if pos < len(tokens) and tokens[pos].type == TokenType.RETURNTYPE:
        pos += 1
        if pos < len(tokens):
            rettype_val, pos = parse_type(tokens, pos)
            rettype = (
                _type_to_str(rettype_val)
                if isinstance(rettype_val, tuple)
                else rettype_val
            )
    return rettype, pos


def parse_decorated_def(tokens: list[Token], pos: int):
    tok = tokens[pos]
    visibility = None
    while (
        pos < len(tokens)
        and tokens[pos].type == TokenType.KEYWORD
        and tokens[pos].value in ("public", "private", "static", "virtual", "override")
    ):
        visibility = tokens[pos].value
        pos += 1
    return _parse_func_with_visibility(tokens, pos, visibility, tok)


def parse_class(
    tokens: list[Token], pos: int, sealed: bool = False, dataclass: bool = False
):
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected class name", tokens[pos] if pos < len(tokens) else None
        )
    name = tokens[pos].value
    assert name is not None
    pos += 1
    generic_params, pos = parse_generic_params(tokens, pos)
    base = None
    if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
            raise ParseError(
                "Expected base class name", tokens[pos] if pos < len(tokens) else None
            )
        base = tokens[pos].value
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
            raise ParseError(
                'Expected ")" after base class name',
                tokens[pos] if pos < len(tokens) else None,
            )
        pos += 1
    body, pos = parse_class_suite(tokens, pos)
    fields = []
    methods = []
    properties = []
    for stmt in body:
        if isinstance(stmt, FuncDef):
            methods.append(stmt)
        elif isinstance(stmt, VarDecl):
            fields.append(Field(stmt.name, stmt.var_type, token=stmt._token))
        elif isinstance(stmt, PropertyDef):
            properties.append(stmt)
    return ClassDef(
        name,
        base=base,
        fields=fields,
        methods=methods,
        properties=properties,
        generic_params=generic_params,
        sealed=sealed,
        dataclass=dataclass,
        token=tok,
    ), pos


def parse_class_suite(tokens: list[Token], pos: int):
    """Parse a class body suite, intercepting `property name:` blocks."""
    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError('Expected ":"', tokens[pos] if pos < len(tokens) else None)
    pos += 1

    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected newline after ":"', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            "Expected indented block", tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    stmts = []
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        if tokens[pos].type == TokenType.IDENTIFIER and tokens[pos].value == "property":
            pnode, pos = parse_property(tokens, pos)
            stmts.append(pnode)
            while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
                pos += 1
            continue
        stmt, pos = parse_statement(tokens, pos)
        if stmt is not None:
            stmts.append(stmt)
        while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1
    return stmts, pos


def parse_sealed_class(tokens: list[Token], pos: int):
    """Parse `sealed class X:` (or `sealed dataclass class X:`) — a closed,
    monomorphic class (no vtable)."""
    pos += 1
    dataclass = False
    if (
        pos < len(tokens)
        and tokens[pos].type == TokenType.KEYWORD
        and tokens[pos].value == "dataclass"
    ):
        dataclass = True
        pos += 1
    if pos >= len(tokens) or (
        tokens[pos].type != TokenType.KEYWORD or tokens[pos].value != "class"
    ):
        raise ParseError(
            'Expected "class" after "sealed"',
            tokens[pos] if pos < len(tokens) else None,
        )
    return parse_class(tokens, pos, sealed=True, dataclass=dataclass)


def parse_dataclass_class(tokens: list[Token], pos: int):
    """Parse `dataclass class X:` (or `sealed dataclass class X:`) — a class
    that auto-synthesizes `__init__`/`__eq__`/`__str__` from its fields
    (Python-style dataclass)."""
    pos += 1
    sealed = False
    if (
        pos < len(tokens)
        and tokens[pos].type == TokenType.KEYWORD
        and tokens[pos].value == "sealed"
    ):
        sealed = True
        pos += 1
    if pos >= len(tokens) or (
        tokens[pos].type != TokenType.KEYWORD or tokens[pos].value != "class"
    ):
        raise ParseError(
            'Expected "class" after "dataclass"',
            tokens[pos] if pos < len(tokens) else None,
        )
    return parse_class(tokens, pos, sealed=sealed, dataclass=True)


def parse_protocol_class(tokens: list[Token], pos: int):
    """Parse `interface I:` or `protocol I:` as a protocol definition."""
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected interface/protocol name",
            tokens[pos] if pos < len(tokens) else None,
        )
    name = tokens[pos].value
    assert name is not None
    pos += 1
    generic_params, pos = parse_generic_params(tokens, pos)
    base = None
    if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
            raise ParseError(
                "Expected base protocol name",
                tokens[pos] if pos < len(tokens) else None,
            )
        base = tokens[pos].value
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
            raise ParseError(
                'Expected ")" after base protocol name',
                tokens[pos] if pos < len(tokens) else None,
            )
        pos += 1
    body, pos = parse_class_suite(tokens, pos)
    fields = []
    methods = []
    properties = []
    for stmt in body:
        if isinstance(stmt, FuncDef):
            methods.append(stmt)
        elif isinstance(stmt, VarDecl):
            fields.append(Field(stmt.name, stmt.var_type, token=stmt._token))
        elif isinstance(stmt, PropertyDef):
            properties.append(stmt)
    return ProtocolDef(
        name,
        base=base,
        fields=fields,
        methods=methods,
        properties=properties,
        generic_params=generic_params,
        token=tok,
    ), pos


def parse_property(tokens: list[Token], pos: int):
    """Parse a `property name:` block with `get`/`set` accessor bodies."""
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected property name after `property`",
            tokens[pos] if pos < len(tokens) else None,
        )
    name = tokens[pos].value
    assert name is not None
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError(
            'Expected ":" after property name',
            tokens[pos] if pos < len(tokens) else None,
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected newline after ":"', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            "Expected indented block", tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    get = None
    setm = None
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        if (
            tokens[pos].type == TokenType.IDENTIFIER
            and tokens[pos].value in ("get", "set")
            and pos + 1 < len(tokens)
            and tokens[pos + 1].type == TokenType.COLON
        ):
            atok = tokens[pos]
            aname = tokens[pos].value
            abody, pos = parse_suite(tokens, pos + 1)
            accessor = FuncDef(aname, {}, abody, "auto", token=atok)
            if aname == "get":
                get = accessor
            else:
                setm = accessor
        else:
            stmt, pos = parse_statement(tokens, pos)
            if isinstance(stmt, FuncDef):
                if stmt.name == "get":
                    get = stmt
                elif stmt.name == "set":
                    setm = stmt
        while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1
    if get is None:
        raise ParseError("Expected a `get` accessor in property block", tok)
    return PropertyDef(name, get, setm, token=tok), pos


def parse_try(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    body, pos = parse_suite(tokens, pos)
    handlers = []
    while pos < len(tokens):
        while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1
        if (
            pos < len(tokens)
            and tokens[pos].type == TokenType.KEYWORD
            and tokens[pos].value == "except"
        ):
            etok = tokens[pos]
            pos += 1
            type_name = None
            if pos < len(tokens) and tokens[pos].type == TokenType.IDENTIFIER:
                type_name = tokens[pos].value
                pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
                raise ParseError(
                    'Expected ":" after except',
                    tokens[pos] if pos < len(tokens) else None,
                )
            ebody, pos = parse_suite(tokens, pos)
            handlers.append(ExceptHandler(type_name, ebody, token=etok))
        else:
            break
    if not handlers:
        raise ParseError("Expected at least one except clause", tok)
    return Try(body, handlers, token=tok), pos


def parse_raise(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected exception class name after raise",
            tokens[pos] if pos < len(tokens) else None,
        )
    exc_type = tokens[pos].value
    assert exc_type is not None
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        raise ParseError(
            'Expected "(" after exception class name',
            tokens[pos] if pos < len(tokens) else None,
        )
    pos += 1
    message, pos = parse_expression(tokens, pos)
    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
        raise ParseError(
            'Expected ")" after message', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1
    _expect_newline(tokens, pos, tok)
    return Raise(exc_type, message, token=tok), pos


def parse_struct_def(tokens: list[Token], pos: int, is_union: bool = False):
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected struct name", tokens[pos] if pos < len(tokens) else None
        )
    name = tokens[pos].value
    assert name is not None
    pos += 1

    generic_params = []
    if pos < len(tokens) and tokens[pos].type == TokenType.LESS:
        pos += 1
        while pos < len(tokens) and tokens[pos].type != TokenType.GREATER:
            if tokens[pos].type == TokenType.IDENTIFIER:
                generic_params.append(tokens[pos].value)
                pos += 1
            if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.GREATER:
            raise ParseError('Expected ">"', tok)
        pos += 1

    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError('Expected ":"', tokens[pos] if pos < len(tokens) else None)
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected newline after ":"', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            "Expected indented block", tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    fields = []
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        if tokens[pos].type == TokenType.KEYWORD and tokens[pos].value == "functionptr":
            declaration, pos = parse_functionptr_decl(tokens, pos)
            fields.append(
                Field(
                    declaration.name,
                    declaration.var_type,
                    token=declaration._token,
                    param_names=declaration.param_names,
                )
            )
            if pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
                pos += 1
            continue
        field_type, pos = parse_type(tokens, pos)
        if pos >= len(tokens):
            raise ParseError("Expected field name", None)
        t = tokens[pos]
        # Field names may be keywords (`move` was already allowed; C-ABI
        # bindings need `type`, `interface`, `protocol`, etc. as field names).
        if t.type == TokenType.IDENTIFIER or t.type == TokenType.KEYWORD:
            field_name = t.value
            assert field_name is not None
            pos += 1
        else:
            raise ParseError(
                "Expected field name", tokens[pos] if pos < len(tokens) else None
            )
        # C-style fixed array field: `uint8 data[16]`. Only a single
        # dimension is supported; the field decays to `T*` on access.
        array_size = None
        if pos < len(tokens) and tokens[pos].type == TokenType.LBRACKET:
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.NUMBER:
                raise ParseError(
                    "Expected array size in field declaration",
                    tokens[pos] if pos < len(tokens) else None,
                )
            try:
                array_size = int(tokens[pos].value, 0)
            except (TypeError, ValueError):
                array_size = int(str(tokens[pos].value))
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.RBRACKET:
                raise ParseError(
                    'Expected "]" after array size',
                    tokens[pos] if pos < len(tokens) else None,
                )
            pos += 1
            if pos < len(tokens) and tokens[pos].type == TokenType.LBRACKET:
                raise ParseError(
                    "Multi-dimensional array fields are not supported",
                    tokens[pos],
                )
        # C-style bitfield: `uint32 opcode : 8`.
        bit_width = None
        if pos < len(tokens) and tokens[pos].type == TokenType.COLON:
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.NUMBER:
                raise ParseError(
                    "Expected bit width after ':'",
                    tokens[pos] if pos < len(tokens) else None,
                )
            try:
                bit_width = int(tokens[pos].value, 0)
            except (TypeError, ValueError):
                bit_width = int(str(tokens[pos].value))
            pos += 1
        field_type_str = (
            _type_to_str(field_type) if isinstance(field_type, tuple) else field_type
        )
        fields.append(
            Field(
                field_name,
                field_type_str,
                token=tok,
                array_size=array_size,
                bit_width=bit_width,
            )
        )
        if pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1

    return StructDef(name, fields, generic_params, token=tok, is_union=is_union), pos


def parse_while(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    cond, pos = parse_expression(tokens, pos)
    body, pos = parse_suite(tokens, pos)
    return While(cond, body, token=tok), pos


def parse_for(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected loop variable", tokens[pos] if pos < len(tokens) else None
        )
    var = tokens[pos].value
    pos += 1
    if (
        pos >= len(tokens)
        or tokens[pos].type != TokenType.KEYWORD
        or tokens[pos].value != "in"
    ):
        raise ParseError('Expected "in"', tokens[pos] if pos < len(tokens) else None)
    pos += 1
    iterable, pos = parse_expression(tokens, pos)
    body, pos = parse_suite(tokens, pos)
    return {
        "type": "for",
        "var": var,
        "iter": iterable,
        "body": body,
        "_token": tok,
    }, pos


def parse_import(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens):
        raise ParseError("Expected module name or quoted header path", tok)
    t = tokens[pos]
    if t.type == TokenType.STRING:
        assert t.value is not None
        module = t.value
        pos += 1
    elif t.type == TokenType.AT_SIGN:
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
            raise ParseError(
                "Expected package name after @",
                tokens[pos] if pos < len(tokens) else None,
            )
        first = tokens[pos].value
        assert first is not None
        parts = [first]
        pos += 1
        while pos < len(tokens) and tokens[pos].type in (
            TokenType.DOT,
            TokenType.SLASH,
        ):
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
                raise ParseError(
                    "Expected identifier after package separator in package name",
                    tokens[pos] if pos < len(tokens) else None,
                )
            part = tokens[pos].value
            assert part is not None
            parts.append(part)
            pos += 1
        module = "@" + "/".join(parts)
        node = Import(module, token=tok)
        return node, pos
    elif t.type == TokenType.IDENTIFIER:
        assert t.value is not None
        first = t.value
        pos += 1
        parts = [first]
        # Allow dotted form: group.pkg.sub or pkg.sub or std.collections.hash_map
        while pos < len(tokens) and tokens[pos].type == TokenType.DOT:
            # look ahead: dot followed by identifier
            if pos + 1 >= len(tokens) or tokens[pos + 1].type != TokenType.IDENTIFIER:
                break
            pos += 1  # consume dot
            part = tokens[pos].value
            assert part is not None
            parts.append(part)
            pos += 1
        # Also allow slash form in the same token stream? probably not common now
        module = ".".join(parts)
        node = Import(module, token=tok)
    else:
        raise ParseError("Expected module name or quoted header path", t)

    sdk_path = None
    if (
        pos < len(tokens)
        and tokens[pos].type == TokenType.IDENTIFIER
        and tokens[pos].value == "sdk"
    ):
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
            raise ParseError(
                'Expected "(" after sdk', tokens[pos] if pos < len(tokens) else None
            )
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.STRING:
            raise ParseError(
                "Expected SDK path string", tokens[pos] if pos < len(tokens) else None
            )
        sdk_path = tokens[pos].value
        assert sdk_path is not None
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
            raise ParseError('Expected ")"', tokens[pos] if pos < len(tokens) else None)
        pos += 1

    node = Import(module, token=tok)
    node.sdk_path = sdk_path
    return node, pos


# Bruh, dead code.


class Assign(Node):
    __slots__ = ("_token", "compound_op", "dynamic", "target", "value")

    def __init__(self, target, value, token=None, compound_op=None):
        self.target = target
        self.value = value
        self._token = token
        self.compound_op = compound_op

    def __repr__(self):
        return f"Assign({self.target}, {self.value})"


class Return(Node):
    __slots__ = ("_token", "value")

    def __init__(self, value, token=None):
        self.value = value
        self._token = token

    def __repr__(self):
        return f"Return({self.value})"


class If(Node):
    __slots__ = ("_token", "body", "cond", "orelse")

    def __init__(self, cond, body, orelse=None, token=None):
        self.cond = cond
        self.body = body
        self.orelse = orelse
        self._token = token

    def __repr__(self):
        return f"If({self.cond}, {self.body}, {self.orelse})"


class FuncDef(Node):
    __slots__ = (
        "_token",
        "body",
        "const_params",
        "decorators",
        "defaults",
        "generic_params",
        "meta",
        "module",
        "name",
        "params",
        "rettype",
        "visibility",
    )

    def __init__(
        self,
        name: str,
        params: dict,
        body,
        rettype: str | None = None,
        visibility: str | None = None,
        generic_params: list | None = None,
        const_params: list | None = None,
        decorators: list | None = None,
        defaults: dict | None = None,
        token=None,
    ):
        self.name = name
        self.params = params
        self.rettype = rettype
        self.body = body
        self.visibility = visibility
        self.generic_params = generic_params or []
        self.const_params = const_params or []
        self.decorators = decorators or []
        self.defaults = defaults or {}
        self.meta = None
        self.module = None
        self._token = token

    def __repr__(self):
        vis = f"{self.visibility} " if self.visibility else ""
        decs = f", decorators={self.decorators}" if self.decorators else ""
        return f"FuncDef({vis}{self.name}, {self.params}, ->{self.rettype}, {self.body}{decs})"


class Decorator(Node):
    inferred_type: str | None
    __slots__ = ("_token", "container", "inferred_type")

    def __init__(self, container: FuncDef, token=None):
        self._token = token
        self.container = container
        self.inferred_type = None


class Decorated(Node):
    inferred_type: str | None
    __slots__ = ("_token", "function", "inferred_type")

    def __init__(self, function: FuncDef, token=None):
        self._token = token
        self.function = function
        self.inferred_type = None


class Print(Node):
    __slots__ = ("_token", "value")

    def __init__(self, value, token=None):
        self.value = value
        self._token = token

    def __repr__(self):
        return f"Print({self.value})"


class Input(Node):
    __slots__ = ("_token",)

    def __init__(self, token=None):
        self._token = token

    def __repr__(self):
        return "Input()"


class InputStr(Node):
    __slots__ = ("_token",)

    def __init__(self, token=None):
        self._token = token

    def __repr__(self):
        return "InputStr()"


class InputBig(Node):
    __slots__ = ("_token",)

    def __init__(self, token=None):
        self._token = token

    def __repr__(self):
        return "InputBig()"


class Signed67(Node):
    __slots__ = ("_token",)

    def __init__(self, token=None):
        self._token = token

    def __repr__(self):
        return "Signed67()"


class While(Node):
    __slots__ = ("_token", "body", "cond")

    def __init__(self, cond, body, token=None):
        self.cond = cond
        self.body = body
        self._token = token

    def __repr__(self):
        return f"While({self.cond}, {self.body})"


class ExprStmt(Node):
    __slots__ = ("_token", "expr")

    def __init__(self, expr, token=None):
        self.expr = expr
        self._token = token

    def __repr__(self):
        return f"ExprStmt({self.expr})"


class VarDecl(Node):
    __slots__ = (
        "_token",
        "dynamic",
        "init",
        "is_const",
        "name",
        "name_token",
        "param_names",
        "var_type",
    )

    def __init__(
        self,
        name: str,
        var_type: str | None = None,
        init=None,
        is_const: bool = False,
        token=None,
        name_token=None,
        param_names=None,
    ):
        self.name = name
        self.var_type = var_type
        self.init = init
        self.is_const = is_const
        self._token = token
        self.name_token = name_token if name_token is not None else token
        self.param_names = param_names

    def __repr__(self):
        return f"VarDecl({self.name}: {self.var_type} = {self.init}, const={self.is_const})"


class Import(Node):
    src_file: str | None
    sub_ast: list | None
    sdk_path: str | None
    prebuilt_ll_files: list | None
    __slots__ = (
        "_token",
        "constants",
        "frameworks",
        "is_package",
        "module",
        "module_tag",
        "prebuilt_ll_files",
        "sdk_path",
        "src_file",
        "sub_ast",
        "symbols",
        "var_names",
    )

    def __init__(self, module: str, symbols=None, token=None):
        self.module = module
        self.module_tag = None
        self.symbols = symbols or []
        self.src_file = None
        self._token = token
        self.sub_ast = None
        self.frameworks = []
        self.constants = {}
        self.sdk_path = None
        self.var_names = set()
        self.is_package = False
        self.prebuilt_ll_files = None

    def __repr__(self):
        return f"Import({self.module})"


class ExceptHandler(Node):
    __slots__ = ("_token", "body", "type_name")

    def __init__(self, type_name: str | None, body: list, token=None):
        self.type_name = type_name
        self.body = body
        self._token = token

    def __repr__(self):
        return f"ExceptHandler({self.type_name})"


class Try(Node):
    __slots__ = ("_token", "body", "handlers")

    def __init__(self, body: list, handlers: list[ExceptHandler], token=None):
        self.body = body
        self.handlers = handlers
        self._token = token

    def __repr__(self):
        return f"Try({self.body}, handlers={self.handlers})"


class Raise(Node):
    __slots__ = ("_token", "exc_type", "message")

    def __init__(self, exc_type: str, message, token=None):
        self.exc_type = exc_type
        self.message = message
        self._token = token

    def __repr__(self):
        return f"Raise({self.exc_type}, {self.message})"


class NewExpr(Node):
    __slots__ = ("_token", "args", "inferred_type", "size", "type_expr")

    def __init__(self, type_expr, size=None, token=None, args=None):
        self.type_expr = type_expr
        self.size = size
        self.args = args
        self._token = token

    def __repr__(self):
        extra = ""
        if self.size is not None:
            extra += f"[{self.size}]"
        if self.args:
            extra += f"({', '.join(repr(a) for a in self.args)})"
        return f"NewExpr({self.type_expr}{extra})"


class Deref(Node):
    __slots__ = ("_token", "inferred_type", "operand")

    def __init__(self, operand, token=None):
        self.operand = operand
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"Deref({self.operand})"


class AddrOf(Node):
    __slots__ = ("_token", "inferred_type", "operand")

    def __init__(self, operand, token=None):
        self.operand = operand
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"AddrOf({self.operand})"


class SizeOf(Node):
    __slots__ = ("_token", "resolved_type", "type_expr")

    def __init__(self, type_expr, token=None):
        self.type_expr = type_expr
        # Semantic analysis fills this in: `sizeof(x)` where `x` names a
        # declared value resolves to the type OF that value (C semantics),
        # while `sizeof(T)` keeps the type name as written. Codegen sizes the
        # resolved type; the formatter prints `type_expr` unchanged.
        self.resolved_type = None
        self._token = token

    def __repr__(self):
        return f"SizeOf({self.type_expr})"


class CastExpr(Node):
    __slots__ = ("_token", "expr", "inferred_type", "type_expr")

    def __init__(self, type_expr: str, expr, token=None):
        self.type_expr = type_expr
        self.expr = expr
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"CastExpr({self.type_expr}, {self.expr})"


class AsExpr(Node):
    """`expr as T` — safe runtime downcast (C#/Kotlin style).

    `x as T` returns `x` re-typed as `T*` when the runtime class of `x` is a
    descendant-or-equal of `T` (checked through the class-id RTTI ancestor
    grid), and `null` otherwise. Unlike a parenthesized `(T)x` hard cast, an
    `as` that fails yields null rather than silently re-typing the pointer.
    """

    __slots__ = ("_token", "expr", "inferred_type", "meta", "type_expr")

    def __init__(self, type_expr: str, expr, token=None):
        self.type_expr = type_expr
        self.expr = expr
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"AsExpr({self.expr} as {self.type_expr})"


class FuncPtrRef(Node):
    """`(*a)(params) -> ret` — a function-pointer value with explicit signature.

    Used as the initializer of a pointer variable (e.g. `*void c = (*a)(int) -> int`),
    where the declared LLVM/storage type stays `void*` but semantic analysis and
    the LSP track the call signature `fn(int) -> int`.
    """

    __slots__ = (
        "_token",
        "func_name",
        "inferred_type",
        "meta",
        "param_names",
        "param_types",
        "ret_type",
    )

    def __init__(
        self,
        func_name: str,
        param_types: list[str],
        ret_type: str,
        token=None,
        param_names=None,
    ):
        self.func_name = func_name
        self.param_types = param_types
        self.ret_type = ret_type
        self._token = token
        self.param_names = param_names
        self.inferred_type = None
        self.meta = None

    def __repr__(self):
        return f"FuncPtrRef((*{self.func_name})({', '.join(self.param_types)}) -> {self.ret_type})"


class BorrowExpr(Node):
    """`borrow x` or `borrow mut x` — create a reference to x.

    `borrow x` is an immutable borrow (x must not be mutated while borrowed);
    `borrow mut x` is a mutable borrow. Both lower to taking x's address, but
    the semantic/ownership pass enforces borrow rules.
    """

    __slots__ = ("_token", "inferred_type", "mutable", "operand")

    def __init__(self, operand, mutable: bool = False, token=None):
        self.operand = operand
        self.mutable = mutable
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"BorrowExpr(mut={self.mutable}, {self.operand})"


class MoveExpr(Node):
    """`move x` — transfer ownership of x (heap/owned value) to the mover.

    After a move, x is no longer valid to use; the ownership pass errors if x is
    used afterward unless it is reassigned.
    """

    __slots__ = ("_token", "inferred_type", "operand")

    def __init__(self, operand, token=None):
        self.operand = operand
        self._token = token
        self.inferred_type = None

    def __repr__(self):
        return f"MoveExpr({self.operand})"


class DeferStmt(Node):
    """`defer <stmt>` — run <stmt> when the enclosing function returns (LIFO).

    Deferred statements are collected per function and emitted (in reverse
    order) just before every function exit point: return statements and the
    implicit end-of-function return.
    """

    __slots__ = ("_token", "body")

    def __init__(self, body, token=None):
        self.body = body
        self._token = token

    def __repr__(self):
        return f"DeferStmt({self.body!r})"


class DelStmt(Node):
    """`del <target>` — unbind a variable or clear a runtime slot.

    Static locals are removed from the compiler scope (later uses become
    compile errors); dynamic/arena variables are marked deleted at runtime
    (kind DYN_NONE); heap pointers from `new`/`malloc` are freed; and
    `del obj.field` / `del arr[i]` / `del *p` clear the addressed slot.
    """

    __slots__ = ("_token", "del_kind", "target")

    def __init__(self, target, token=None):
        self.target = target
        self._token = token
        self.del_kind = None  # "static" | "dynamic" | "heap" | "slot", set by semantic

    def __repr__(self):
        return f"DelStmt({self.target!r})"


class StructDef(Node):
    __slots__ = ("_token", "fields", "generic_params", "is_union", "module", "name")

    def __init__(
        self,
        name: str,
        fields: list,
        generic_params: list | None = None,
        token=None,
        is_union: bool = False,
    ):
        self.name = name
        self.fields = fields
        self.generic_params = generic_params or []
        self.is_union = is_union
        self.module = None
        self._token = token

    def __repr__(self):
        return f"StructDef({self.name}, {self.fields})"


class Field(Node):
    __slots__ = (
        "_token",
        "array_size",
        "bit_offset",
        "bit_width",
        "name",
        "param_names",
        "storage_index",
        "type_expr",
    )

    def __init__(
        self,
        name: str,
        type_expr,
        token=None,
        param_names=None,
        array_size=None,
        bit_width=None,
    ):
        self.name = name
        self.type_expr = type_expr
        self._token = token
        self.param_names = param_names
        self.array_size = array_size
        self.bit_width = bit_width
        self.bit_offset = None
        self.storage_index = None

    def __repr__(self):
        return f"Field({self.name}: {self.type_expr})"


class InlineAsm(Node):
    __slots__ = ("_token", "clobbers", "inputs", "outputs", "template", "volatile")

    def __init__(
        self,
        template: str,
        outputs=None,
        inputs=None,
        clobbers=None,
        volatile=False,
        token=None,
    ):
        self.template = template
        self.outputs = outputs or []
        self.inputs = inputs or []
        self.clobbers = clobbers or []
        self.volatile = volatile
        self._token = token

    def __repr__(self):
        return f"InlineAsm({self.template}, volatile={self.volatile})"


class ClassDef(Node):
    __slots__ = (
        "_token",
        "base",
        "dataclass",
        "fields",
        "generic_params",
        "is_protocol",
        "methods",
        "module",
        "name",
        "properties",
        "sealed",
    )

    def __init__(
        self,
        name: str,
        base: str | None = None,
        fields: list | None = None,
        methods: list | None = None,
        generic_params: list | None = None,
        sealed: bool = False,
        dataclass: bool = False,
        properties: list | None = None,
        is_protocol: bool = False,
        token=None,
    ):
        self.name = name
        self.base = base
        self.fields = fields or []
        self.methods = methods or []
        self.generic_params = generic_params or []
        self.sealed = sealed
        self.dataclass = dataclass
        self.properties = properties or []
        self.is_protocol = is_protocol
        self.module = None
        self._token = token

    def __repr__(self):
        seal = "sealed " if self.sealed else ""
        dc = "dataclass " if self.dataclass else ""
        return f"ClassDef({seal}{dc}{self.name}, base={self.base}, fields={self.fields}, properties={self.properties}, methods={self.methods})"


class ProtocolDef(Node):
    __slots__ = (
        "_token",
        "base",
        "fields",
        "generic_params",
        "is_protocol",
        "methods",
        "name",
        "properties",
        "sealed",
    )

    def __init__(
        self,
        name: str,
        base: str | None = None,
        methods: list | None = None,
        fields: list | None = None,
        properties: list | None = None,
        generic_params: list | None = None,
        token=None,
    ):
        self.name = name
        self.base = base
        self.methods = methods or []
        self.fields = fields or []
        self.properties = properties or []
        self.generic_params = generic_params or []
        self.sealed = False
        self.is_protocol = True
        self._token = token

    def __repr__(self):
        return f"ProtocolDef({self.name}, base={self.base}, methods={self.methods})"


# Alias
InterfaceDef = ProtocolDef


class PropertyDef(Node):
    """A `property name:` block holding paired `get`/`set` accessor bodies."""

    __slots__ = ("_ptype", "_token", "get", "name", "set")

    def __init__(self, name: str, get, set=None, token=None):
        self.name = name
        self.get = get
        self.set = set
        self._ptype = None
        self._token = token

    def __repr__(self):
        return f"PropertyDef({self.name}, get={self.get and self.get.name}, set={self.set and self.set.name})"


def parse_ccode(tokens: list[Token], pos: int):
    """Parse a `ccode:` block holding raw C source.

    The lexer captures the indented C text as a single STRING token, so the
    grammar here is simply: ccode COLON NEWLINE INDENT STRING NEWLINE DEDENT.
    """
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError(
            'Expected ":" after ccode', tokens[pos] if pos < len(tokens) else tok
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected a newline after "ccode:"',
            tokens[pos] if pos < len(tokens) else tok,
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            'Expected an indented C block after "ccode:"',
            tokens[pos] if pos < len(tokens) else tok,
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.STRING:
        raise ParseError(
            "Expected C source in ccode block",
            tokens[pos] if pos < len(tokens) else tok,
        )
    value = tokens[pos].value
    pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
        pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1
    return CCode(value or "", token=tok), pos


def parse_llvm(tokens: list[Token], pos: int, unsafe: bool = False):
    """Parse an `llvm:` or `unsafe llvm:` block holding raw LLVM IR.

    Grammar: [unsafe] llvm COLON NEWLINE INDENT STRING NEWLINE DEDENT.
    The block body is captured by the lexer as a single STRING token.
    """
    tok = tokens[pos]
    if unsafe:
        if tok.type != TokenType.KEYWORD or tok.value != "unsafe":
            raise ParseError(
                'Expected "unsafe"', tokens[pos] if pos < len(tokens) else tok
            )
        pos += 1
        if (
            pos >= len(tokens)
            or tokens[pos].type != TokenType.KEYWORD
            or tokens[pos].value != "llvm"
        ):
            raise ParseError(
                'Expected "llvm" after unsafe',
                tokens[pos] if pos < len(tokens) else tok,
            )
    else:
        if tok.type != TokenType.KEYWORD or tok.value != "llvm":
            raise ParseError(
                'Expected "llvm"', tokens[pos] if pos < len(tokens) else tok
            )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError(
            'Expected ":" after llvm', tokens[pos] if pos < len(tokens) else tok
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected a newline after "llvm:"',
            tokens[pos] if pos < len(tokens) else tok,
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            'Expected an indented LLVM IR block after "llvm:"',
            tokens[pos] if pos < len(tokens) else tok,
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.STRING:
        raise ParseError(
            "Expected LLVM IR in llvm block", tokens[pos] if pos < len(tokens) else tok
        )
    value = tokens[pos].value
    pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
        pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1
    return Llvm(value or "", unsafe=unsafe, token=tok), pos


def parse_inline_asm(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    volatile = False
    if (
        pos < len(tokens)
        and tokens[pos].type == TokenType.IDENTIFIER
        and tokens[pos].value == "volatile"
    ):
        volatile = True
        pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        raise ParseError(
            'Expected "(" after asm', tokens[pos] if pos < len(tokens) else tok
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.STRING:
        raise ParseError(
            "Expected asm template string", tokens[pos] if pos < len(tokens) else tok
        )
    template = tokens[pos].value
    assert template is not None
    pos += 1
    outputs = []
    inputs = []
    clobbers = []
    if pos < len(tokens) and tokens[pos].type == TokenType.COLON:
        pos += 1
        if pos < len(tokens) and tokens[pos].type not in (
            TokenType.COLON,
            TokenType.RPAREN,
        ):
            while True:
                if pos >= len(tokens) or tokens[pos].type != TokenType.STRING:
                    raise ParseError(
                        "Expected constraint string",
                        tokens[pos] if pos < len(tokens) else tok,
                    )
                constraint = tokens[pos].value
                pos += 1
                if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
                    raise ParseError(
                        'Expected "(" after constraint',
                        tokens[pos] if pos < len(tokens) else tok,
                    )
                pos += 1
                var_expr, pos = parse_expression(tokens, pos)
                if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                    raise ParseError(
                        'Expected ")"', tokens[pos] if pos < len(tokens) else tok
                    )
                pos += 1
                outputs.append((constraint, var_expr))
                if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                    pos += 1
                else:
                    break
        if pos < len(tokens) and tokens[pos].type == TokenType.COLON:
            pos += 1
            if pos < len(tokens) and tokens[pos].type not in (
                TokenType.COLON,
                TokenType.RPAREN,
            ):
                while True:
                    if pos >= len(tokens) or tokens[pos].type != TokenType.STRING:
                        raise ParseError(
                            "Expected constraint string",
                            tokens[pos] if pos < len(tokens) else tok,
                        )
                    constraint = tokens[pos].value
                    pos += 1
                    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
                        raise ParseError(
                            'Expected "(" after constraint',
                            tokens[pos] if pos < len(tokens) else tok,
                        )
                    pos += 1
                    arg_expr, pos = parse_expression(tokens, pos)
                    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                        raise ParseError(
                            'Expected ")"', tokens[pos] if pos < len(tokens) else tok
                        )
                    pos += 1
                    inputs.append((constraint, arg_expr))
                    if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                        pos += 1
                    else:
                        break
        if pos < len(tokens) and tokens[pos].type == TokenType.COLON:
            pos += 1
            while True:
                if pos >= len(tokens) or tokens[pos].type != TokenType.STRING:
                    raise ParseError(
                        "Expected clobber string",
                        tokens[pos] if pos < len(tokens) else tok,
                    )
                clobbers.append(tokens[pos].value)
                pos += 1
                if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                    pos += 1
                else:
                    break
    if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
        raise ParseError(
            'Expected ")" after asm', tokens[pos] if pos < len(tokens) else tok
        )
    pos += 1
    return InlineAsm(
        template, outputs, inputs, clobbers, volatile=volatile, token=tok
    ), pos


def parse_block(tokens: list[Token], pos: int = 0):
    stmts = []
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        stmt, pos = parse_statement(tokens, pos)
        if stmt is not None:
            stmts.append(stmt)
        while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1
    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1
    return stmts, pos


def parse_suite(tokens: list[Token], pos: int):
    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError('Expected ":"', tokens[pos] if pos < len(tokens) else None)
    pos += 1

    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected newline after ":"', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            "Expected indented block", tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    body, pos = parse_block(tokens, pos)
    return body, pos


_TYPE_NAMES = set(INT_TYPE_INFO) | {
    "float",
    "double",
    "bool",
    "str",
    "void",
    "auto",
    "string",
    "big",
    "ubig",
    "dynamic",
    "decorated",
}


def _looks_like_type(tokens, pos):
    # Prefix pointer sugar: `*void c = ...` is a declaration just like `void* c`.
    if pos < len(tokens) and tokens[pos].type == TokenType.STAR:
        return _looks_like_type(tokens, pos + 1) or (
            pos + 1 < len(tokens)
            and tokens[pos + 1].type == TokenType.IDENTIFIER
            and tokens[pos + 1].value in _TYPE_NAMES
        )
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        return False
    i = pos
    while i < len(tokens):
        t = tokens[i]
        if t.type == TokenType.IDENTIFIER:
            i += 1
            continue
        if t.type in (
            TokenType.STAR,
            TokenType.POW,
            TokenType.AMPERSAND,
            TokenType.LBRACKET,
        ):
            i += 1
            if t.type == TokenType.LBRACKET:
                if i < len(tokens) and tokens[i].type in (
                    TokenType.RBRACKET,
                    TokenType.NUMBER,
                ):
                    i += 1 if tokens[i].type == TokenType.RBRACKET else 2
                    continue
                return False
            continue
        if t.type == TokenType.LESS:
            depth = 1
            i += 1
            while i < len(tokens) and depth > 0:
                if tokens[i].type == TokenType.LESS:
                    depth += 1
                elif tokens[i].type == TokenType.GREATER:
                    depth -= 1
                elif tokens[i].type == TokenType.COMMA and depth == 1:
                    i += 1
                    continue
                i += 1
            continue
        break
    # Constant syntax: <type> (NAME) = <value>
    if i < len(tokens) and tokens[i].type == TokenType.LPAREN:
        if (
            (i + 2) < len(tokens)
            and tokens[i + 1].type == TokenType.IDENTIFIER
            and tokens[i + 2].type == TokenType.RPAREN
        ):
            if (i + 3) < len(tokens) and tokens[i + 3].type == TokenType.EQUAL:
                return True
    return i > pos + 1


def _type_to_str(t: str | tuple) -> str:
    if isinstance(t, tuple):
        name, params = t
        return f"{name}<{', '.join(_type_to_str(p) if isinstance(p, tuple) else p for p in params)}>"
    return t


def _parse_fn_params(tokens: list[Token], pos: int, names_out: list | None = None):
    """Parse `(p1, p2, ...)` as a function-pointer parameter list.

    Each entry may be a bare type (`int`, `void*`, ...) or the traditional
    named form `args1 : type`. Only the types are kept in the returned list
    (the canonical signature is `fn(<types>) -> <ret>`); when ``names_out`` is
    given, each entry's name (or ``None`` for a bare type) is appended there
    so the formatter can preserve the written parameter names.
    """
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        return None, pos
    i = pos + 1
    params: list[str] = []
    if i < len(tokens) and tokens[i].type == TokenType.RPAREN:
        return params, i + 1
    try:
        while True:
            if tokens[i].type == TokenType.ELLIPSIS:
                # C-style varargs marker; the signature keeps only the fixed
                # parameters (cpy has no variadic function type).
                i += 1
                break
            name = None
            if (
                i + 1 < len(tokens)
                and tokens[i].type
                in (TokenType.IDENTIFIER, TokenType.KEYWORD)
                and tokens[i + 1].type == TokenType.COLON
            ):
                name = tokens[i].value
                i += 2
            p, i = parse_type(tokens, i)
            params.append(_type_to_str(p) if isinstance(p, tuple) else p)
            if names_out is not None:
                names_out.append(name)
            if i < len(tokens) and tokens[i].type == TokenType.COMMA:
                i += 1
                continue
            break
    except ParseError:
        return None, pos
    if i >= len(tokens) or tokens[i].type != TokenType.RPAREN:
        return None, pos
    return params, i + 1


def parse_type(tokens: list[Token], pos: int):
    if pos >= len(tokens):
        raise ParseError("Expected type", None)

    tok = tokens[pos]
    if tok.type == TokenType.STAR:
        # `*void` is the declaration sugar for `void*`; with a
        # `(*f)(args) -> ret` initializer, semantic lowers the variable to a
        # real LLVM function pointer using that signature.
        base_val, pos = parse_type(tokens, pos + 1)
        base = _type_to_str(base_val) if isinstance(base_val, tuple) else base_val
        return base + "*", pos
    if tok.type == TokenType.POW:
        # `**T` prefix pointer-to-pointer sugar, mirroring the postfix `T**`.
        base_val, pos = parse_type(tokens, pos + 1)
        base = _type_to_str(base_val) if isinstance(base_val, tuple) else base_val
        return base + "**", pos
    if tok.type == TokenType.IDENTIFIER:
        assert tok.value is not None
        base = tok.value
        pos += 1
    else:
        raise ParseError(f"Expected type name, got {tok.value}", tok)

    while pos < len(tokens):
        t = tokens[pos]
        if t.type == TokenType.LBRACKET:
            if pos + 1 < len(tokens) and tokens[pos + 1].type == TokenType.RBRACKET:
                pos += 2
                base = (
                    _type_to_str(base) + "[]"
                    if not isinstance(base, str)
                    else base + "[]"
                )
                continue
            # Fixed-size array type `T[N]` (e.g. `int[5]`, `dynamic[1]`).
            # The size must be a numeric literal; any other expression is left
            # for the caller (e.g. `new T[N]` allocation) to parse.
            if (
                isinstance(base, str)
                and pos + 2 < len(tokens)
                and tokens[pos + 1].type == TokenType.NUMBER
                and tokens[pos + 2].type == TokenType.RBRACKET
            ):
                size = tokens[pos + 1].value
                pos += 3
                base = f"{base}[{size}]"
                continue
            break
        elif t.type == TokenType.STAR:
            base = _type_to_str(base) + "*"
            pos += 1
        elif t.type == TokenType.POW:
            base = _type_to_str(base) + "**"
            pos += 1
        elif t.type == TokenType.AMPERSAND:
            base = _type_to_str(base) + "&"
            pos += 1
        elif t.type == TokenType.LESS and isinstance(base, str):
            pos += 1
            params = []
            first_param, pos = parse_type(tokens, pos)
            params.append(first_param)
            while pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                pos += 1
                param_type, pos = parse_type(tokens, pos)
                params.append(param_type)
            if pos >= len(tokens) or tokens[pos].type != TokenType.GREATER:
                raise ParseError('Expected ">" to close generic type', t)
            pos += 1
            base = (base, tuple(params))
            continue
        else:
            break
    return base, pos


def parse_var_decl(tokens: list[Token], pos: int):
    tok = tokens[pos]
    var_type, pos = parse_type(tokens, pos)
    is_const = False
    if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
        # Constant syntax: <type> (<name>) = <value>
        is_const = True
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
            raise ParseError(
                'Expected constant name after "("',
                tokens[pos] if pos < len(tokens) else tok,
            )
        name_tok = tokens[pos]
        name = name_tok.value
        assert name is not None
        pos += 1
        if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
            raise ParseError(
                'Expected ")" to close constant name',
                tokens[pos] if pos < len(tokens) else tok,
            )
        pos += 1
    else:
        if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
            raise ParseError("Expected variable name after type", tok)
        name_tok = tokens[pos]
        name = name_tok.value
        assert name is not None
        pos += 1

    init = None
    if pos < len(tokens) and tokens[pos].type == TokenType.EQUAL:
        pos += 1
        init, pos = parse_expression(tokens, pos)

    _expect_newline(tokens, pos, tok)
    var_type_str = _type_to_str(var_type) if isinstance(var_type, tuple) else var_type
    return VarDecl(
        name,
        var_type_str,
        init,
        is_const=is_const,
        token=tok,
        name_token=name_tok,
    ), pos


def parse_functionptr_decl(tokens: list[Token], pos: int):
    """Parse `functionptr (*c)(args1: t1, args2: t2) -> ret [= target]` into a VarDecl.

    The variable `c` is declared directly as a function pointer with the
    signature `(t1, t2) -> ret` (named `args1: t1` entries and bare type
    entries are both accepted). Its canonical type is `fn(t1, t2) -> ret`,
    so both LLVM (a real `ret(*)(t1, t2)` alloca) and the LSP track it as a
    function pointer.  A bare declaration needs no initializer; an initializer
    names an existing function of the same signature (e.g. `= add`).
    """
    tok = tokens[pos]
    if tok.type != TokenType.KEYWORD or tok.value != "functionptr":
        raise ParseError('Expected "functionptr"', tok)
    i = pos + 1
    if (
        i + 3 >= len(tokens)
        or tokens[i].type != TokenType.LPAREN
        or tokens[i + 1].type != TokenType.STAR
        or tokens[i + 2].type
        not in (TokenType.IDENTIFIER, TokenType.KEYWORD)
        or tokens[i + 3].type != TokenType.RPAREN
    ):
        raise ParseError('Expected "(*name)" after "functionptr"', tok)
    name_tok = tokens[i + 2]
    name = name_tok.value
    assert name is not None
    i += 4
    names: list[str | None] = []
    try:
        params, i = _parse_fn_params(tokens, i, names)
        if params is None or i >= len(tokens) or tokens[i].type != TokenType.RETURNTYPE:
            raise ParseError(
                'Expected "(params) -> return_type" in functionptr declaration', tok
            )
        ret_val, i = parse_type(tokens, i + 1)
    except ParseError:
        raise ParseError(
            'Expected "(params) -> return_type" in functionptr declaration', tok
        )
    ret = _type_to_str(ret_val) if isinstance(ret_val, tuple) else ret_val
    init = None
    if i < len(tokens) and tokens[i].type == TokenType.EQUAL:
        init, i = parse_expression(tokens, i + 1)
    _expect_newline(tokens, i, tok)
    return VarDecl(
        name,
        fn_type_str(params, ret),
        init,
        is_const=False,
        token=tok,
        name_token=name_tok,
        param_names=names,
    ), i


def parse_defer(tokens: list[Token], pos: int):
    tok = tokens[pos]  # 'defer'
    pos += 1
    if pos >= len(tokens):
        raise ParseError("Expected a statement after `defer`", tok)
    stmt, pos = parse_statement(tokens, pos)
    if stmt is None:
        stmt = parse_expr_stmt(tokens, pos)
    return DeferStmt(stmt, token=tok), pos


def parse_del(tokens: list[Token], pos: int):
    tok = tokens[pos]  # 'del'
    pos += 1
    if pos >= len(tokens):
        raise ParseError("Expected an expression after `del`", tok)
    target, pos = parse_expression(tokens, pos)
    _expect_newline(tokens, pos, tok)
    return DelStmt(target, token=tok), pos


def parse_statement(tokens: list[Token], pos: int):
    if pos >= len(tokens):
        return None, pos

    tok = tokens[pos]

    if tok.type == TokenType.KEYWORD and tok.value == "del":
        return parse_del(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "return":
        return parse_return(tokens, pos)

    if tok.type == TokenType.AT_SIGN:
        return parse_at_def(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "if":
        return parse_if(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "def":
        return parse_def(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "print":
        return parse_print(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "break":
        return parse_break(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "continue":
        return parse_continue(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "assert":
        return parse_assert(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "switch":
        return parse_switch(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value in (
        "while",
        "for",
        "class",
        "struct",
        "union",
        "import",
        "enum",
        "type",
        "sealed",
        "dataclass",
    ):
        handler = {
            "while": parse_while,
            "for": parse_for,
            "class": parse_class,
            "struct": parse_struct_def,
            "union": lambda t, p: parse_struct_def(t, p, is_union=True),
            "import": parse_import,
            "enum": parse_enum,
            "type": parse_type_alias,
            "sealed": parse_sealed_class,
            "dataclass": parse_dataclass_class,
        }[tok.value]
        return handler(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "try":
        return parse_try(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "raise":
        return parse_raise(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "asm":
        return parse_inline_asm(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "ccode":
        return parse_ccode(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "llvm":
        return parse_llvm(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "unsafe":
        return parse_llvm(tokens, pos, unsafe=True)

    if tok.type == TokenType.KEYWORD and tok.value == "defer":
        return parse_defer(tokens, pos)

    if tok.type == TokenType.KEYWORD and tok.value == "functionptr":
        return parse_functionptr_decl(tokens, pos)

    if tok.type == TokenType.IDENTIFIER or tok.type == TokenType.STAR:
        if (
            tok.type == TokenType.STAR
            or tok.value in _TYPE_NAMES
            or _looks_like_type(tokens, pos)
        ):
            try:
                return parse_var_decl(tokens, pos)
            except TernaryParseError:
                raise
            except ParseError:
                pass

    return parse_expr_stmt(tokens, pos)


def _expect_newline(tokens: list[Token], pos: int, tok: Token):
    if pos < len(tokens) and tokens[pos].type not in (
        TokenType.NEWLINE,
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        raise ParseError("Expected newline after statement", tok)


def parse_return(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    if pos < len(tokens) and tokens[pos].type not in (
        TokenType.NEWLINE,
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        value, pos = parse_expression(tokens, pos)
    else:
        value = None
    _expect_newline(tokens, pos, tok)
    return Return(value, token=tok), pos


def parse_print(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    values = []
    if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
        pos += 1
        if pos < len(tokens) and tokens[pos].type != TokenType.RPAREN:
            while True:
                expr, pos = parse_expression(tokens, pos)
                values.append(expr)
                if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                    pos += 1
                    continue
                break
        if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
            raise ParseError(
                'Expected ")" after print arguments',
                tokens[pos] if pos < len(tokens) else None,
            )
        pos += 1
    else:
        expr, pos = parse_expression(tokens, pos)
        values.append(expr)
    _expect_newline(tokens, pos, tok)
    return Print(values, token=tok), pos


def parse_if(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    cond, pos = parse_expression(tokens, pos)
    body, pos = parse_suite(tokens, pos)

    orelse = None
    while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
        pos += 1

    if pos < len(tokens) and tokens[pos].type == TokenType.KEYWORD:
        if tokens[pos].value == "else":
            pos += 1
            if pos < len(tokens) and tokens[pos].type == TokenType.COLON:
                orelse_body, pos = parse_suite(tokens, pos)
                orelse = orelse_body
            else:
                body2, pos = parse_suite(tokens, pos)
                orelse = body2
        elif tokens[pos].value == "elif":
            elif_node, pos = parse_if(tokens, pos)
            orelse = [elif_node]

    return If(cond, body, orelse, token=tok), pos


class Break(Node):
    __slots__ = ("_token",)

    def __init__(self, token=None):
        self._token = token

    def __repr__(self):
        return "Break()"


class Continue(Node):
    __slots__ = ("_token",)

    def __init__(self, token=None):
        self._token = token

    def __repr__(self):
        return "Continue()"


class Assert(Node):
    __slots__ = ("_token", "cond", "message")

    def __init__(self, cond, message=None, token=None):
        self.cond = cond
        self.message = message
        self._token = token

    def __repr__(self):
        if self.message:
            return f"Assert({self.cond}, {self.message})"
        return f"Assert({self.cond})"


def parse_break(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    _expect_newline(tokens, pos, tok)
    return Break(token=tok), pos


def parse_continue(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    _expect_newline(tokens, pos, tok)
    return Continue(token=tok), pos


def parse_assert(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    cond, pos = parse_expression(tokens, pos)
    message = None
    if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
        pos += 1
        message, pos = parse_expression(tokens, pos)
    _expect_newline(tokens, pos, tok)
    return Assert(cond, message, token=tok), pos


class Switch(Node):
    def __init__(self, value, cases, token=None):
        self.value = value
        self.cases = cases
        self._token = token

    def __repr__(self):
        return f"Switch({self.value}, {self.cases})"


class EnumDef(Node):
    __slots__ = ("_token", "members", "name")

    def __init__(self, name: str, members: list, token=None):
        self.name = name
        self.members = members
        self._token = token

    def __repr__(self):
        return f"EnumDef({self.name}, {self.members})"


class TypeAlias(Node):
    __slots__ = ("_token", "name", "target_type")

    def __init__(self, name: str, target_type, token=None):
        self.name = name
        self.target_type = target_type
        self._token = token

    def __repr__(self):
        return f"TypeAlias({self.name}, {self.target_type})"


def parse_switch(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    value, pos = parse_expression(tokens, pos)

    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError(
            'Expected ":" after switch expression',
            tokens[pos] if pos < len(tokens) else None,
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected newline after ":"', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            "Expected indented block", tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    cases = []
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        if tokens[pos].type == TokenType.KEYWORD and tokens[pos].value == "case":
            pos += 1
            case_val, pos = parse_expression(tokens, pos)
            if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
                raise ParseError(
                    'Expected ":" after case value',
                    tokens[pos] if pos < len(tokens) else None,
                )
            pos += 1
            case_body = _parse_case_body(tokens, pos)
            pos = case_body[1]
            cases.append((case_val, case_body[0]))
        elif tokens[pos].type == TokenType.KEYWORD and tokens[pos].value == "default":
            pos += 1
            if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
                raise ParseError(
                    'Expected ":" after default',
                    tokens[pos] if pos < len(tokens) else None,
                )
            pos += 1
            case_body = _parse_case_body(tokens, pos)
            pos = case_body[1]
            cases.append((None, case_body[0]))
        else:
            raise ParseError("Expected case or default in switch block", tokens[pos])
        while pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1

    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1

    return Switch(value, cases, token=tok), pos


def _parse_case_body(tokens: list[Token], pos: int):
    stmts = []
    if pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
        pos += 1
        if pos < len(tokens) and tokens[pos].type == TokenType.INDENT:
            pos += 1
            stmts, pos = parse_block(tokens, pos)
            return stmts, pos
    stmt, pos = parse_statement(tokens, pos)
    if stmt is not None:
        stmts = [stmt]
    return stmts, pos


def parse_generic_params(tokens: list[Token], pos: int):
    if pos >= len(tokens) or tokens[pos].type != TokenType.LESS:
        return [], pos
    pos += 1
    params = []
    while pos < len(tokens) and tokens[pos].type != TokenType.GREATER:
        if tokens[pos].type == TokenType.IDENTIFIER:
            params.append(tokens[pos].value)
            pos += 1
        if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
            pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.GREATER:
        raise ParseError('Expected ">"', tokens[pos] if pos < len(tokens) else None)
    return params, pos + 1


def parse_enum(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected enum name", tokens[pos] if pos < len(tokens) else None
        )
    name = tokens[pos].value
    assert name is not None
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.COLON:
        raise ParseError(
            'Expected ":" after enum name', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.NEWLINE:
        raise ParseError(
            'Expected newline after ":"', tokens[pos] if pos < len(tokens) else None
        )
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.INDENT:
        raise ParseError(
            "Expected indented block", tokens[pos] if pos < len(tokens) else None
        )
    pos += 1

    members = []
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.DEDENT,
        TokenType.EOF,
    ):
        if tokens[pos].type != TokenType.IDENTIFIER:
            raise ParseError("Expected enum member name", tokens[pos])
        member_name = tokens[pos].value
        pos += 1
        member_value = None
        if pos < len(tokens) and tokens[pos].type == TokenType.EQUAL:
            pos += 1
            member_value, pos = parse_expression(tokens, pos)
        members.append(
            {"name": member_name, "value": member_value, "_token": tokens[pos - 1]}
        )
        if pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
            pos += 1

    if pos < len(tokens) and tokens[pos].type == TokenType.DEDENT:
        pos += 1

    return EnumDef(name, members, token=tok), pos


def parse_type_alias(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.IDENTIFIER:
        raise ParseError(
            "Expected type alias name", tokens[pos] if pos < len(tokens) else None
        )
    name = tokens[pos].value
    assert name is not None
    pos += 1
    if pos >= len(tokens) or tokens[pos].type != TokenType.EQUAL:
        raise ParseError('Expected "="', tokens[pos] if pos < len(tokens) else None)
    pos += 1
    target_type, pos = parse_type(tokens, pos)
    target_type_str = (
        _type_to_str(target_type) if isinstance(target_type, tuple) else target_type
    )
    _expect_newline(tokens, pos, tok)
    if pos < len(tokens) and tokens[pos].type == TokenType.NEWLINE:
        pos += 1
    return TypeAlias(name, target_type_str, token=tok), pos


def parse_at_def(tokens: list[Token], pos: int):
    tok = tokens[pos]
    decorators = []
    while pos < len(tokens) and tokens[pos].type == TokenType.AT_SIGN:
        pos += 1
        expr, pos = parse_expression(tokens, pos)
        decorators.append(expr)
    while pos < len(tokens) and tokens[pos].type in (
        TokenType.NEWLINE,
        TokenType.INDENT,
        TokenType.DEDENT,
    ):
        pos += 1
    if pos >= len(tokens) or not (
        tokens[pos].type == TokenType.KEYWORD and tokens[pos].value == "def"
    ):
        raise ParseError(
            'Expected "def" after decorator(s)',
            tokens[pos] if pos < len(tokens) else tok,
        )
    node, pos = parse_def(tokens, pos)
    node.decorators = decorators
    return node, pos


def parse_def(tokens: list[Token], pos: int):
    tok = tokens[pos]
    pos += 1
    name, pos = _parse_func_name(tokens, pos)
    generic_params, pos = parse_generic_params(tokens, pos)
    params, const_params, defaults, pos = _parse_func_params(tokens, pos)
    rettype, pos = _parse_func_rettype(tokens, pos)
    body, pos = parse_suite(tokens, pos)
    return FuncDef(
        name,
        params,
        body,
        rettype,
        generic_params=generic_params,
        defaults=defaults,
        const_params=const_params,
        token=tok,
    ), pos


def _is_assignable(expr):
    return isinstance(expr, (Variable, Attr, Index, Deref))


def parse_expr_stmt(tokens: list[Token], pos: int):
    tok = tokens[pos]
    if tok.type == TokenType.KEYWORD and tok.value == "let":
        pos += 1
        if pos >= len(tokens):
            raise ParseError("Expected variable name after let", tok)
        tok = tokens[pos]
    expr, pos = parse_expression(tokens, pos)

    if pos < len(tokens) and tokens[pos].type == TokenType.EQUAL:
        if not _is_assignable(expr):
            raise ParseError("Invalid assignment target", tokens[pos])
        target = expr
        pos += 1
        value, pos = parse_expression(tokens, pos)
        _expect_newline(tokens, pos, tok)
        return Assign(target, value, token=tok), pos

    compound_assign_ops = {
        TokenType.PLUS_EQ: "+=",
        TokenType.MINUS_EQ: "-=",
        TokenType.STAR_EQ: "*=",
        TokenType.SLASH_EQ: "/=",
        TokenType.SLASH_SLASH_EQ: "//=",
    }
    if pos < len(tokens) and tokens[pos].type in compound_assign_ops:
        if not _is_assignable(expr):
            raise ParseError("Invalid assignment target", tokens[pos])
        target = expr
        binop_type = tokens[pos].type
        pos += 1
        value, pos = parse_expression(tokens, pos)
        _expect_newline(tokens, pos, tok)
        binop_op = getattr(
            TokenType, binop_type.name.replace("_EQ", ""), TokenType.PLUS
        )
        return Assign(
            target,
            BinOp(
                Variable(target.name, token=expr._token)
                if isinstance(target, Variable)
                else target,
                binop_op,
                value,
                token=tok,
            ),
            token=tok,
            compound_op=(binop_op if not isinstance(target, Variable) else None),
        ), pos

    _expect_newline(tokens, pos, tok)
    return ExprStmt(expr, token=tok), pos
