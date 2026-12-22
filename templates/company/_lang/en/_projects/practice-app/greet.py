"""Practice app: greeting by name."""


def greet(name):
    return f"Hello, {name}!"


if __name__ == "__main__":
    import sys
    print(greet(sys.argv[1] if len(sys.argv) > 1 else "world"))
