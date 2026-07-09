# IT-BLUE CCTV — Uruchomienie środowiska lokalnego (Krok 1)

Cel: fizycznie działająca baza PostgreSQL z 7 tabelami z `app/models.py`.

## 1. Instalacja PostgreSQL

**Windows:** pobierz instalator z https://www.postgresql.org/download/windows/ (wersja 16),
podczas instalacji zapamiętaj hasło użytkownika `postgres`.

**Linux (Ubuntu/Debian):**
```bash
sudo apt update && sudo apt install postgresql postgresql-contrib
```

**macOS:**
```bash
brew install postgresql@16 && brew services start postgresql@16
```

## 2. Utworzenie bazy i użytkownika

Wejdź do konsoli psql (Windows: "SQL Shell (psql)" z menu Start; Linux: `sudo -u postgres psql`):

```sql
CREATE USER cctv_user WITH PASSWORD 'wybierz_silne_haslo';
CREATE DATABASE cctv_itblue OWNER cctv_user;
```

## 3. Środowisko Pythona

W katalogu projektu:

```bash
python -m venv venv

# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

pip install -r requirements.txt
```

## 4. Konfiguracja .env

```bash
# skopiuj wzorzec:
cp .env.example .env        # Windows: copy .env.example .env
```

Uzupełnij w `.env`:
- `DATABASE_URL` — wpisz hasło z punktu 2
- `FERNET_KEY` — wygeneruj:
  ```bash
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```

## 5. Inicjalizacja Alembic i pierwsza migracja

```bash
alembic init alembic
```

Następnie dwie ręczne poprawki:

**a)** w pliku `alembic/env.py` — podłącz nasze modele i adres bazy.
Znajdź linię `target_metadata = None` i zamień na:

```python
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from app.models import Base
from app.config import settings

config.set_main_option("sqlalchemy.url", settings.database_url)
target_metadata = Base.metadata
```

**b)** w pliku `alembic.ini` — linię `sqlalchemy.url = ...` możesz zostawić pustą
(adres i tak nadpisujemy z .env w kroku a).

Generowanie i wykonanie migracji:

```bash
alembic revision --autogenerate -m "initial schema"
alembic upgrade head
```

## 6. Weryfikacja (definicja ukończenia Kroku 1)

```bash
psql -U cctv_user -d cctv_itblue -c "\dt"
```

Powinno pokazać 8 tabel: `organizations`, `locations`, `probes`, `devices`,
`test_logs`, `daily_stats`, `probe_commands` + `alembic_version` (techniczna).

✅ Jeśli je widzisz — Krok 1 zamknięty, przechodzimy do Kroku 2 (endpoint /register).

## Częste problemy

- **`psycopg2` nie instaluje się (Windows):** upewnij się, że masz `psycopg2-binary`
  z requirements.txt, nie `psycopg2`.
- **`password authentication failed`:** sprawdź hasło w DATABASE_URL i czy user
  `cctv_user` istnieje (`\du` w psql jako postgres).
- **`alembic: command not found`:** aktywuj venv (punkt 3).
- **Autogenerate wygenerował pustą migrację:** modele nie zostały zaimportowane —
  sprawdź poprawkę (a) w env.py.
