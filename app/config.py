"""
Konfiguracja aplikacji — wszystkie sekrety czytane z pliku .env.
Plik .env NIGDY nie trafia do repozytorium (wpis w .gitignore).
"""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Połączenie z PostgreSQL, np.:
    # postgresql://cctv_user:tajnehaslo@localhost:5432/cctv_itblue
    database_url: str

    # Klucz Fernet do szyfrowania haseł kamer w bazie.
    # Wygenerowanie (jednorazowo):
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    fernet_key: str

    class Config:
        env_file = ".env"


settings = Settings()
