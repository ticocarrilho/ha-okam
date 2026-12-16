"""P2P cipher for the O-KAM/VStarCam camera protocol.

The substitution table and algorithm were documented by Brown Fine Security
(https://github.com/BrownFineSecurity/vstarcam-p2p-decrypt) under the MIT
license; that attribution is preserved here and in the project LICENSE.
"""

P2P_KEY = b"vstarcam2019"

P2P_TABLE = bytes.fromhex(
    "7c9ce84a13dedcb22f2123e4307b3d8cbc0b270c3cf79ae7087196009785efc1"
    "1fc4dba1c2ebd901faba3b05b81587832872d18b5ad6da9358feaacc6e1bf0a3"
    "88ab43c00db545384f502266207f075b14981d9ba72ab9a8cbf1fc4947063eb1"
    "0e043a945eee541134dd4df9ecc7c9e3781a6f706ba4bda95dd5f8e5bb26af42"
    "37d8e1020aae5f1cc573094e6924906d12b319ad748a2940f52dbea559e0f479"
    "d24bce8982488425c6912ba2fb8fe9a6b09e3f65f603312eac0f952c5ced39b7"
    "336c567eb4a0fd7a815351868d9f77ff6a80dfe2bf10d775645776f355cdd0c8"
    "18e6364162cf99f2324c67606192cad3ea637d16b68ed46835c3529d46441e17"
)


class P2PCipher:
    """Static XOR stream cipher using a chained table lookup."""

    def __init__(self, key: bytes = P2P_KEY) -> None:
        self.key = [0, 0, 0, 0]
        for value in key[:21]:
            self.key[0] = (self.key[0] + value) & 0xFF
            self.key[1] = (self.key[1] - value) & 0xFF
            self.key[2] = (self.key[2] + value // 3) & 0xFF
            self.key[3] ^= value

    def decrypt(self, ciphertext: bytes) -> bytes:
        out = bytearray()
        for index, value in enumerate(ciphertext):
            previous = 0 if index == 0 else ciphertext[index - 1]
            out.append(value ^ P2P_TABLE[(previous + self.key[previous & 3]) & 0xFF])
        return bytes(out)

    def encrypt(self, plaintext: bytes) -> bytes:
        out = bytearray()
        previous = 0
        for value in plaintext:
            lookup = P2P_TABLE[(previous + self.key[previous & 3]) & 0xFF]
            encrypted = value ^ lookup
            out.append(encrypted)
            previous = encrypted
        return bytes(out)
