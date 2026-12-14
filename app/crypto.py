"""Encryption at rest for tokens and the client secret (Fernet: AES + HMAC)."""
from cryptography.fernet import Fernet


class Cipher:
    def __init__(self, key):
        self._fernet = Fernet(key.encode())

    def encrypt(self, text):
        return self._fernet.encrypt(text.encode()).decode()

    def decrypt(self, token):
        return self._fernet.decrypt(token.encode()).decode()
