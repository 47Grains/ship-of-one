"""check-separation: слово компании не ловится в LICENSE/NOTICE в корне, в любом другом файле — ловится."""
import importlib.machinery
import importlib.util
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  защита от настоящих команд служб — первым

SCRIPT = Path(__file__).resolve().parent.parent / "orchestrator" / "check-separation"


def load():
    loader = importlib.machinery.SourceFileLoader("check_separation", str(SCRIPT))
    spec = importlib.util.spec_from_loader("check_separation", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Exempt(unittest.TestCase):
    def setUp(self):
        self.cs = load()
        word = "47 " + "Grains"   # само слово в тесте не пишем — проверка разделения поймала бы сам тест
        self.rx = re.compile(f"(?:{word})", re.I)
        self.text = f"Copyright 2026 {word}\n"

    def hits(self, names):
        return self.cs.find_hits(self.rx, names, lambda f: self.text)

    def test_notice_and_license_in_root_are_exempt(self):
        self.assertEqual(self.hits(["NOTICE", "LICENSE"]), [])

    def test_other_files_are_caught(self):
        for name in ["README.md", "docs/NOTICE", "sub/LICENSE", "NOTICE.md", "LICENSE.txt", "orchestrator/x.py"]:
            self.assertEqual(len(self.hits([name])), 1, name)


if __name__ == "__main__":
    unittest.main()
