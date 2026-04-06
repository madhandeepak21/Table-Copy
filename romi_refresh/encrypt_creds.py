import rsa
import sys

if len(sys.argv) != 4:
    print("Usage: python encrypt_creds.py <username> <password> <private_key.pem>")
    sys.exit(1)

username = sys.argv[1]
password = sys.argv[2]
key_file = sys.argv[3]

# Load private key
with open(key_file, "rb") as f:
    private_key = rsa.PrivateKey.load_pkcs1(f.read())

# ✅ Derive public key correctly (rsa library way)
public_key = rsa.PublicKey(private_key.n, private_key.e)

data = f"{username}/{password}".encode("ascii")

# Encrypt using derived public key
encrypted = rsa.encrypt(data, public_key)

out_file = f"{username}.enc"
with open(out_file, "wb") as f:
    f.write(encrypted)

print(f"Encrypted credentials written to: {out_file}")