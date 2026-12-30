# Function pointers: typed declaration + indirect calls.

def add(a: int, b: int) -> int:
    return a + b

def mul(a: int, b: int) -> int:
    return a * b

def greet(s: str) -> void:
    print(s)

struct CallbackTable:
    functionptr (*binary)(int, int) -> int

def main() -> int:
    functionptr (*c)(int, int) -> int = add
    print(c(3, 4))
    print((*c)(10, 20))
    c = mul
    print(c(6, 7))
    functionptr (*d)(int, int) -> int
    d = add
    print(d(8, 9))
    functionptr (*g)(str) -> void = greet
    g("fnptr-void")
    # `*void` / `void*` sugar keeps working with a `(*f)(args) -> ret` RHS.
    *void e = (*mul)(int, int) -> int
    print(e(2, 5))
    CallbackTable* callbacks = new CallbackTable
    callbacks.binary = add
    print(callbacks.binary(12, 4))
    callbacks.binary = mul
    print(callbacks.binary(6, 7))
    return 0
