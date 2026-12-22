"""Кодировка текста: на Windows read_text()/open()/subprocess(text=True) без encoding берут cp1251 и
падают на UTF-8 (реестр агентов, задачи, вывод git). Тест обходит весь код фреймворка и ловит такие вызовы:

  * Path.read_text() / write_text() без encoding;
  * open() / Path.open() в текстовом режиме без encoding;
  * subprocess.run/Popen/check_output/… с text=True (universal_newlines) без encoding;
  * print в консоль: у каждого скрипта, который печатает кириллицу, поток stdout/stderr переключён на utf-8
    (reconfigure) — иначе в cp1251/cp866 вывод падает на символах вне кодовой страницы.
"""
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
SUBPROCESS = {"run", "Popen", "check_output", "check_call", "call"}


def python_files():
    out = []
    for base in (ROOT / "orchestrator", ROOT / "tests"):
        for p in sorted(base.rglob("*")):
            if "__pycache__" in p.parts or not p.is_file() or p.suffix in (".md", ".pyc", ".json", ".txt"):
                continue
            if p.suffix == ".py":
                out.append(p)
                continue
            try:
                with p.open("rb") as fh:
                    first = fh.readline()
            except OSError:
                continue
            if first.startswith(b"#!") and b"python" in first:
                out.append(p)
    return out


def _kw(call, name):
    return next((k for k in call.keywords if k.arg == name), None)


def _const(node):
    return node.value if isinstance(node, ast.Constant) else None


def violations(source, filename="<src>"):
    """Список (строка, описание) для исходника."""
    return [(n.lineno, why) for n, why in violating_calls(ast.parse(source, filename))]


def violating_calls(tree):
    """Вызовы (узел ast, описание) с текстовым вводом-выводом без encoding."""
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        has_enc = _kw(node, "encoding") is not None
        if isinstance(f, ast.Attribute) and f.attr in ("read_text", "write_text") and not has_enc:
            bad.append((node, f"{f.attr}() без encoding"))
        elif (isinstance(f, ast.Name) and f.id == "open") or \
                (isinstance(f, ast.Attribute) and f.attr == "open" and not (isinstance(f.value, ast.Name)
                                                                           and f.value.id in ("os", "webbrowser"))):
            mode_node = node.args[0 if isinstance(f, ast.Attribute) else 1] if len(node.args) > (0 if isinstance(f, ast.Attribute) else 1) else None
            mode = _const(mode_node) if mode_node is not None else None
            if mode is None and _kw(node, "mode") is not None:
                mode = _const(_kw(node, "mode").value)
            if not (isinstance(mode, str) and "b" in mode) and not has_enc:
                bad.append((node, "open() в текстовом режиме без encoding"))
        elif isinstance(f, ast.Attribute) and f.attr in SUBPROCESS and isinstance(f.value, ast.Name) \
                and f.value.id == "subprocess" or (isinstance(f, ast.Name) and f.id in ("Popen",)):
            text = _kw(node, "text") or _kw(node, "universal_newlines")
            if text is not None and _const(text.value) is not False and not has_enc:
                bad.append((node, "subprocess с text=True без encoding"))
    return bad


class NoImplicitEncoding(unittest.TestCase):
    def test_detector_catches_each_kind(self):
        src = ("from pathlib import Path\nimport subprocess\n"
               "Path('a').read_text()\nPath('a').write_text('x')\nopen('a')\nopen('a', 'w')\nPath('a').open()\n"
               "subprocess.run(['x'], text=True)\nsubprocess.Popen(['x'], universal_newlines=True)\n")
        self.assertEqual([b[0] for b in violations(src)], [3, 4, 5, 6, 7, 8, 9])

    def test_detector_accepts_explicit_encoding_binary_and_bytes(self):
        src = ("from pathlib import Path\nimport subprocess, os\n"
               "Path('a').read_text(encoding='utf-8')\nPath('a').write_text('x', encoding='utf-8')\n"
               "open('a', 'rb')\nopen('a', 'w', encoding='utf-8')\nPath('a').open('rb')\nos.open('a', 0)\n"
               "subprocess.run(['x'], text=True, encoding='utf-8')\nsubprocess.run(['x'], capture_output=True)\n")
        self.assertEqual(violations(src), [])

    def test_framework_has_no_text_io_without_encoding(self):
        found = []
        for p in python_files():
            for line, why in violations(p.read_text(encoding="utf-8"), str(p)):
                found.append(f"{p.relative_to(ROOT)}:{line}: {why}")
        self.assertEqual(found, [], "явно указывайте encoding='utf-8' (Windows читает в cp1251):\n" + "\n".join(found))

    def test_scripts_that_print_switch_streams_to_utf8(self):
        """Точки входа (скрипты в orchestrator/ без расширения и *.py с main), которые печатают, переключают
        stdout/stderr на utf-8 — иначе в консоли cp1251/cp866 кириллица и значки (✓ ⛔) роняют print."""
        missing = []
        for p in python_files():
            if ROOT / "tests" in p.parents or p.parent.name == "hooks" and p.suffix == ".py" and False:
                continue
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src)
            prints = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
                         for n in ast.walk(tree))
            entry = "__main__" in src or src.startswith("#!")
            if prints and entry and p.suffix == "" or (prints and "__main__" in src and p.suffix == ".py"):
                if "reconfigure" not in src and "PYTHONIOENCODING" not in src:
                    missing.append(str(p.relative_to(ROOT)))
        self.assertEqual(missing, [], "нет sys.stdout.reconfigure(encoding='utf-8'): " + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
