"""UEFI x86_64 ABI, built into the language behind the `#uefi` directive.

A source file whose first non-blank line is `#uefi` gets the UEFI constants,
ABI structs and `uefi_*` service wrappers in scope.  The wrappers are resolved
by `runtime_uefi.c`, a compact freestanding C runtime compiled for
`x86_64-pc-windows-msvc` and linked into a PE32+ EFI application by `lld-link`.

This module is dependency-free so `mainpie`, `semantic_analasis`, `bytecoding`
and `lsp_server` can all import it (mirroring `scorpion_abi`).
"""

UEFI_DIRECTIVE = "#uefi"

# --- EFI_STATUS codes (UEFI spec Appendix D) --------------------------------
EFI_SUCCESS = 0
EFI_LOAD_ERROR = 1
EFI_INVALID_PARAMETER = 2
EFI_UNSUPPORTED = 3
EFI_BAD_BUFFER_SIZE = 4
EFI_BUFFER_TOO_SMALL = 5
EFI_NOT_READY = 6
EFI_DEVICE_ERROR = 7
EFI_WRITE_PROTECTED = 8
EFI_OUT_OF_RESOURCES = 9
EFI_NOT_FOUND = 14
EFI_ABORTED = 15
EFI_SECURITY_VIOLATION = 26
EFI_NOT_STARTED = 30
EFI_ALREADY_STARTED = 31
EFI_ABORTED = 15

# --- EFI_MEMORY_TYPE ---------------------------------------------------------
EfiReservedMemoryType = 0
EfiLoaderCode = 1
EfiLoaderData = 2
EfiBootServicesCode = 3
EfiBootServicesData = 4
EfiRuntimeServicesCode = 5
EfiRuntimeServicesData = 6
EfiConventionalMemory = 7
EfiUnusableMemory = 8
EfiACPIReclaimMemory = 9
EfiACPIMemoryNVS = 10
EfiMemoryMappedIO = 11
EfiMemoryMappedIOPortSpace = 12
EfiPalCode = 13
EfiPersistentMemory = 14
EfiMaxMemoryType = 15

# --- EFI_ALLOCATE_TYPE -------------------------------------------------------
AllocateAnyPages = 0
AllocateMaxAddress = 1
AllocateAddress = 2

# --- EFI_FILE_MODE / EFI_FILE_OPEN -------------------------------------------
EFI_FILE_MODE_READ = 0x0000000000000001
EFI_FILE_MODE_WRITE = 0x0000000000000002
EFI_FILE_MODE_CREATE = 0x8000000000000000
EFI_FILE_READ_ONLY = 0x0000000000000001
EFI_FILE_HIDDEN = 0x0000000000000002
EFI_FILE_SYSTEM = 0x0000000000000004
EFI_FILE_RESERVED = 0x0000000000000008
EFI_FILE_DIRECTORY = 0x0000000000000010
EFI_FILE_ARCHIVE = 0x0000000000000020

# --- Simple Text Output attributes ------------------------------------------
EFI_BLACK = 0x00
EFI_BLUE = 0x01
EFI_GREEN = 0x02
EFI_CYAN = 0x03
EFI_RED = 0x04
EFI_MAGENTA = 0x05
EFI_BROWN = 0x06
EFI_LIGHTGRAY = 0x07
EFI_DARKGRAY = 0x08
EFI_LIGHTBLUE = 0x09
EFI_LIGHTGREEN = 0x0A
EFI_LIGHTCYAN = 0x0B
EFI_LIGHTRED = 0x0C
EFI_LIGHTMAGENTA = 0x0D
EFI_YELLOW = 0x0E
EFI_WHITE = 0x0F
EFI_BACKGROUND_BLACK = 0x00
EFI_BACKGROUND_BLUE = 0x10
EFI_BACKGROUND_GREEN = 0x20
EFI_BACKGROUND_CYAN = 0x30
EFI_BACKGROUND_RED = 0x40
EFI_BACKGROUND_MAGENTA = 0x50
EFI_BACKGROUND_BROWN = 0x60
EFI_BACKGROUND_LIGHTGRAY = 0x70

# --- Reset types -------------------------------------------------------------
EfiResetCold = 0
EfiResetWarm = 1
EfiResetShutdown = 2
EfiResetPlatformSpecific = 3

#: Every integer constant the `#uefi` ABI publishes to cpyte source.
CONSTANTS: dict[str, int] = {
    "EFI_SUCCESS": EFI_SUCCESS,
    "EFI_LOAD_ERROR": EFI_LOAD_ERROR,
    "EFI_INVALID_PARAMETER": EFI_INVALID_PARAMETER,
    "EFI_UNSUPPORTED": EFI_UNSUPPORTED,
    "EFI_BAD_BUFFER_SIZE": EFI_BAD_BUFFER_SIZE,
    "EFI_BUFFER_TOO_SMALL": EFI_BUFFER_TOO_SMALL,
    "EFI_NOT_READY": EFI_NOT_READY,
    "EFI_DEVICE_ERROR": EFI_DEVICE_ERROR,
    "EFI_WRITE_PROTECTED": EFI_WRITE_PROTECTED,
    "EFI_OUT_OF_RESOURCES": EFI_OUT_OF_RESOURCES,
    "EFI_NOT_FOUND": EFI_NOT_FOUND,
    "EFI_ABORTED": EFI_ABORTED,
    "EFI_SECURITY_VIOLATION": EFI_SECURITY_VIOLATION,
    "EFI_NOT_STARTED": EFI_NOT_STARTED,
    "EFI_ALREADY_STARTED": EFI_ALREADY_STARTED,
    "EfiReservedMemoryType": EfiReservedMemoryType,
    "EfiLoaderCode": EfiLoaderCode,
    "EfiLoaderData": EfiLoaderData,
    "EfiBootServicesCode": EfiBootServicesCode,
    "EfiBootServicesData": EfiBootServicesData,
    "EfiRuntimeServicesCode": EfiRuntimeServicesCode,
    "EfiRuntimeServicesData": EfiRuntimeServicesData,
    "EfiConventionalMemory": EfiConventionalMemory,
    "EfiUnusableMemory": EfiUnusableMemory,
    "EfiACPIReclaimMemory": EfiACPIReclaimMemory,
    "EfiACPIMemoryNVS": EfiACPIMemoryNVS,
    "EfiMemoryMappedIO": EfiMemoryMappedIO,
    "EfiMemoryMappedIOPortSpace": EfiMemoryMappedIOPortSpace,
    "EfiPalCode": EfiPalCode,
    "EfiPersistentMemory": EfiPersistentMemory,
    "EfiMaxMemoryType": EfiMaxMemoryType,
    "AllocateAnyPages": AllocateAnyPages,
    "AllocateMaxAddress": AllocateMaxAddress,
    "AllocateAddress": AllocateAddress,
    "EFI_FILE_MODE_READ": EFI_FILE_MODE_READ,
    "EFI_FILE_MODE_WRITE": EFI_FILE_MODE_WRITE,
    "EFI_FILE_MODE_CREATE": EFI_FILE_MODE_CREATE,
    "EFI_FILE_READ_ONLY": EFI_FILE_READ_ONLY,
    "EFI_FILE_HIDDEN": EFI_FILE_HIDDEN,
    "EFI_FILE_SYSTEM": EFI_FILE_SYSTEM,
    "EFI_FILE_DIRECTORY": EFI_FILE_DIRECTORY,
    "EFI_FILE_ARCHIVE": EFI_FILE_ARCHIVE,
    "EFI_BLACK": EFI_BLACK,
    "EFI_BLUE": EFI_BLUE,
    "EFI_GREEN": EFI_GREEN,
    "EFI_CYAN": EFI_CYAN,
    "EFI_RED": EFI_RED,
    "EFI_MAGENTA": EFI_MAGENTA,
    "EFI_BROWN": EFI_BROWN,
    "EFI_LIGHTGRAY": EFI_LIGHTGRAY,
    "EFI_DARKGRAY": EFI_DARKGRAY,
    "EFI_LIGHTBLUE": EFI_LIGHTBLUE,
    "EFI_LIGHTGREEN": EFI_LIGHTGREEN,
    "EFI_LIGHTCYAN": EFI_LIGHTCYAN,
    "EFI_LIGHTRED": EFI_LIGHTRED,
    "EFI_LIGHTMAGENTA": EFI_LIGHTMAGENTA,
    "EFI_YELLOW": EFI_YELLOW,
    "EFI_WHITE": EFI_WHITE,
    "EFI_BACKGROUND_BLACK": EFI_BACKGROUND_BLACK,
    "EFI_BACKGROUND_BLUE": EFI_BACKGROUND_BLUE,
    "EFI_BACKGROUND_GREEN": EFI_BACKGROUND_GREEN,
    "EFI_BACKGROUND_CYAN": EFI_BACKGROUND_CYAN,
    "EFI_BACKGROUND_RED": EFI_BACKGROUND_RED,
    "EFI_BACKGROUND_MAGENTA": EFI_BACKGROUND_MAGENTA,
    "EFI_BACKGROUND_BROWN": EFI_BACKGROUND_BROWN,
    "EFI_BACKGROUND_LIGHTGRAY": EFI_BACKGROUND_LIGHTGRAY,
    "EfiResetCold": EfiResetCold,
    "EfiResetWarm": EfiResetWarm,
    "EfiResetShutdown": EfiResetShutdown,
    "EfiResetPlatformSpecific": EfiResetPlatformSpecific,
}

# --- ABI structs (exact UEFI 2.x x86_64 layouts) ----------------------------
STRUCTS: dict[str, list[tuple[str, str]]] = {
    "EFI_GUID": [
        ("Data1", "uint32"),
        ("Data2", "uint16"),
        ("Data3", "uint16"),
        ("Data4", "uint8[8]"),
    ],
    "EFI_TABLE_HEADER": [
        ("Signature", "uint64"),
        ("Revision", "uint32"),
        ("HeaderSize", "uint32"),
        ("CRC32", "uint32"),
        ("Reserved", "uint32"),
    ],
    "EFI_SYSTEM_TABLE": [
        ("Header", "EFI_TABLE_HEADER"),
        ("FirmwareVendor", "void*"),
        ("FirmwareRevision", "uint32"),
        ("ConsoleInHandle", "void*"),
        ("ConIn", "void*"),
        ("ConsoleOutHandle", "void*"),
        ("ConOut", "void*"),
        ("StandardErrorHandle", "void*"),
        ("StdErr", "void*"),
        ("RuntimeServices", "void*"),
        ("BootServices", "void*"),
        ("NumberOfTableEntries", "uint64"),
        ("ConfigurationTable", "void*"),
    ],
    "EFI_MEMORY_DESCRIPTOR": [
        ("Type", "uint32"),
        ("Padding", "uint32"),
        ("PhysicalStart", "uint64"),
        ("VirtualStart", "uint64"),
        ("NumberOfPages", "uint64"),
        ("Attribute", "uint64"),
    ],
    "EFI_INPUT_KEY": [
        ("ScanCode", "uint16"),
        ("UnicodeChar", "uint16"),
    ],
    "EFI_GRAPHICS_OUTPUT_MODE_INFORMATION": [
        ("Version", "uint32"),
        ("HorizontalResolution", "uint32"),
        ("VerticalResolution", "uint32"),
        ("PixelFormat", "uint32"),
        ("RedMask", "uint32"),
        ("GreenMask", "uint32"),
        ("BlueMask", "uint32"),
        ("ReservedMask", "uint32"),
        ("PixelsPerScanLine", "uint32"),
    ],
}

# --- Service wrappers implemented by runtime_uefi.c --------------------------
#: name -> (return type, [(param name, type)], vararg)
FUNCTIONS: dict[str, tuple[str, list[tuple[str, str]], bool]] = {
    # Table access
    "uefi_get_system_table": ("uint64", [], False),
    "uefi_get_image_handle": ("uint64", [], False),
    "uefi_get_boot_services": ("uint64", [], False),
    "uefi_get_runtime_services": ("uint64", [], False),
    "uefi_firmware_vendor": ("str", [], False),
    # Console / serial
    "uefi_print": ("void", [("s", "str")], False),
    "uefi_clear_screen": ("void", [], False),
    "uefi_set_attribute": ("void", [("attr", "uint64")], False),
    "uefi_set_cursor": ("void", [("col", "uint32"), ("row", "uint32")], False),
    "uefi_read_key": ("int", [("key", "void*")], False),
    "uefi_serial_write": ("void", [("s", "str")], False),
    "uefi_serial_byte": ("void", [("b", "int")], False),
    # Memory / boot services
    "uefi_allocate_pool": (
        "uint64",
        [("pool_type", "uint64"), ("size", "uint64")],
        False,
    ),
    "uefi_free_pool": ("int", [("ptr", "uint64")], False),
    "uefi_allocate_pages": (
        "int",
        [
            ("alloc_type", "uint64"),
            ("mem_type", "uint64"),
            ("pages", "uint64"),
            ("base", "void*"),
        ],
        False,
    ),
    "uefi_free_pages": ("int", [("base", "uint64"), ("pages", "uint64")], False),
    "uefi_get_memory_map": (
        "int",
        [
            ("map_size", "void*"),
            ("map_key", "void*"),
            ("desc_size", "void*"),
            ("desc_version", "void*"),
        ],
        False,
    ),
    "uefi_exit_boot_services": ("int", [("image", "uint64"), ("map_key", "uint64")], False),
    "uefi_stall": ("void", [("microseconds", "uint64")], False),
    # Protocol / image / file / graphics
    "uefi_locate_protocol": (
        "int",
        [("guid", "void*"), ("interface", "void*")],
        False,
    ),
    "uefi_guid": ("int", [("name", "str"), ("out", "void*")], False),
    "uefi_handle_protocol": (
        "int",
        [("handle", "uint64"), ("guid", "void*"), ("interface", "void*")],
        False,
    ),
    "uefi_load_image": (
        "int",
        [("parent", "uint64"), ("path", "str"), ("out_handle", "void*")],
        False,
    ),
    "uefi_start_image": (
        "int",
        [("handle", "uint64"), ("exit_size", "void*"), ("exit_data", "void*")],
        False,
    ),
    "uefi_exit": ("int", [("handle", "uint64"), ("status", "uint64"), ("msg", "str")], False),
    "uefi_reset": ("void", [("reset_type", "uint64")], False),
    "uefi_halt": ("void", [], False),
    "uefi_open_volume": ("int", [], False),
    "uefi_file_open": ("uint64", [("path", "str"), ("mode", "uint64")], False),
    "uefi_file_read": (
        "int",
        [("handle", "uint64"), ("size", "uint64"), ("buf", "void*")],
        False,
    ),
    "uefi_file_write": (
        "int",
        [("handle", "uint64"), ("size", "uint64"), ("buf", "void*")],
        False,
    ),
    "uefi_file_size": ("uint64", [("handle", "uint64")], False),
    "uefi_file_close": ("int", [("handle", "uint64")], False),
    "uefi_gop_set_mode": ("int", [("mode", "uint32")], False),
    "uefi_gop_mode": ("int", [], False),
    "uefi_framebuffer": ("uint64", [], False),
    "uefi_fb_width": ("uint32", [], False),
    "uefi_fb_height": ("uint32", [], False),
    "uefi_fb_ppsl": ("uint32", [], False),
    "uefi_fb_pixel": ("void", [("x", "uint32"), ("y", "uint32"), ("color", "uint32")], False),
    # Freestanding arena libc (implemented in runtime_uefi.c, no hosted CRT).
    "malloc": ("void*", [("size", "uint64")], False),
    "free": ("void", [("ptr", "void*")], False),
    "calloc": ("void*", [("n", "uint64"), ("size", "uint64")], False),
    "realloc": ("void*", [("ptr", "void*"), ("size", "uint64")], False),
    "memcpy": ("void*", [("dst", "void*"), ("src", "void*"), ("n", "uint64")], False),
    "memset": ("void*", [("dst", "void*"), ("c", "int"), ("n", "uint64")], False),
    "strlen": ("uint64", [("s", "str")], False),
    "strcmp": ("int", [("a", "str"), ("b", "str")], False),
}

#: All symbols published into the global scope by `#uefi`.
SYMBOLS: dict[str, tuple[str, list[tuple[str, str]], bool]] = FUNCTIONS


def struct_nodes(token=None):
    """Synthetic `StructDef` nodes for the `#uefi` ABI structs."""
    from .astparse import Field, StructDef

    return [
        StructDef(name, [Field(fn, ft) for fn, ft in fields], token=token)
        for name, fields in STRUCTS.items()
    ]


def detect(source: str) -> tuple[str, bool]:
    """Strip a leading `#uefi` directive and report whether it was present."""
    lines = source.split("\n")
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx < len(lines) and lines[idx].strip() == UEFI_DIRECTIVE:
        lines[idx] = ""
        return "\n".join(lines), True
    return source, False
