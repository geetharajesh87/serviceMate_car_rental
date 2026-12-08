import unittest

from backend.app import DATA_DIR


class DataTests(unittest.TestCase):
    def test_cars_data_file_exists(self):
        self.assertTrue((DATA_DIR / "cars.json").is_file())


if __name__ == "__main__":
    unittest.main()
