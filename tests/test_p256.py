"""The pure-Python P-256 the ticket and device guards sign with, checked against PyCryptodome."""
import ast
import os
import unittest

from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

from Libs import p256


class P256Tests(unittest.TestCase):
    def test_public_points_and_signatures_match_pycryptodome(self):
        for _ in range(8):
            secret = p256.new_secret()
            reference = ECC.construct(curve='P-256', d=secret)
            point = p256.public_point(secret)
            self.assertEqual(point, reference.public_key().export_key(format='SEC1', compress=False))
            message = b'ticket=t&path=/passport/account/info/v2/&timestamp=1798000000'
            signature = p256.sign(secret, message)
            # DER SEQUENCE {r, s}: verifies with the public key alone.
            verifier = DSS.new(ECC.import_key(point, curve_name='P-256'), 'fips-186-3', encoding='der')
            verifier.verify(SHA256.new(message), signature)
            with self.assertRaises(ValueError):
                verifier.verify(SHA256.new(message + b'x'), signature)

    def test_known_vector(self):
        # d = 1: the public point is the generator.
        self.assertEqual(p256.public_point(1), b'\x04' + p256.G[0].to_bytes(32, 'big') + p256.G[1].to_bytes(32, 'big'))
        for bad in (0, p256.N):
            with self.assertRaises(ValueError):
                p256.public_point(bad)

    def test_the_guards_do_not_load_pycryptodome_ecc(self):
        """PyCryptodome loads its curve modules and native libraries dynamically, which the Nuitka bundle missed
        (v3.2.8: No module named 'Crypto.PublicKey._nist_ecc')."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ('Libs/passport_token.py', 'Libs/p256.py'):
            tree = ast.parse(open(os.path.join(root, name), encoding='utf-8').read())
            modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
            modules |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
            self.assertFalse({module for module in modules if module.split('.')[0] == 'Crypto'}, name)


if __name__ == '__main__':
    unittest.main()
