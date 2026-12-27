# Type aliases (`type Name = Base`, types only) and fixed-width integer spellings
type MyInt = int

type MyInt2 = MyInt

type MyStr = str

type IntPtr = MyInt*

type IntPtrPtr = IntPtr*

type Triple = MyInt[3]

type Byte = ubyte

type Small = small

type USmall = usmall

type Medium = medium

type UMedium = umedium

type Large = large

type ULarge = ularge

struct Box:
    Byte tag
    MyInt value

def bump(a: MyInt2, b: MyInt) -> MyInt:
    return a + b

MyInt g = 10
MyInt2 g2 = bump(g, 32)
IntPtr gp = &g
IntPtrPtr gpp = &gp
MyStr greeting = "aliases ok"
Triple arr = new MyInt[3]
arr[0] = (MyInt)(7)
Box box
box.tag = (Byte)(250)
box.value = (MyInt2)(g2)
bit b = 1
ubit ub = 1
byte by = -5
ubyte uby = 250
short sh = -300
ushort ush = 65000
small sm = -300
usmall usm = 65000
medium med = -50000
umedium umed = 4000000000
uint ui = 4000000000
int16 i16 = -1000
int8 i8 = -120
long lo = 9000000000
ulong ulo = 18000000000000000000
large lar = 9000000000
ularge ular = 18000000000000000000
Small alias_sm = -400
USmall alias_usm = 60000
Medium alias_med = -60000
UMedium alias_umed = 3000000000
Large alias_lar = 8000000000
ULarge alias_ular = 16000000000000000000
print(g2)
print(*gp)
print(**gpp)
print(greeting)
print(arr[0])
print(box.tag)
print(box.value)
print(sizeof(Byte))
print(sizeof(ubit))
print(b)
print(ub)
print(by)
print(uby)
print(sh)
print(ush)
print(sm)
print(usm)
print(med)
print(umed)
print(ui)
print(i16)
print(i8)
print(lo)
print(ulo)
print(lar)
print(ular)
print(alias_sm)
print(alias_usm)
print(alias_med)
print(alias_umed)
print(alias_lar)
print(alias_ular)
