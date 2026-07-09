# IT-BLUE CCTV — kontekst projektu

## Czym jest ten projekt

System klasy NOC do automatycznego monitorowania instalacji CCTV u wielu klientów
(umowy serwisowe SLA). Dwa komponenty:
- **Centrala** (ten projekt): FastAPI + PostgreSQL + panel WWW, hostowana na serwerze Ubuntu 24.04
- **Sonda** (agent): Python na Raspberry Pi / thin client w sieci LAN klienta,
  testuje kamery i raportuje do centrali

Komunikacja WYŁĄCZNIE outbound od sondy (HTTPS). Bez WebSockets — panel używa REST pollingu.

## Stack

- Python 3.10+, FastAPI, SQLAlchemy 2.0 (składnia Mapped/mapped_column), Alembic
- PostgreSQL 16
- Szyfrowanie: cryptography (Fernet) — hasła kamer w bazie
- Sonda: requests, OpenCV (RTSP), socket (testy TCP/DESCRIBE)

## Struktura

- `app/models.py` — 7 tabel: organizations, locations, probes, devices, test_logs,
  daily_stats, probe_commands. NIE zmieniaj schematu bez migracji Alembic.
- `app/database.py` — engine, SessionLocal, get_db (dependency FastAPI)
- `app/config.py` — Settings z .env (DATABASE_URL, FERNET_KEY)
- `.env` — sekrety, NIGDY nie czytaj ani nie commituj tego pliku

## Kluczowe konwencje bezpieczeństwa (nie łam ich)

1. Tokeny sond w bazie jako **hash SHA-256** (kolumna auth_token_hash), nigdy plaintext.
2. Hasła kamer w bazie **zaszyfrowane Fernet** (kolumna password_encrypted),
   szyfrowanie/deszyfrowanie tylko w warstwie serwisowej.
3. Klucz Fernet tylko z .env — nigdy w kodzie.
4. Endpoint /register NIE zwraca haseł kamer — tylko tożsamość. Hasła idą przez /tasks.
5. Rewokacja: probes.token_revoked=true → 403 na każdym endpoincie.
6. Konflikt: ten sam token z innym MAC → status conflict, blokada sesji.

## Logika domenowa

- Kaskada testów kamery: ping → fallback TCP 554 → autoryzacja RTSP (DESCRIBE) → klatka.
- Statusy urządzeń: ONLINE / OFFLINE / AUTH_ERROR / STREAM_ERROR (enum DeviceStatus).
- Anti-Lockout: 2× kod 401 z rzędu → devices.frozen_until = now + 1h, status AUTH_ERROR.
  Stan zamrożenia żyje w bazie (nie tylko w RAM sondy) i wraca do sondy przez /tasks.
- Sonda: heartbeat co 60 s (komendy + telemetria), pełny cykl testów co 5 min.
- Komendy (probe_commands): RUN_TESTS / REBOOT / OTA_UPDATE,
  cykl statusów pending → delivered → completed/failed.
- Retencja: test_logs > 7 dni → agregacja do daily_stats → usunięcie surowych.

## Plan prac (checklist_wdrozenia.md — trzymaj się kolejności)

Etap 1: baza + migracje ✅/🔨 → Etap 2: POST /register → Etap 3: GET /tasks,
POST /results → Etap 4: przebudowa sondy → Etap 5: kolejka komend + REBOOT →
Etap 6: RPi → Etap 7: retencja → Etap 8: GUI → Etap 9: OTA → Etap 10: produkcja

## Zasady pracy

- Po każdym etapie: commit z opisem "Etap N: ...".
- Przed wykonaniem migracji Alembic zawsze pokaż mi wygenerowany plik do przejrzenia.
- Testy ręczne przez /docs (Swagger) lub curl — opisz mi scenariusz testowy po implementacji.
- Odpowiadaj po polsku.
