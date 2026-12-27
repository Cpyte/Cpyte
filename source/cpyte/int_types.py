"""Integer type spellings, widths and signedness shared by parser/semantic/codegen.

Every integer spelling lowers to LLVM ``iN``; signedness controls extension,
comparisons, division, shifts and pointer arithmetic. Keeping one table here
means new ABI-friendly spellings (``bit``/``ubit``/``byte``/``ubyte``/
``short``/``ushort``/``uint``/...) work uniformly across all compiler stages.
"""

#Seriously man!? We really got independence from stdlib! I'm planning to make an OS, plan for soon!
# There's also an chess engine...

# name -> (bit width, signed)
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


def int_width(name: str | None) -> int | None:
    """Bit width of an integer spelling, or None for non-integer types."""
    if name is None:
        return None
    return INT_TYPE_INFO.get(name, (None, None))[0]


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
