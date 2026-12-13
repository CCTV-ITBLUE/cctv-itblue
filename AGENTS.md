# Zasady pracy

Odpowiedzi i instrukcje dla właściciela: po polsku, prosto i krótko. Bieżący stan jest w [docs/STAN.md](docs/STAN.md).
Po zakończonej zmianie zaktualizuj go krótko, bez dopisywania dziennika.

## Bezpieczeństwo

- Nie odczytuj ani nie commituj plików `.env`, kluczy i haseł.
- Nie loguj tokenów, kluczy, haseł ani pełnych adresów RTSP.
- Tokeny, sesje i sekrety zaproszeń przechowuj wyłącznie jako SHA-256, hasła kamer wyłącznie zaszyfrowane Fernet.
- Każdy endpoint sondy musi obsługiwać unieważnienie dostępu oraz konflikt instancji.
- Migracja produkcyjna wymaga jawnego przełącznika ochronnego.

## Co wymaga zgody właściciela

- Start, restart, wdrożenie, druga instancja, zmiana konfiguracji i migracja.
  Przed `alembic upgrade` pokaż właścicielowi SQL migracji.
- Operacje na danych klientów i zmiany na pracującej sondzie.
- Zmiany architektury, zakresu produktu, płatne usługi i wzrost kosztów.
- Wysłanie kodu do zdalnego repozytorium.

Analizę, zmianę kodu w kopii roboczej, testy i recenzję wykonuj w uzgodnionym zakresie bez ponownego pytania.
Zgoda na wykonanie zmiany nie jest zgodą na jej wdrożenie.

## Sposób pracy

1. Sprawdź stan Git. Pracuj na osobnej gałęzi w kopii roboczej, nigdy w `/opt/cctv-itblue`.
2. Zmieniaj jeden obszar naraz. Dodaj lub popraw testy.
3. Uruchom `python -m ruff check .`, `python -m ruff format --check .` i `python -m pytest`.
4. Zrób commit z czytelnym opisem. Podaj wynik, dowody i braki. Nie przedstawiaj planu jako wykonanego.

Bezpieczeństwo, komunikacja sond, migracje, dane i wdrożenia wymagają niezależnej recenzji w świeżym kontekście
przed wdrożeniem. Brak dowodu blokuje wdrożenie. Zwykłą zmianę sprawdza jeden recenzent, drobną poprawkę autor.
Po dwóch nieudanych próbach tego samego sprawdzenia zgłoś blokadę.

## Kontrakty

- Znaczniki czasu w API mają strefę i są zapisywane w UTC. Dzień raportu wynika ze strefy lokalizacji.
- Każdy wynik ma unikalny `result_id`, a ponowne przesłanie jest idempotentne.
- Błąd uwierzytelnienia musi wynikać z potwierdzonej nieudanej autoryzacji RTSP. Zawieszenie testów po nim
  jest centralne i wymaga ręcznego odblokowania.
- Rekordów potrzebnych do SLA nie usuwa się kaskadowo. Obiekty się archiwizuje.
- API działa w jednym procesie, a każdy moduł ma dokładnie jeden worker.
