from cryptography.hazmat.primitives.serialization import (
    pkcs12, Encoding, PrivateFormat, NoEncryption
)

with open("roulette.pfx", "rb") as f:
    pfx = f.read()

password = b"RouletteDev2026!"

key, cert, chain = pkcs12.load_key_and_certificates(
    pfx, password
)

with open("key.pem", "wb") as f:
    f.write(key.private_bytes(
        Encoding.PEM,
        PrivateFormat.PKCS8,
        NoEncryption()
    ))

with open("cert.pem", "wb") as f:
    f.write(cert.public_bytes(Encoding.PEM))

print("Created key.pem and cert.pem")