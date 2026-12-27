# Char literals, char arithmetic and C-style ternary expressions.
def to_upper(c: char) -> char:
    if c >= 'a' and c <= 'z':
        return c - 32
    return c

def count_vowels(s: str) -> int:
    int n = 0
    int i = 0
    while s[i] != '\0':
        char c = s[i]
        if c == 'a' or c == 'e' or c == 'i' or c == 'o' or c == 'u':
            n = n + 1
        i = i + 1
    return n

def sign(x: int) -> int:
    return 1 if x > 0 else -1 if x < 0 else 0

public def main() -> int:
    char a = 'A'
    print(int(a))
    print(int('z'))
    print(int('\n'))
    print(int('\0'))
    print(int('A'))
    char b = a + 1
    print(int(b))
    print(b == 'B')
    print(int(to_upper('m')))
    print(count_vowels("the quick brown fox"))
    str s = "abc"
    print(s[2] == 'c')
    char* p = "xyz"
    print(p[0] == 'x')
    print(sign(5))
    print(sign(-5))
    print(sign(0))
    int x = 7
    print(10 if x > 3 else 20)
    print(1 if x > 9 else 2)
    char d = 'y' if x > 3 else 'n'
    print(d == 'y')
    char e = 'a'
    str t = e + "bc"
    print(t)
    return 0
