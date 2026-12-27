# Regression: global str self-append optimization used to be applied only to locals.
str S = "hi"

def add_bang() -> void:
    S = S + "!"

def main() -> int:
    print(S)
    add_bang()
    print(S)
    S = S + " there"
    print(S)
    return 0
