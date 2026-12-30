"""Minimal pure-Python FAT12 boot-media builder for UEFI x86_64 images.

Produces a standard 1.44 MiB floppy image (2880 x 512 bytes) containing
``EFI/BOOT/BOOTX64.EFI``.  OVMF and real UEFI firmware both boot this layout
without any external ``mtools``/``mkfs.vfat`` dependency.

Layout (1.44 MiB FAT12):
  sector 0          boot sector (BPB)
  sectors 1..9      FAT 1  (9 sectors, 12-bit entries)
  sectors 10..18    FAT 2
  sectors 19..32    root directory (224 entries x 32 bytes)
  sectors 33..2879  data area (cluster 2 = sector 33)
"""

SECTOR_SIZE = 512
TOTAL_SECTORS = 2880
RESERVED_SECTORS = 1
NUM_FATS = 2
ROOT_ENTRIES = 224
SECTORS_PER_CLUSTER = 1
FAT_SECTORS = 9
DATA_START = RESERVED_SECTORS + NUM_FATS * FAT_SECTORS + (
    ROOT_ENTRIES * 32 // SECTOR_SIZE
)
CLUSTER_COUNT = (TOTAL_SECTORS - DATA_START) // SECTORS_PER_CLUSTER
FAT_END = 0xFFF


def _fat12_set(fat: bytearray, cluster: int, value: int):
    off = cluster + (cluster // 2)
    if cluster & 1:
        fat[off] = (fat[off] & 0x0F) | ((value & 0x0F) << 4)
        fat[off + 1] = (value >> 4) & 0xFF
    else:
        fat[off] = value & 0xFF
        fat[off + 1] = (fat[off + 1] & 0xF0) | ((value >> 8) & 0x0F)


def _dir_entry(name: str, attr: int, cluster: int, size: int) -> bytes:
    """Encode an 8.3 FAT directory entry (short name, ASCII uppercase)."""
    stem, _, ext = name.partition(".")
    stem = stem.upper().ljust(8)[:8]
    ext = ext.upper().ljust(3)[:3]
    raw = (
        stem.encode("ascii")
        + ext.encode("ascii")
        + bytes([attr])
        + bytes(8)           # NTRes, CrtTimeTenth, CrtTime, CrtDate, LstAccDate
        + (0).to_bytes(2, "little")  # FstClusHI (FAT32 only)
        + (0).to_bytes(2, "little")  # WrtTime
        + (0).to_bytes(2, "little")  # WrtDate
        + cluster.to_bytes(2, "little")
        + size.to_bytes(4, "little")
    )
    assert len(raw) == 32
    return raw


def build_fat12_image(efi_bytes: bytes, label: str = "CPYTE   ") -> bytes:
    """Return a 1.44 MiB FAT12 image whose BOOTX64.EFI is ``efi_bytes``."""
    if len(efi_bytes) > (CLUSTER_COUNT - 3) * SECTOR_SIZE:
        raise ValueError("EFI image is too large for a 1.44 MiB FAT12 floppy")
    oem = label.upper().ljust(8)[:8]
    vol = label.upper().ljust(11)[:11]

    img = bytearray(TOTAL_SECTORS * SECTOR_SIZE)
    # Boot sector / BPB
    bs = img[:SECTOR_SIZE]
    bs[0:3] = b"\xeb\x3c\x90"
    bs[3:11] = oem.encode("ascii")
    bs[11:13] = SECTOR_SIZE.to_bytes(2, "little")
    bs[13] = SECTORS_PER_CLUSTER
    bs[14:16] = RESERVED_SECTORS.to_bytes(2, "little")
    bs[16] = NUM_FATS
    bs[17:19] = ROOT_ENTRIES.to_bytes(2, "little")
    bs[19:21] = TOTAL_SECTORS.to_bytes(2, "little")
    bs[21] = 0xF0
    bs[22:24] = FAT_SECTORS.to_bytes(2, "little")
    bs[24:26] = (18).to_bytes(2, "little")  # sectors per track
    bs[26:28] = (2).to_bytes(2, "little")   # number of heads
    bs[28:32] = (0).to_bytes(4, "little") # hidden sectors
    bs[32:36] = (0).to_bytes(4, "little") # total sectors32 = 0 (FAT12)
    bs[36] = 0x00                         # physical drive
    bs[38] = 0x29                         # extended boot signature
    bs[39:43] = (0x12345678).to_bytes(4, "little")  # volume serial
    bs[43:54] = vol.encode("ascii")
    bs[54:62] = b"FAT12   "
    bs[510:512] = b"\x55\xaa"
    img[:SECTOR_SIZE] = bs

    fat_start = RESERVED_SECTORS * SECTOR_SIZE
    root_start = (RESERVED_SECTORS + NUM_FATS * FAT_SECTORS) * SECTOR_SIZE
    data_start = DATA_START * SECTOR_SIZE

    fat = bytearray(FAT_SECTORS * SECTOR_SIZE)
    _fat12_set(fat, 0, 0xFF0)
    _fat12_set(fat, 1, 0xFFF)

    # EFI (cluster 2) and EFI/BOOT (cluster 3) each occupy one cluster.
    _fat12_set(fat, 2, FAT_END)
    _fat12_set(fat, 3, FAT_END)

    # Cluster chain for BOOTX64.EFI starting at cluster 4.
    clusters = max(1, (len(efi_bytes) + SECTOR_SIZE - 1) // SECTOR_SIZE)
    for i in range(clusters):
        c = 4 + i
        _fat12_set(fat, c, FAT_END if i == clusters - 1 else c + 1)
    for f in range(NUM_FATS):
        off = fat_start + f * len(fat)
        img[off:off + len(fat)] = fat

    # Write file data
    for i in range(clusters):
        chunk = efi_bytes[i * SECTOR_SIZE:(i + 1) * SECTOR_SIZE]
        chunk = chunk.ljust(SECTOR_SIZE, b"\0")
        off = data_start + (4 + i - 2) * SECTOR_SIZE
        img[off:off + SECTOR_SIZE] = chunk

    # Directory clusters: EFI = 2, EFI/BOOT = 3
    def dir_sector(cluster: int) -> int:
        return data_start + (cluster - 2) * SECTOR_SIZE

    def dot_entry(name: str, cluster: int) -> bytes:
        return (
            name.encode("ascii").ljust(11, b" ")
            + bytes([0x10])
            + bytes(8)
            + bytes(6)          # FstClusHI, WrtTime, WrtDate
            + cluster.to_bytes(2, "little")
            + (0).to_bytes(4, "little")
        )

    efi_dir = bytearray(SECTOR_SIZE)
    efi_dir[0:32] = dot_entry(".", 2)
    efi_dir[32:64] = dot_entry("..", 0)
    efi_dir[64:96] = _dir_entry("BOOT", 0x10, 3, 0)
    img[dir_sector(2):dir_sector(2) + SECTOR_SIZE] = efi_dir

    boot_dir = bytearray(SECTOR_SIZE)
    boot_dir[0:32] = dot_entry(".", 3)
    boot_dir[32:64] = dot_entry("..", 2)
    boot_dir[64:96] = _dir_entry("BOOTX64.EFI", 0x20, 4, len(efi_bytes))
    img[dir_sector(3):dir_sector(3) + SECTOR_SIZE] = boot_dir

    root = bytearray(ROOT_ENTRIES * 32)
    root[0:32] = _dir_entry(vol.rstrip(), 0x08, 0, 0)  # volume label
    root[32:64] = _dir_entry("EFI", 0x10, 2, 0)
    img[root_start:root_start + len(root)] = root

    return bytes(img)


def write_fat12_image(path: str, efi_bytes: bytes, label: str = "CPYTE   ") -> str:
    img = build_fat12_image(efi_bytes, label=label)
    with open(path, "wb") as f:
        f.write(img)
    return path
