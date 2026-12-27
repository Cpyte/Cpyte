"""Shared integer spellings for parsing, semantic analysis, and code generation.

Each spelling maps to a fixed LLVM integer width. The second tuple value is
``True`` for signed integers and ``False`` for unsigned integers.

Keep this table as the source of truth when adding an integer spelling.
"""

# Descriptive aliases and C-style spellings deliberately coexist here.
# (bit width, is_signed)
INT_TYPE_INFO: dict[str, tuple[int, bool]] = {
    "bit": (1, True),
    "ubit": (1, False),
    "byte": (8, True),
    "ubyte": (8, False),
    "int8": (8, True),
    "uint8": (8, False),
    "char": (8, True),
    "short": (16, True),
    "ushort": (16, False),
    "small": (16, True),
    "usmall": (16, False),
    "int16": (16, True),
    "uint16": (16, False),
    "int": (32, True),
    "uint": (32, False),
    "unsigned": (32, False),
    "signed": (32, True),
    "medium": (32, True),
    "umedium": (32, False),
    "int32": (32, True),
    "uint32": (32, False),
    "int64": (64, True),
    "uint64": (64, False),
    "long": (64, True),
    "ulong": (64, False),
    "large": (64, True),
    "ularge": (64, False),
    "size_t": (64, False),
    "ssize_t": (64, True),
    "ptrdiff_t": (64, True),
    "intptr_t": (64, True),
    "uintptr_t": (64, False),
}

INT_TYPES: tuple[str, ...] = tuple(INT_TYPE_INFO)
UNSIGNED_TYPES: tuple[str, ...] = tuple(
    name for name, (_, signed) in INT_TYPE_INFO.items() if not signed
)
SIGNED_TYPES: tuple[str, ...] = tuple(
    name for name, (_, signed) in INT_TYPE_INFO.items() if signed
)
WIDE_INT_TYPES: tuple[str, ...] = tuple(
    name for name, (width, _) in INT_TYPE_INFO.items() if width >= 64
)
PTR_WIDTH_TYPES: tuple[str, ...] = (
    "ssize_t",
    "ptrdiff_t",
    "intptr_t",
    "uintptr_t",
)

CANONICAL_INT_TYPE_NAMES: dict[tuple[int, bool], str] = {
    (1, True): "bit",
    (1, False): "ubit",
    (8, True): "int8",
    (8, False): "uint8",
    (16, True): "int16",
    (16, False): "uint16",
    (32, True): "int32",
    (32, False): "uint32",
    (64, True): "int64",
    (64, False): "uint64",
}


def int_width(name: str | None) -> int | None:
    """Bit width of an integer spelling, or None for non-integer types."""
    if name is None:
        return None
    return INT_TYPE_INFO.get(name, (None, None))[0]


def human_readable_int_type(name: str | None) -> str | None:
    """Return a concise description for editor hover text and diagnostics."""
    info = INT_TYPE_INFO.get(name or "")
    if info is None:
        return None
    width, signed = info
    signedness = "signed" if signed else "unsigned"
    canonical = CANONICAL_INT_TYPE_NAMES.get(info)
    if canonical == name:
        return f"{signedness.capitalize()} {width}-bit integer"
    return f"{signedness.capitalize()} {width}-bit integer alias for `{canonical}`"


def is_unsigned_int(name: str | None) -> bool:
    info = INT_TYPE_INFO.get(name or "")
    return info is not None and not info[1]


def is_int_type(name: str | None) -> bool:
    return name in INT_TYPE_INFO


def int_coercible(src_t: str | None, dst_t: str | None) -> bool:
    """C-like implicit integer conversion between any two integer spellings.

    Values zero-/sign-extend or wrap on truncation according to their source
    signedness and width (LLVM lowering handles the actual extension).
    """
    return src_t in INT_TYPE_INFO and dst_t in INT_TYPE_INFO
