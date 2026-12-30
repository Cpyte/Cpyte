/*
 * runtime_uefi.c — freestanding C runtime for cpyte UEFI x86_64 targets.
 *
 * Compiled with:
 *   clang -masm=att -target x86_64-pc-windows-msvc -ffreestanding \
 *         -fno-stack-protector -fno-builtin -O2 -c runtime_uefi.c
 * and linked into a PE32+ EFI application with lld-link /subsystem:efi_application.
 *
 * There is no hosted libc and no GC: `malloc` uses a static .bss arena, so it
 * keeps working even after ExitBootServices().  Console output goes through
 * EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL and is mirrored to COM1 (0x3F8) for serial
 * capture under OVMF/QEMU.
 */

#include <stdint.h>
#include <stddef.h>

typedef uint8_t  UINT8;
typedef uint16_t UINT16;
typedef uint32_t UINT32;
typedef uint64_t UINT64;
typedef uint64_t EFI_STATUS;
typedef uintptr_t EFI_HANDLE;

/* MSVC-target clang emits a reference to _fltused for floating-point code. */
const int _fltused = 0;

/* Forward declarations (no hosted headers). */
void *malloc(size_t size);
void free(void *p);
void *calloc(size_t n, size_t sz);
void *realloc(void *p, size_t new_size);
size_t strlen(const char *s);
int strcmp(const char *a, const char *b);
void *memcpy(void *dst, const void *src, size_t n);
void *memset(void *dst, int c, size_t n);
void uefi_halt(void);
void uefi_print(const char *s);
unsigned long long uefi_file_open(const char *path, unsigned long long mode);
int uefi_file_read(unsigned long long handle, unsigned long long size, void *buf);
int uefi_file_close(unsigned long long handle);
unsigned long long uefi_file_size(unsigned long long handle);

typedef struct {
    UINT64 Signature;
    UINT32 Revision;
    UINT32 HeaderSize;
    UINT32 CRC32;
    UINT32 Reserved;
} EFI_TABLE_HEADER;

typedef struct {
    EFI_TABLE_HEADER Hdr;
    UINT16 *FirmwareVendor;
    UINT32 FirmwareRevision;
    EFI_HANDLE ConsoleInHandle;
    void *ConIn;
    EFI_HANDLE ConsoleOutHandle;
    void *ConOut;
    EFI_HANDLE StandardErrorHandle;
    void *StdErr;
    void *RuntimeServices;
    void *BootServices;
    UINT64 NumberOfTableEntries;
    void *ConfigurationTable;
} EFI_SYSTEM_TABLE;

typedef struct { UINT32 d1; UINT16 d2; UINT16 d3; UINT8 d4[8]; } GUID;

/* Offsets into EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL (UEFI 2.x, x86_64). */
#define CONOUT_RESET          0
#define CONOUT_OUTPUT_STRING  8
#define CONOUT_QUERY_MODE    16
#define CONOUT_SET_MODE      24
#define CONOUT_SET_ATTRIBUTE 32
#define CONOUT_CLEAR_SCREEN  40
#define CONOUT_SET_CURSOR    48
#define CONOUT_ENABLE_CURSOR 56
#define CONOUT_MODE          64

/* Offsets into EFI_SIMPLE_TEXT_INPUT_PROTOCOL. */
#define CONIN_RESET          0
#define CONIN_READ_KEYSTROKE 8

/* Offsets into EFI_BOOT_SERVICES (from the start of the table). */
#define BS_ALLOCATE_PAGES             40
#define BS_FREE_PAGES                 48
#define BS_GET_MEMORY_MAP             56
#define BS_ALLOCATE_POOL              64
#define BS_FREE_POOL                  72
#define BS_HANDLE_PROTOCOL           152
#define BS_LOAD_IMAGE                200
#define BS_START_IMAGE               208
#define BS_EXIT                      216
#define BS_EXIT_BOOT_SERVICES        232
#define BS_STALL                     248
#define BS_LOCATE_PROTOCOL           320

/* Offsets into EFI_RUNTIME_SERVICES (after the 24-byte header). */
#define RS_RESET_SYSTEM     56

/* Offsets into EFI_SIMPLE_FILE_SYSTEM_PROTOCOL (Revision at 0). */
#define SFS_OPEN_VOLUME      8

/* Offsets into EFI_FILE_PROTOCOL (Revision at 0). */
#define FILE_OPEN           8
#define FILE_CLOSE         16
#define FILE_DELETE        24
#define FILE_READ          32
#define FILE_WRITE         40
#define FILE_GET_POSITION  48
#define FILE_SET_POSITION  56
#define FILE_GET_INFO      64
#define FILE_SET_INFO      72
#define FILE_FLUSH         80

/* Offsets into EFI_GRAPHICS_OUTPUT_PROTOCOL. */
#define GOP_SET_MODE        8
#define GOP_MODE           24

/* Set by the LLVM-emitted `efi_main` entry trampoline. */
void *__cpyte_uefi_image = 0;
void *__cpyte_uefi_system_table = 0;

static EFI_SYSTEM_TABLE *sys(void) {
    return (EFI_SYSTEM_TABLE *)__cpyte_uefi_system_table;
}

static void *svc(void *table, unsigned long off) {
    if (!table) return (void *)0;
    void **p = (void **)((char *)table + off);
    return *p;
}

static void *boot_svc(unsigned long off) {
    return svc(sys() ? sys()->BootServices : (void *)0, off);
}

/* ── Serial port (COM1) ────────────────────────────────────────────── */

static int serial_ready(void) {
    unsigned char status;
    __asm__ volatile("inb %1, %0" : "=a"(status) : "d"((unsigned short)0x3fd));
    return (status & 0x20) != 0;
}

static void serial_byte(unsigned char c) {
    int i;
    for (i = 0; i < 1000 && !serial_ready(); i++) { }
    __asm__ volatile("outb %0, %1" : : "a"(c), "d"((unsigned short)0x3f8));
}

void uefi_serial_byte(int b) {
    serial_byte((unsigned char)b);
}

void uefi_serial_write(const char *s) {
    if (!s) return;
    while (*s) serial_byte((unsigned char)*s++);
}

/* ── UTF-8 <-> UCS-2/UTF-16 ────────────────────────────────────────── */

static size_t cstr_len(const char *s) {
    size_t n = 0;
    if (!s) return 0;
    while (s[n]) n++;
    return n;
}

static unsigned long utf8_decode(const char **sp) {
    const unsigned char *p = (const unsigned char *)*sp;
    unsigned long cp;
    int extra;
    if (*p < 0x80) { *sp += 1; return *p; }
    if ((*p & 0xe0) == 0xc0) { cp = *p & 0x1f; extra = 1; }
    else if ((*p & 0xf0) == 0xe0) { cp = *p & 0x0f; extra = 2; }
    else if ((*p & 0xf8) == 0xf0) { cp = *p & 0x07; extra = 3; }
    else { *sp += 1; return 0xfffd; }
    p++;
    while (extra-- > 0) {
        if ((*p & 0xc0) != 0x80) break;
        cp = (cp << 6) | (*p & 0x3f);
        p++;
    }
    *sp = (const char *)p;
    if (cp > 0x10ffff) return 0xfffd;
    return cp;
}

static size_t utf16_len(const UINT16 *s) {
    size_t n = 0;
    if (!s) return 0;
    while (s[n]) n++;
    return n;
}

static UINT16 *to_utf16(const char *s, size_t *out_len) {
    size_t len = cstr_len(s);
    UINT16 *buf = (UINT16 *)malloc((len + 1) * sizeof(UINT16));
    size_t j = 0;
    if (!buf) { if (out_len) *out_len = 0; return (UINT16 *)0; }
    while (*s) {
        unsigned long cp = utf8_decode(&s);
        if (cp < 0x10000) {
            buf[j++] = (UINT16)cp;
        } else {
            cp -= 0x10000;
            buf[j++] = (UINT16)(0xd800 + (cp >> 10));
            buf[j++] = (UINT16)(0xdc00 + (cp & 0x3ff));
        }
    }
    buf[j] = 0;
    if (out_len) *out_len = j;
    return buf;
}

static char *from_utf16(const UINT16 *s) {
    size_t n = utf16_len(s);
    char *buf = (char *)malloc(n * 3 + 1);
    size_t i, j = 0;
    if (!buf) return (char *)0;
    for (i = 0; i < n; i++) {
        unsigned long cp = s[i];
        if (cp >= 0xd800 && cp <= 0xdbff && i + 1 < n &&
            s[i + 1] >= 0xdc00 && s[i + 1] <= 0xdfff) {
            cp = 0x10000 + ((cp - 0xd800) << 10) + (s[i + 1] - 0xdc00);
            i++;
        }
        if (cp < 0x80) {
            buf[j++] = (char)cp;
        } else if (cp < 0x800) {
            buf[j++] = (char)(0xc0 | (cp >> 6));
            buf[j++] = (char)(0x80 | (cp & 0x3f));
        } else if (cp < 0x10000) {
            buf[j++] = (char)(0xe0 | (cp >> 12));
            buf[j++] = (char)(0x80 | ((cp >> 6) & 0x3f));
            buf[j++] = (char)(0x80 | (cp & 0x3f));
        } else {
            buf[j++] = (char)(0xf0 | (cp >> 18));
            buf[j++] = (char)(0x80 | ((cp >> 12) & 0x3f));
            buf[j++] = (char)(0x80 | ((cp >> 6) & 0x3f));
            buf[j++] = (char)(0x80 | (cp & 0x3f));
        }
    }
    buf[j] = 0;
    return buf;
}

/* ── Static heap (works before and after ExitBootServices) ─────────── */

#define ARENA_SIZE (256 * 1024)
typedef struct Block {
    size_t size;       /* payload size */
    int used;
    struct Block *next;
} Block;

static unsigned char arena[ARENA_SIZE] __attribute__((aligned(16)));
static Block *heap_head = (Block *)0;

void *malloc(size_t size) {
    Block *b, *best = (Block *)0;
    size_t need;
    void *ptr;

    if (size == 0) size = 1;
    need = (size + 15) & ~(size_t)15;

    if (!heap_head) {
        heap_head = (Block *)arena;
        heap_head->size = ARENA_SIZE - sizeof(Block);
        heap_head->used = 0;
        heap_head->next = (Block *)0;
    }

    for (b = heap_head; b; b = b->next) {
        if (!b->used && b->size >= need) { best = b; break; }
    }
    if (!best) {
        Block *last = heap_head;
        while (last && last->next) last = last->next;
        if (last) {
            size_t used_end = (size_t)((unsigned char *)last + sizeof(Block) +
                                       ((last->size + 15) & ~(size_t)15));
            size_t arena_end = (size_t)(arena + ARENA_SIZE);
            if (used_end + sizeof(Block) + need <= arena_end) {
                best = (Block *)used_end;
                best->size = arena_end - used_end - sizeof(Block);
                best->used = 0;
                best->next = (Block *)0;
                last->next = best;
            }
        }
    }
    if (!best) return (void *)0;
    if (best->size >= need + sizeof(Block) + 16) {
        Block *rem = (Block *)((unsigned char *)best + sizeof(Block) + need);
        rem->size = best->size - need - sizeof(Block);
        rem->used = 0;
        rem->next = best->next;
        best->size = need;
        best->next = rem;
    }
    best->used = 1;
    ptr = (unsigned char *)best + sizeof(Block);
    return ptr;
}

void free(void *p) {
    if (!p) return;
    ((Block *)((unsigned char *)p - sizeof(Block)))->used = 0;
}

void *calloc(size_t n, size_t sz) {
    size_t total = n * sz;
    unsigned char *p = (unsigned char *)malloc(total);
    size_t i;
    if (!p) return (void *)0;
    for (i = 0; i < total; i++) p[i] = 0;
    return p;
}

void *realloc(void *p, size_t new_size) {
    unsigned char *np;
    size_t old_size, i;
    if (!p) return malloc(new_size);
    if (!new_size) { free(p); return (void *)0; }
    old_size = ((Block *)((unsigned char *)p - sizeof(Block)))->size;
    if (new_size <= old_size) return p;
    np = (unsigned char *)malloc(new_size);
    if (!np) return (void *)0;
    for (i = 0; i < old_size; i++) np[i] = ((unsigned char *)p)[i];
    free(p);
    return np;
}

size_t strlen(const char *s) { return cstr_len(s); }

int strcmp(const char *a, const char *b) {
    if (!a || !b) return a == b ? 0 : (a ? 1 : -1);
    while (*a && *a == *b) { a++; b++; }
    return (int)(unsigned char)*a - (int)(unsigned char)*b;
}

void *memcpy(void *dst, const void *src, size_t n) {
    unsigned char *d = (unsigned char *)dst;
    const unsigned char *s = (const unsigned char *)src;
    while (n--) *d++ = *s++;
    return dst;
}

void *memset(void *dst, int c, size_t n) {
    unsigned char *d = (unsigned char *)dst;
    while (n--) *d++ = (unsigned char)c;
    return dst;
}

/* ── Number formatting ─────────────────────────────────────────────── */

static char *fmt_i64(long long n, char *buf, size_t cap) {
    unsigned long long u;
    char tmp[24];
    size_t len = 0, i = 0;
    if (cap < 24) return buf;
    if (n < 0) {
        buf[len++] = '-';
        u = (unsigned long long)(-(n + 1)) + 1ULL;
    } else {
        u = (unsigned long long)n;
    }
    if (u == 0) tmp[i++] = '0';
    while (u > 0) {
        tmp[i++] = (char)('0' + (u % 10ULL));
        u /= 10ULL;
    }
    while (i > 0) buf[len++] = tmp[--i];
    buf[len] = 0;
    return buf;
}

static char *fmt_u64(unsigned long long u, char *buf, size_t cap) {
    char tmp[24];
    size_t len = 0, i = 0;
    if (cap < 24) return buf;
    if (u == 0) tmp[i++] = '0';
    while (u > 0) {
        tmp[i++] = (char)('0' + (u % 10ULL));
        u /= 10ULL;
    }
    while (i > 0) buf[len++] = tmp[--i];
    buf[len] = 0;
    return buf;
}

static char *fmt_hex(unsigned long long u, char *buf, size_t cap) {
    static const char digits[] = "0123456789abcdef";
    char tmp[20];
    size_t len = 0, i = 0;
    if (cap < 20) return buf;
    buf[len++] = '0'; buf[len++] = 'x';
    if (u == 0) tmp[i++] = '0';
    while (u > 0) {
        tmp[i++] = digits[u & 15];
        u >>= 4;
    }
    while (i > 0) buf[len++] = tmp[--i];
    buf[len] = 0;
    return buf;
}

static char *fmt_double(double d, char *buf, size_t cap) {
    long long whole;
    unsigned long frac;
    int neg = 0;
    size_t len = 0;
    if (cap < 64) return buf;
    if (d != d) { buf[0] = 'n'; buf[1] = 'a'; buf[2] = 'n'; buf[3] = 0; return buf; }
    if (d > 1e300) { buf[0] = 'i'; buf[1] = 'n'; buf[2] = 'f'; buf[3] = 0; return buf; }
    if (d < -1e300) { buf[0] = '-'; buf[1] = 'i'; buf[2] = 'n'; buf[3] = 'f'; buf[4] = 0; return buf; }
    if (d < 0) { neg = 1; d = -d; }
    whole = (long long)d;
    frac = (unsigned long)((d - (double)whole) * 1000000.0 + 0.5);
    if (frac >= 1000000UL) { whole++; frac = 0; }
    if (neg) buf[len++] = '-';
    fmt_i64(whole, buf + len, cap - len);
    len = cstr_len(buf);
    buf[len++] = '.';
    {
        char f[8];
        size_t fl, k;
        int pad;
        fmt_u64(frac, f, sizeof(f));
        fl = cstr_len(f);
        pad = 6 - (int)fl;
        while (pad-- > 0) buf[len++] = '0';
        for (k = 0; k < fl; k++) buf[len++] = f[k];
    }
    buf[len] = 0;
    return buf;
}

/* ── Print / stringify API used by generated IR ────────────────────── */

void uefi_print(const char *s);

void print_str(const char *s) { uefi_print(s); }
void print_int(int n) {
    char buf[32];
    print_str(fmt_i64(n, buf, sizeof(buf)));
}
void print_int64(long long n) {
    char buf[32];
    print_str(fmt_i64(n, buf, sizeof(buf)));
}
void print_uint64(unsigned long long n) {
    char buf[32];
    print_str(fmt_u64(n, buf, sizeof(buf)));
}
void print_hex(unsigned long long n) {
    char buf[32];
    print_str(fmt_hex(n, buf, sizeof(buf)));
}
void print_double(double d) {
    char buf[64];
    print_str(fmt_double(d, buf, sizeof(buf)));
}

char *str_of_int64(long long n) {
    char buf[32];
    char *r = (char *)malloc(32);
    if (!r) return (char *)0;
    fmt_i64(n, buf, sizeof(buf));
    memcpy(r, buf, cstr_len(buf) + 1);
    return r;
}
char *str_of_uint64(unsigned long long n) {
    char buf[32];
    char *r = (char *)malloc(32);
    if (!r) return (char *)0;
    fmt_u64(n, buf, sizeof(buf));
    memcpy(r, buf, cstr_len(buf) + 1);
    return r;
}
char *str_of_ptr(unsigned long long n) {
    char buf[32];
    char *r = (char *)malloc(32);
    if (!r) return (char *)0;
    fmt_hex(n, buf, sizeof(buf));
    memcpy(r, buf, cstr_len(buf) + 1);
    return r;
}
char *str_of_double(double d) {
    char buf[64];
    char *r = (char *)malloc(64);
    if (!r) return (char *)0;
    fmt_double(d, buf, sizeof(buf));
    memcpy(r, buf, cstr_len(buf) + 1);
    return r;
}

/* ── UEFI table access ─────────────────────────────────────────────── */

unsigned long long uefi_get_system_table(void) {
    return (unsigned long long)(uintptr_t)__cpyte_uefi_system_table;
}
unsigned long long uefi_get_image_handle(void) {
    return (unsigned long long)(uintptr_t)__cpyte_uefi_image;
}
unsigned long long uefi_get_boot_services(void) {
    return (unsigned long long)(uintptr_t)(sys() ? sys()->BootServices : (void *)0);
}
unsigned long long uefi_get_runtime_services(void) {
    return (unsigned long long)(uintptr_t)(sys() ? sys()->RuntimeServices : (void *)0);
}
const char *uefi_firmware_vendor(void) {
    if (!sys() || !sys()->FirmwareVendor) return "UEFI";
    return from_utf16(sys()->FirmwareVendor);
}

static EFI_STATUS conout_call(unsigned long off, void *arg) {
    void *fn = svc(sys() ? sys()->ConOut : (void *)0, off);
    if (!fn) return 3; /* EFI_UNSUPPORTED */
    EFI_STATUS (*f)(void *, void *) = (EFI_STATUS (*)(void *, void *))fn;
    return f(sys()->ConOut, arg);
}

void uefi_print(const char *s) {
    size_t n = 0;
    UINT16 *wide;
    if (!s) return;
    uefi_serial_write(s);
    wide = to_utf16(s, &n);
    if (wide) {
        conout_call(CONOUT_OUTPUT_STRING, wide);
        free(wide);
    }
}

void uefi_clear_screen(void) { conout_call(CONOUT_CLEAR_SCREEN, (void *)0); }
void uefi_set_attribute(unsigned long long attr) {
    conout_call(CONOUT_SET_ATTRIBUTE, (void *)(uintptr_t)(UINT64)attr);
}
void uefi_set_cursor(unsigned int col, unsigned int row) {
    struct { unsigned int x, y; } pos;
    pos.x = col; pos.y = row;
    conout_call(CONOUT_SET_CURSOR, &pos);
}

int uefi_read_key(void *key) {
    void *fn = svc(sys() ? sys()->ConIn : (void *)0, CONIN_READ_KEYSTROKE);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(void *, void *))fn)(sys()->ConIn, key);
}

/* ── Boot / runtime services ───────────────────────────────────────── */

unsigned long long uefi_allocate_pool(unsigned long long type, unsigned long long size) {
    void *fn = boot_svc(BS_ALLOCATE_POOL);
    void *out = (void *)0;
    EFI_STATUS st;
    if (!fn) return 0;
    st = ((EFI_STATUS (*)(unsigned int, unsigned long, void **))fn)(
        (unsigned int)type, (unsigned long)size, &out);
    return st == 0 ? (unsigned long long)(uintptr_t)out : 0;
}

int uefi_free_pool(unsigned long long ptr) {
    void *fn = boot_svc(BS_FREE_POOL);
    if (!fn || !ptr) return 3;
    return (int)((EFI_STATUS (*)(void *))fn)((void *)(uintptr_t)ptr);
}

int uefi_allocate_pages(unsigned long long alloc_type, unsigned long long mem_type,
                        unsigned long long pages, void *base) {
    void *fn = boot_svc(BS_ALLOCATE_PAGES);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(unsigned int, unsigned int, unsigned long, void **))fn)(
        (unsigned int)alloc_type, (unsigned int)mem_type, (unsigned long)pages,
        (void **)base);
}

int uefi_free_pages(unsigned long long base, unsigned long long pages) {
    void *fn = boot_svc(BS_FREE_PAGES);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(void *, unsigned long))fn)(
        (void *)(uintptr_t)base, (unsigned long)pages);
}

/* Static map buffer: GetMemoryMap needs a caller-owned buffer, and this
   remains valid across ExitBootServices() (no firmware pool dependency). */
static unsigned char memory_map_buf[64 * 1024] __attribute__((aligned(16)));

int uefi_get_memory_map(void *map_size, void *map_key, void *desc_size, void *desc_version) {
    void *fn = boot_svc(BS_GET_MEMORY_MAP);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(unsigned long *, void *, void *,
                                 unsigned long *, unsigned int *))fn)(
        (unsigned long *)map_size, (void *)memory_map_buf, map_key,
        (unsigned long *)desc_size, (unsigned int *)desc_version);
}

int uefi_exit_boot_services(unsigned long long image, unsigned long long map_key) {
    void *fn = boot_svc(BS_EXIT_BOOT_SERVICES);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(void *, unsigned long))fn)(
        (void *)(uintptr_t)image, (unsigned long)map_key);
}

void uefi_stall(unsigned long long microseconds) {
    void *fn = boot_svc(BS_STALL);
    if (fn) ((EFI_STATUS (*)(unsigned long))fn)((unsigned long)microseconds);
}

int uefi_locate_protocol(void *guid, void *interface) {
    void *fn = boot_svc(BS_LOCATE_PROTOCOL);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(void *, void *, void **))fn)(guid, (void *)0, (void **)interface);
}

int uefi_handle_protocol(unsigned long long handle, void *guid, void *interface) {
    void *fn = boot_svc(BS_HANDLE_PROTOCOL);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(void *, void *, void **))fn)(
        (void *)(uintptr_t)handle, guid, (void **)interface);
}

int uefi_load_image(unsigned long long parent, const char *path, void *out_handle) {
    void *fn = boot_svc(BS_LOAD_IMAGE);
    unsigned long long size;
    unsigned char *buf;
    int r;
    EFI_STATUS st;
    if (!fn) return 3;
    {
        unsigned long long h = uefi_file_open(path, 1);
        if (!h) return 14; /* EFI_NOT_FOUND */
        size = uefi_file_size(h);
        if (size == 0) { uefi_file_close(h); return 14; }
        buf = (unsigned char *)malloc((size_t)size);
        if (!buf) { uefi_file_close(h); return 9; }
        r = uefi_file_read(h, size, buf);
        uefi_file_close(h);
        if (r < 0) { free(buf); return r; }
    }
    st = ((EFI_STATUS (*)(unsigned int, void *, void *, void *, unsigned long, void **))fn)(
        0, (void *)(uintptr_t)(parent ? parent : (uintptr_t)__cpyte_uefi_image),
        (void *)0, buf, (unsigned long)size, (void **)out_handle);
    free(buf);
    return (int)st;
}

int uefi_start_image(unsigned long long handle, void *exit_size, void *exit_data) {
    void *fn = boot_svc(BS_START_IMAGE);
    if (!fn) return 3;
    return (int)((EFI_STATUS (*)(void *, unsigned long *, void **))fn)(
        (void *)(uintptr_t)handle, (unsigned long *)exit_size, (void **)exit_data);
}

int uefi_exit(unsigned long long handle, unsigned long long status, const char *msg) {
    void *fn = boot_svc(BS_EXIT);
    if (!fn) return 3;
    if (msg && status != 0) uefi_print(msg);
    return (int)((EFI_STATUS (*)(void *, unsigned long, unsigned long, UINT16 *))fn)(
        (void *)(uintptr_t)handle, (unsigned long)status, 0, (UINT16 *)0);
}

void uefi_reset(unsigned long long reset_type) {
    void *fn = svc(sys() ? sys()->RuntimeServices : (void *)0, RS_RESET_SYSTEM);
    if (fn) ((void (*)(unsigned int, unsigned long, unsigned long, UINT16 *))fn)(
        (unsigned int)reset_type, 0, 0, (UINT16 *)0);
    uefi_halt();
}

void uefi_halt(void) {
    for (;;) {
        __asm__ volatile("cli");
        __asm__ volatile("hlt");
    }
}

/* ── Known GUIDs ───────────────────────────────────────────────────── */

static const GUID g_simple_file_system = {
    0x964e5b22, 0x6459, 0x11d2, {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};
static const GUID g_graphics_output = {
    0x9042a9de, 0x23dc, 0x4a38, {0x96, 0xfb, 0x7a, 0xde, 0xd0, 0x80, 0x51, 0x6a}
};
static const GUID g_file_info = {
    0x09576e92, 0x6d3f, 0x11d2, {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};
static const GUID g_loaded_image = {
    0x5b1b31a1, 0x9562, 0x11d2, {0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};

static int hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

int uefi_guid(const char *name, void *out) {
    GUID g;
    if (!name || !out) return 2;
    if (strcmp(name, "SIMPLE_FILE_SYSTEM") == 0 || strcmp(name, "SIMPLE_FILE_SYSTEM_PROTOCOL") == 0) g = g_simple_file_system;
    else if (strcmp(name, "GRAPHICS_OUTPUT") == 0 || strcmp(name, "GRAPHICS_OUTPUT_PROTOCOL") == 0) g = g_graphics_output;
    else if (strcmp(name, "FILE_INFO") == 0 || strcmp(name, "EFI_FILE_INFO") == 0) g = g_file_info;
    else if (strcmp(name, "LOADED_IMAGE") == 0 || strcmp(name, "EFI_LOADED_IMAGE_PROTOCOL") == 0) g = g_loaded_image;
    else if (cstr_len(name) == 36 && name[8] == '-' && name[13] == '-' &&
             name[18] == '-' && name[23] == '-') {
        /* XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX */
        unsigned int d1 = 0, d2 = 0, d3 = 0, d4a = 0, d4b = 0;
        int i;
        const char *p = name;
        for (i = 0; i < 8; i++) { int h = hex_nibble(*p++); if (h < 0) return 2; d1 = (d1 << 4) | (unsigned)h; }
        if (*p++ != '-') return 2;
        for (i = 0; i < 4; i++) { int h = hex_nibble(*p++); if (h < 0) return 2; d2 = (d2 << 4) | (unsigned)h; }
        if (*p++ != '-') return 2;
        for (i = 0; i < 4; i++) { int h = hex_nibble(*p++); if (h < 0) return 2; d3 = (d3 << 4) | (unsigned)h; }
        if (*p++ != '-') return 2;
        for (i = 0; i < 4; i++) { int h = hex_nibble(*p++); if (h < 0) return 2; d4a = (d4a << 4) | (unsigned)h; }
        if (*p++ != '-') return 2;
        for (i = 0; i < 12; i++) { int h = hex_nibble(*p++); if (h < 0) return 2; d4b = (d4b << 4) | (unsigned)h; }
        g.d1 = d1; g.d2 = (UINT16)d2; g.d3 = (UINT16)d3;
        g.d4[0] = (UINT8)(d4a >> 8); g.d4[1] = (UINT8)(d4a & 0xff);
        for (i = 0; i < 6; i++) g.d4[2 + i] = (UINT8)((d4b >> (8 * (5 - i))) & 0xff);
    } else {
        return 2; /* EFI_INVALID_PARAMETER */
    }
    memcpy(out, &g, 16);
    return 0;
}

/* ── Simple File System / file I/O ─────────────────────────────────── */

static unsigned long long root_volume = 0;

int uefi_open_volume(void) {
    void *fs = (void *)0;
    EFI_STATUS st;
    if (root_volume) return 0;
    st = (EFI_STATUS)uefi_locate_protocol((void *)&g_simple_file_system, &fs);
    if (st != 0 || !fs) return (int)st;
    /* EFI_SIMPLE_FILE_SYSTEM_PROTOCOL: Revision at 0, OpenVolume at 8. */
    st = ((EFI_STATUS (*)(void *, void **))(*(void **)((char *)fs + SFS_OPEN_VOLUME)))(
        fs, (void **)&root_volume);
    return (int)st;
}

unsigned long long uefi_file_open(const char *path, unsigned long long mode) {
    UINT16 *wide;
    void *fh = (void *)0;
    EFI_STATUS st;
    if (uefi_open_volume() != 0 || !root_volume) return 0;
    wide = to_utf16(path, (size_t *)0);
    if (!wide) return 0;
    st = ((EFI_STATUS (*)(void *, void **, UINT16 *, unsigned long long, unsigned long long))(
        *(void **)((char *)(uintptr_t)root_volume + FILE_OPEN)))(
        (void *)(uintptr_t)root_volume, &fh, wide, (unsigned long long)mode, 0);
    free(wide);
    return st == 0 ? (unsigned long long)(uintptr_t)fh : 0;
}

int uefi_file_read(unsigned long long handle, unsigned long long size, void *buf) {
    unsigned long long len = size;
    EFI_STATUS st;
    if (!handle || !buf) return 2;
    st = ((EFI_STATUS (*)(void *, unsigned long long *, void *))(
        *(void **)((char *)(uintptr_t)handle + FILE_READ)))(
        (void *)(uintptr_t)handle, &len, buf);
    return st == 0 ? (int)len : (int)st;
}

int uefi_file_write(unsigned long long handle, unsigned long long size, void *buf) {
    unsigned long long len = size;
    EFI_STATUS st;
    if (!handle || !buf) return 2;
    st = ((EFI_STATUS (*)(void *, unsigned long long *, void *))(
        *(void **)((char *)(uintptr_t)handle + FILE_WRITE)))(
        (void *)(uintptr_t)handle, &len, buf);
    return st == 0 ? (int)len : (int)st;
}

unsigned long long uefi_file_size(unsigned long long handle) {
    /* EFI_FILE_INFO: Size at offset 0, FileSize at offset 8. */
    GUID info = g_file_info;
    unsigned char buf[128];
    unsigned long long len = sizeof(buf);
    EFI_STATUS st;
    if (!handle) return 0;
    st = ((EFI_STATUS (*)(void *, GUID *, unsigned long long *, void *))(
        *(void **)((char *)(uintptr_t)handle + FILE_GET_INFO)))(
        (void *)(uintptr_t)handle, &info, &len, buf);
    if (st != 0) return 0;
    {
        unsigned long long sz;
        memcpy(&sz, buf + 8, 8);   /* EFI_FILE_INFO.FileSize */
        return sz;
    }
}

int uefi_file_close(unsigned long long handle) {
    void *fn;
    if (!handle) return 2;
    fn = *(void **)((char *)(uintptr_t)handle + FILE_CLOSE);
    return (int)((EFI_STATUS (*)(void *))fn)((void *)(uintptr_t)handle);
}

/* ── Graphics Output Protocol ──────────────────────────────────────── */

static void *gop_ptr = (void *)0;

static int ensure_gop(void) {
    if (gop_ptr) return 0;
    return uefi_locate_protocol((void *)&g_graphics_output, &gop_ptr);
}

int uefi_gop_set_mode(unsigned int mode) {
    void *fn;
    if (ensure_gop() != 0 || !gop_ptr) return 3;
    fn = *(void **)((char *)gop_ptr + GOP_SET_MODE);
    return (int)((EFI_STATUS (*)(void *, unsigned int))fn)(gop_ptr, mode);
}

int uefi_gop_mode(void) {
    void **mode_struct;
    if (ensure_gop() != 0 || !gop_ptr) return -1;
    mode_struct = (void **)((char *)gop_ptr + GOP_MODE);
    if (!mode_struct || !*mode_struct) return -1;
    /* EFI_GRAPHICS_OUTPUT_PROTOCOL_MODE: MaxMode(0), Mode(4), ... */
    return *(int *)((char *)*mode_struct + 4);
}

static void *gop_fb(void) {
    void **mode_struct;
    if (ensure_gop() != 0 || !gop_ptr) return (void *)0;
    mode_struct = (void **)((char *)gop_ptr + GOP_MODE);
    if (!mode_struct || !*mode_struct) return (void *)0;
    /* EFI_GRAPHICS_OUTPUT_PROTOCOL_MODE:
       0: Mode(int), 8: SizeOfInfo(u64), 16: Info(ptr),
       24: FrameBufferBase(u64), 32: FrameBufferSize(u64) */
    return (void *)(uintptr_t)(*(unsigned long long *)((char *)*mode_struct + 24));
}

unsigned long long uefi_framebuffer(void) {
    return (unsigned long long)(uintptr_t)gop_fb();
}

static unsigned int fb_field(unsigned long off) {
    void **mode_struct;
    void *info;
    if (ensure_gop() != 0 || !gop_ptr) return 0;
    mode_struct = (void **)((char *)gop_ptr + GOP_MODE);
    if (!mode_struct || !*mode_struct) return 0;
    /* EFI_GRAPHICS_OUTPUT_PROTOCOL_MODE: MaxMode(0), Mode(4), Info(8),
       SizeOfInfo(16), FrameBufferBase(24), FrameBufferSize(32). */
    info = *(void **)((char *)*mode_struct + 8);
    if (!info) return 0;
    return *(unsigned int *)((char *)info + off);
}

unsigned int uefi_fb_width(void)  { return fb_field(4); }  /* Information.HorizontalResolution */
unsigned int uefi_fb_height(void) { return fb_field(8); }  /* Information.VerticalResolution */
unsigned int uefi_fb_ppsl(void)   { return fb_field(32); } /* Information.PixelsPerScanLine */

void uefi_fb_pixel(unsigned int x, unsigned int y, unsigned int color) {
    unsigned char *fb = (unsigned char *)gop_fb();
    unsigned int ppsl = uefi_fb_ppsl();
    if (!fb) return;
    if (ppsl == 0) ppsl = uefi_fb_width();
    /* GOP pixel format is usually PixelBlueGreenRedReserved8BitPerColor (BGRX). */
    {
        unsigned char *p = fb + ((unsigned long)y * ppsl + x) * 4;
        p[0] = (unsigned char)(color & 0xff);
        p[1] = (unsigned char)((color >> 8) & 0xff);
        p[2] = (unsigned char)((color >> 16) & 0xff);
        p[3] = 0xff;
    }
}

/* ── Simple interactive input ──────────────────────────────────────── */

int input_int(void) {
    char buf[64];
    size_t i = 0;
    unsigned long long v = 0;
    int neg = 0;
    while (i < 60) {
        struct { unsigned short ScanCode; unsigned short UnicodeChar; } key;
        if (uefi_read_key(&key) != 0) return 0;
        if (key.UnicodeChar == 13 || key.UnicodeChar == 10) break;
        if (key.UnicodeChar >= '0' && key.UnicodeChar <= '9') {
            v = v * 10 + (unsigned long long)(key.UnicodeChar - '0');
            buf[i++] = (char)key.UnicodeChar;
        } else if (key.UnicodeChar == '-' && i == 0) {
            neg = 1; buf[i++] = '-';
        } else if (key.UnicodeChar == 8 && i > 0) {
            i--; buf[i] = 0;
        }
    }
    buf[i] = 0;
    return (int)(neg ? -(long long)v : (long long)v);
}

char *input_str(void) {
    char *buf = (char *)malloc(256);
    size_t i = 0;
    if (!buf) return (char *)0;
    while (i < 250) {
        struct { unsigned short ScanCode; unsigned short UnicodeChar; } key;
        if (uefi_read_key(&key) != 0) break;
        if (key.UnicodeChar == 13 || key.UnicodeChar == 10) break;
        if (key.UnicodeChar >= 32 && key.UnicodeChar < 127) buf[i++] = (char)key.UnicodeChar;
        else if (key.UnicodeChar == 8 && i > 0) i--;
    }
    buf[i] = 0;
    return buf;
}
