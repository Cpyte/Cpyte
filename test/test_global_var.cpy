# Top-level NON-const variables are module globals visible to every function.
# Regression: top-level statements are normally lowered into `main` *after*
# function bodies are emitted, so a plain global (`int G = 5`) referenced from
# a function used to fail codegen with `Undefined variable 'G'`.

int G = 5
double D = 1.5
str S = "hi"
big B = 3


struct Vec3:
    int x
    int y
    int z


def make_vec() -> Vec3:
    Vec3 v
    v.x = 1
    v.y = 2
    v.z = 3
    return v


Vec3 V = make_vec()


def bump() -> void:
    G = G + 1
    D = D + 1.0


def read_g() -> int:
    return G


def main():
    print(G)          # 5
    bump()
    print(read_g())   # 6
    print(D)          # 2.500000
    print(S)          # hi
    print(B + B)      # 6
    print(V.x)        # 1
    print(V.z)        # 3
    G += 10
    print(G)          # 16
    int* p = &G
    *p = 100
    print(read_g())   # 100
    S = S + "!"
    print(S)          # hi!
