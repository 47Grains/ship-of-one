"""Навчальний застосунок: привітання за іменем."""


def greet(name):
    return f"Привіт, {name}!"


if __name__ == "__main__":
    import sys
    print(greet(sys.argv[1] if len(sys.argv) > 1 else "світе"))
