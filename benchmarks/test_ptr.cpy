public def main() -> int:
    int val = 42
    int* ptr = &val
    print(*ptr)
    return 0
