import os, time
from cryptography.fernet import Fernet

def generate_key():
    return Fernet.generate_key().decode()

def _cipher():
    key = os.getenv("FILE_ENCRYPTION_KEY")
    if not key:  # fail closed: a random key per start would make stored files unreadable after a restart
        raise RuntimeError("FILE_ENCRYPTION_KEY is not set. Create one with: python -c \"from security import generate_key; print(generate_key())\"")
    return Fernet(key.encode())

def encrypt_file(b): return _cipher().encrypt(b)
def decrypt_file(b): return _cipher().decrypt(b)

_fails = {}
def is_locked(key, max_attempts=5, window=300):
    now = time.time(); _fails[key] = [t for t in _fails.get(key, []) if now - t < window]
    return len(_fails[key]) >= max_attempts
def record_failure(key): _fails.setdefault(key, []).append(time.time())
def reset_attempts(key): _fails.pop(key, None)
