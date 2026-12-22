import os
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

# Sign-in lockout: 5 failures within 5 minutes locks that username for the rest of the window. Stored in the database
# (login_attempts), so it survives restarts and holds across app instances. Usernames match case-insensitively there.
MAX_ATTEMPTS, WINDOW_S = 5, 300

def is_locked(key, max_attempts=MAX_ATTEMPTS, window=WINDOW_S):
    from database.db_manager import failed_logins
    return failed_logins(key, window) >= max_attempts
def record_failure(key):
    from database.db_manager import add_failed_login
    add_failed_login(key)
def reset_attempts(key):
    from database.db_manager import clear_failed_logins
    clear_failed_logins(key)
