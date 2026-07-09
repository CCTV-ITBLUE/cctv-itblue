# IT-BLUE CCTV — Lista kroków wdrożenia (checklist)

Zasada: każdy etap ma punkt weryfikacji ("✔ Sprawdzenie"). Nie przechodź dalej,
dopóki weryfikacja nie przejdzie. Odhaczaj [x] w miarę postępu.

---

## ETAP 0 — Przygotowanie stanowiska (Twój komputer)

- [ ] 0.1 Zainstaluj Python 3.10+ (sprawdź: `python --version`)
- [ ] 0.2 Zainstaluj Git (sprawdź: `git --version`)
- [ ] 0.3 Zainstaluj edytor (VS Code lub PyCharm)
- [ ] 0.4 Rozpakuj szkielet projektu `cctv-itblue` do katalogu roboczego
- [ ] 0.5 Zainicjalizuj repozytorium: `git init` + pierwszy commit
      (dzięki temu każdy kolejny etap możesz cofnąć)

**✔ Sprawdzenie:** `python --version` pokazuje 3.10+, katalog projektu pod kontrolą Git.

---

## ETAP 1 — Baza danych (lokalnie)

- [ ] 1.1 Zainstaluj PostgreSQL 16 (instrukcja: README_SETUP.md pkt 1)
- [ ] 1.2 Utwórz użytkownika `cctv_user` i bazę `cctv_itblue` (README pkt 2)
- [ ] 1.3 Utwórz venv i zainstaluj zależności (README pkt 3)
- [ ] 1.4 Skopiuj `.env.example` → `.env`, uzupełnij DATABASE_URL i FERNET_KEY (README pkt 4)
- [ ] 1.5 Zainicjalizuj Alembic + poprawka w `alembic/env.py` (README pkt 5)
- [ ] 1.6 Wygeneruj migrację: `alembic revision --autogenerate -m "initial schema"`
- [ ] 1.7 PRZEJRZYJ wygenerowany plik migracji (katalog `alembic/versions/`) —
      upewnij się, że tworzy 7 tabel, zanim go wykonasz
- [ ] 1.8 Wykonaj migrację: `alembic upgrade head`
- [ ] 1.9 Commit: "Etap 1: schemat bazy danych"

**✔ Sprawdzenie:** `psql -U cctv_user -d cctv_itblue -c "\dt"` pokazuje 8 tabel
(7 naszych + alembic_version).

---

## ETAP 2 — Endpoint handshake /register

- [ ] 2.1 Utwórz `app/main.py` — minimalna aplikacja FastAPI ("hello world")
- [ ] 2.2 Uruchom serwer: `uvicorn app.main:app --reload` — sprawdź http://127.0.0.1:8000/docs
- [ ] 2.3 Utwórz `app/schemas.py` — modele Pydantic żądania i odpowiedzi rejestracji
- [ ] 2.4 Utwórz `app/security.py` — hashowanie tokenów (SHA-256)
- [ ] 2.5 Zaimplementuj `POST /register`:
      - [ ] weryfikacja hasha tokena (brak → 401)
      - [ ] sprawdzenie `token_revoked` (true → 403)
      - [ ] logika CONFLICT (inny MAC → blokada + status conflict)
      - [ ] aktualizacja mac/lan_ip/wan_ip/software_version/last_seen_at
      - [ ] odpowiedź: tożsamość lub status "unassigned"
- [ ] 2.6 Dodaj skrypt pomocniczy `scripts/create_probe.py` — generuje token,
      zapisuje hash do bazy, wyświetla token JEDNORAZOWO (do wpisania na kartę SD)
- [ ] 2.7 Test ręczny przez /docs lub curl: zarejestruj testową sondę
- [ ] 2.8 Test scenariuszy błędnych: zły token (401), token unieważniony (403),
      ten sam token z innym MAC (conflict)
- [ ] 2.9 Commit: "Etap 2: endpoint /register"

**✔ Sprawdzenie:** wszystkie 4 scenariusze (sukces / 401 / 403 / conflict)
zachowują się zgodnie z oczekiwaniem, wpis w tabeli `probes` się aktualizuje.

---

## ETAP 3 — Endpointy /tasks i /results

- [ ] 3.1 Utwórz `app/crypto.py` — szyfrowanie/deszyfrowanie haseł kamer (Fernet)
- [ ] 3.2 Skrypt pomocniczy `scripts/add_device.py` (lub tymczasowy endpoint) —
      dodanie testowej organizacji, lokalizacji i kamery z zaszyfrowanym hasłem
- [ ] 3.3 Zaimplementuj `GET /tasks`:
      - [ ] autoryzacja tokenem (wspólna zależność z etapu 2)
      - [ ] zwrot listy urządzeń przypisanej lokalizacji (z odszyfrowanymi hasłami, po TLS)
      - [ ] uwzględnienie `frozen_until` (kamera zamrożona → flaga w odpowiedzi)
      - [ ] uwzględnienie `is_active` (wyłączone urządzenia pomijane)
- [ ] 3.4 Zaimplementuj `POST /results`:
      - [ ] zapis wyników do `test_logs`
      - [ ] aktualizacja `devices.status` i `frozen_until` (gdy AUTH_ERROR)
      - [ ] aktualizacja `probes.last_seen_at`
- [ ] 3.5 Test ręczny: pobierz zadania, odeślij sfabrykowane wyniki, sprawdź wpisy w bazie
- [ ] 3.6 Commit: "Etap 3: endpointy /tasks i /results"

**✔ Sprawdzenie:** pełny obieg curl-em: /register → /tasks → /results,
wpis pojawia się w `test_logs`, status urządzenia się zmienia.

---

## ETAP 4 — Przebudowa sondy (nadal na Twoim komputerze)

- [ ] 4.1 Dodaj do sondy odczyt PROBE_TOKEN z pliku config.ini
- [ ] 4.2 Dodaj handshake /register przy starcie (+ ponawianie gdy "unassigned")
- [ ] 4.3 Rozdziel pętle: heartbeat 60 s / pełny cykl testów 5 min
- [ ] 4.4 Przebuduj kaskadę testów:
      - [ ] ping → fallback TCP 554 → test autoryzacji DESCRIBE → klatka OpenCV
      - [ ] pomiar latency_ms przy pingu
      - [ ] statusy: ONLINE / OFFLINE / AUTH_ERROR / STREAM_ERROR
      - [ ] zamrożenie sterowane centralnie (frozen_until z /tasks, nie tylko RAM)
- [ ] 4.5 Test na PRAWDZIWEJ kamerze w Twoim biurze (lub taniej kamerze testowej):
      - [ ] scenariusz poprawny (ONLINE)
      - [ ] złe hasło (AUTH_ERROR po 2 próbach, zamrożenie widoczne w bazie)
      - [ ] kamera odłączona (OFFLINE)
- [ ] 4.6 Commit: "Etap 4: sonda v1 — pełny obieg"

**✔ Sprawdzenie:** sonda działa u Ciebie lokalnie przez min. 1 godzinę bez błędów,
wyniki spływają do bazy co 5 min, heartbeat co 60 s aktualizuje last_seen_at.

---

## ETAP 5 — Komenda REBOOT (kolejka komend)

- [ ] 5.1 Endpoint `GET /commands` (odbiór PENDING przy heartbeacie) +
      `POST /commands/{id}/ack` (potwierdzenie wykonania)
- [ ] 5.2 Obsługa REBOOT w sondzie (na komputerze: symulacja restartem procesu)
- [ ] 5.3 Test: wstaw komendę do bazy ręcznie, sprawdź cykl pending → delivered → completed
- [ ] 5.4 Commit: "Etap 5: kolejka komend + REBOOT"

**✔ Sprawdzenie:** komenda przechodzi pełny cykl statusów, sonda ją wykonuje.

---

## ETAP 6 — Pierwsze RPi (przenosiny sondy na sprzęt docelowy)

- [ ] 6.1 Wgraj Raspberry Pi OS Lite na kartę SD
- [ ] 6.2 Zainstaluj zależności sondy (Python, OpenCV, requests)
- [ ] 6.3 Skonfiguruj NTP przed startem usługi (systemd: After=time-sync.target)
- [ ] 6.4 Usługa systemd dla sondy (autostart po włączeniu zasilania)
- [ ] 6.5 Wygeneruj token skryptem z etapu 2.6, wpisz do config.ini na karcie
- [ ] 6.6 Test end-to-end: RPi w Twojej sieci biurowej → Twój komputer z API
- [ ] 6.7 Test odporności: wyciągnij zasilanie w trakcie pracy → RPi wstaje,
      sonda startuje sama, dane spływają
- [ ] 6.8 (Później, przed produkcją) OverlayFS read-only + partycja zapisywalna
- [ ] 6.9 Commit: skrypty instalacyjne / unit systemd do repo

**✔ Sprawdzenie:** RPi po restarcie zasilania samo wraca do pracy bez Twojej ingerencji.

---

## ETAP 7 — Retencja logów

- [ ] 7.1 Skrypt agregujący: test_logs starsze niż 7 dni → daily_stats → usunięcie
- [ ] 7.2 Harmonogram (cron / APScheduler) — uruchamianie raz na dobę w nocy
- [ ] 7.3 Test na sztucznych danych (wstaw logi z datą sprzed 10 dni, uruchom, sprawdź)
- [ ] 7.4 Commit: "Etap 7: retencja i agregacja"

**✔ Sprawdzenie:** po uruchomieniu skryptu stare logi znikają, daily_stats
zawiera poprawny uptime_percent.

---

## ETAP 8 — Panel GUI (minimum użyteczne)

- [ ] 8.1 Widok listy sond (status, last_seen_at, telemetria)
- [ ] 8.2 Widok lokalizacji z listą kamer i ich statusami
- [ ] 8.3 Przycisk "Testuj teraz" (komenda RUN_TESTS) i "Restart sondy"
- [ ] 8.4 Przycisk "Unieważnij token" (rewokacja)
- [ ] 8.5 Historia logów urządzenia (ostatnie 24h/7 dni)
- [ ] 8.6 Odświeżanie przez polling REST co 15–30 s
- [ ] 8.7 Commit: "Etap 8: panel GUI v1"

**✔ Sprawdzenie:** cały codzienny workflow (podgląd, test na żądanie, restart)
wykonujesz z przeglądarki, bez dotykania konsoli.

---

## ETAP 9 — OTA_UPDATE (osobny, poważny etap — dopiero gdy 1-8 stabilne)

- [ ] 9.1 Generowanie pary kluczy do podpisów, podpisywanie paczek
- [ ] 9.2 Weryfikacja podpisu po stronie sondy przed podmianą kodu
- [ ] 9.3 Dwie wersje na partycji zapisywalnej + health-check + auto-rollback
- [ ] 9.4 Staged rollout (flaga "sonda testowa" w bazie)
- [ ] 9.5 Test rollbacku: wypuść celowo zepsutą wersję, sonda musi sama wrócić

**✔ Sprawdzenie:** zepsuta aktualizacja NIE unieruchamia sondy (auto-rollback działa).

---

## ETAP 10 — Produkcja

- [ ] 10.1 Przeniesienie API + bazy na serwer biurowy (lub decyzja: VPS)
- [ ] 10.2 HTTPS z prawdziwym certyfikatem (np. Let's Encrypt + Caddy/Nginx)
- [ ] 10.3 Monitoring zewnętrzny centrali (UptimeRobot) + powiadomienia
- [ ] 10.4 Automatyczny nocny pg_dump kopiowany poza serwer
- [ ] 10.5 Pierwsza sonda u prawdziwego klienta (najlepiej najbliższego geograficznie)
- [ ] 10.6 Tydzień obserwacji → dopiero potem kolejne wdrożenia

**✔ Sprawdzenie:** system działa u pierwszego klienta 7 dni bez interwencji,
raport uptime generuje się poprawnie.

---

## Zasady przekrojowe

1. **Commit po każdym etapie** — zawsze masz punkt powrotu.
2. **Nie przeskakuj weryfikacji** — błąd znaleziony na etapie N kosztuje 10x mniej
   niż znaleziony na etapie N+3.
3. **Etapy 1-5 w całości na Twoim komputerze** — RPi i serwer nie są potrzebne
   do momentu, gdy logika działa.
4. **Jedna zmienna naraz** — przy przenosinach na RPi (etap 6) nie zmieniaj
   jednocześnie kodu sondy; kod ma być identyczny jak przetestowany w etapie 4.
