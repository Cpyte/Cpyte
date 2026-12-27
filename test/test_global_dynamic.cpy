# Regression: top-level dynamic/dynamic[] globals must be one shared slot
# visible to every function, including functions defined before the declaration.
def early() -> int:
    print(G)
    return 0

dynamic G
dynamic[] A = [7, 8]

def show() -> int:
    print(G)
    print(A[0])
    print(A[1])
    return 0

def set_g(v: int) -> int:
    G = v
    return 0

def mutate_a() -> int:
    A[0] = A[0] + 10
    A[1] = 99
    return 0

G = 5

def main() -> int:
    early()
    show()
    set_g(21)
    mutate_a()
    show()
    G = "str"
    show()
    print(has(G))
    del G
    print(has(G))
    return 0
