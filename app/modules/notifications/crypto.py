import json

from cryptography.fernet import Fernet


def encrypt(settings, data):
    return (
        Fernet(settings.fernet_key.get_secret_value().encode())
        .encrypt(json.dumps(data).encode())
        .decode()
    )


def decrypt(settings, text):
    return json.loads(
        Fernet(settings.fernet_key.get_secret_value().encode()).decrypt(text.encode())
    )
