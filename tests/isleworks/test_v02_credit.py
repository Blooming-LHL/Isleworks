import unittest
from isleworks.credit import validate_quote


class V02CreditTests(unittest.TestCase):
    def test_floor_interest_and_encoding_bound(self):
        validate_quote(1, 9999)
        with self.assertRaises(ValueError):
            validate_quote(2**53, 0)
        with self.assertRaises(ValueError):
            validate_quote(1, -1)


if __name__ == "__main__":
    unittest.main()
