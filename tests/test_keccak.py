import hashlib
import unittest

from wif.keccak import keccak256, selector


class KeccakTest(unittest.TestCase):
    def test_published_vectors(self):
        self.assertEqual(
            keccak256(b"").hex(),
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
        )
        self.assertEqual(
            keccak256(b"hello world").hex(),
            "47173285a8d7341e5e972fc677286384f802f8ef42a5ec5f03bbfa254cb01fad",
        )

    def test_known_selectors(self):
        self.assertEqual(selector("transfer(address,uint256)"), "0xa9059cbb")
        self.assertEqual(selector("approve(address,uint256)"), "0x095ea7b3")
        self.assertEqual(selector("Error(string)"), "0x08c379a0")
        self.assertEqual(selector("Panic(uint256)"), "0x4e487b71")

    def test_permutation_matches_hashlib_sha3_on_long_inputs(self):
        # Same sponge, NIST padding: lengths around and across the 136-byte rate.
        for length in (0, 1, 135, 136, 137, 271, 272, 1000):
            data = bytes((i * 7 + 3) % 256 for i in range(length))
            self.assertEqual(
                keccak256(data, _delimiter=0x06).hex(),
                hashlib.sha3_256(data).hexdigest(),
                msg=f"length {length}",
            )


if __name__ == "__main__":
    unittest.main()
