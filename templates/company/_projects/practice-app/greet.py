"""Учебное приложение: приветствие по имени."""


def greet(name):
    return f"Привет, {name}!"


if __name__ == "__main__":
    import sys
    print(greet(sys.argv[1] if len(sys.argv) > 1 else "мир"))
