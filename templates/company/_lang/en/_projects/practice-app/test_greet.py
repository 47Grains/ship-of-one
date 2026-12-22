import unittest

from greet import greet


class GreetTest(unittest.TestCase):
    def test_greet(self):
        self.assertEqual(greet("Anna"), "Hello, Anna!")


if __name__ == "__main__":
    unittest.main()
