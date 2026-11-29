import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from main import detect_coins, load_grayscale, make_validation_images  # noqa: E402


class CoinCounterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = load_grayscale(ROOT / "data" / "coins.png")

    def test_original_contains_24_coins(self):
        self.assertEqual(len(detect_coins(self.image).circles), 24)

    def test_controlled_degradations_preserve_count(self):
        for name, image in make_validation_images(self.image).items():
            with self.subTest(name=name):
                self.assertEqual(len(detect_coins(image).circles), 24)


if __name__ == "__main__":
    unittest.main()
