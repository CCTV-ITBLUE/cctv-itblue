# Jądro IT-BLUE CCTV — kontrakt wersji 1

Ten dokument definiuje granicę odpowiedzialności jądra.
Jądro jest niewielkim serwerem przyjmującym fakty od sond. Funkcje obsługi awarii,
powiadamiania i raportowania są rozszerzeniami z własnym kodem, stanem i ekranami.

## Co należy do jądra

| Odpowiedzialność | Kod | Gwarancja |
| --- | --- | --- |
| Konfiguracja, połączenie z bazą, transakcje | `app/kernel/config.py`, `database.py` | Oddzielne środowiska; blokada zmian schematu produkcji bez jawnego przełącznika |
| Operatorzy, sesje, CSRF, szyfrowanie | `security.py` | Brak haseł/tokenów w logach; wszystkie konta operatorów mają obecnie te same prawa |
| Klienci, lokalizacje i urządzenia | `models.py`, `admin.py` | Stabilne identyfikatory, archiwizacja zamiast kasowania historii |
| Rejestracja i tożsamość sond | `probe_enrollment.py`, `probe_v2_api.py` | Certyfikat urządzenia, związanie z instancją, unieważnienie i odnowienie, blokada konfliktu |
| Konfiguracja testów i zdalne zadania | `probes.py`, `schemas.py` | Sonda pobiera zadania przez połączenie wychodzące; test wskazanej kamery |
| Odbiór wyników, kolejność i deduplikacja | `probes.py`, `services.py` | Ponowne wysłanie result_id nie powiela wyniku; starszy pomiar nie nadpisuje nowszego stanu |
| Ochrona kont kamer | `services.py` | Dwa potwierdzone odrzucenia logowania wstrzymują testy; wymagane ręczne odblokowanie |
| Harmonogram i surowa historia | `models.py`, `services.py` | UTC; wersje harmonogramów; niezmienne wyniki; planowy serwis z datą zakończenia |
| Trwały dziennik zdarzeń | `events.py`, `runtime.py` | Fakt i jego zdarzenie zapisują się w tej samej transakcji |
| Ładowanie rozszerzeń i nadzór ich pracy | `contracts.py`, `registry.py`, `health.py` | Zgodność z kernel API, kontrola zależności, wspólny stan gotowości |

`app/main.py` jest punktem składania aplikacji. Montuje API jądra i włączone
moduły, ustawia nagłówki bezpieczeństwa i podaje powłokę panelu.
`app/static/app.js` obsługuje logowanie, adres strony, menu i ładowanie ekranów;
`app/static/ui.js` zawiera wspólne elementy interfejsu.

Jądro **nie oblicza SLA, nie rozstrzyga cyklu życia incydentów i nie wysyła
wiadomości**. Podgląd na żądanie zleca sondzie i udostępnia zwróconą klatkę
wyłącznie operatorowi, który ją zamówił. Nie zna klas ani funkcji konkretnego
modułu. Test `test_kernel_has_no_concrete_module_imports` pilnuje tej granicy.

## Moduły dostarczone z aplikacją

| Moduł | Własna odpowiedzialność | Zależności | Osobna usługa |
| --- | --- | --- | --- |
| `workspace` | Ekrany klientów, lokalizacji, kamer, sond i dziennika | Jądro | Nie |
| `alarms` | Incydenty, brak pomiarów, trwały unknown, konflikty, telemetria, przypomnienia, obsługa serwisowa | Jądro | `cctv-module@alarms` |
| `notifications` | Odbiorcy, szyfrowana konfiguracja, kolejka i historia prób, SMTP, Web Push, Telegram | `alarms` | `cctv-module@notifications` |
| `telegram_bot` | Rozmowa z botem, przyciski pod alarmem, zaproszenia | `alarms`, `notifications` | `cctv-module@telegram_bot` |
| `reports` | Wyliczanie SLA, agregaty dzienne, retencja surowych logów, CSV i wydruk/PDF | Jądro | `cctv-module@reports` |
| `operations` | Ekran stanu usług i gotowości kopii poza serwerem | Jądro | Nie; zewnętrzny watchdog jest osobnym programem |

```mermaid
flowchart TD
    S["Sondy w lokalizacjach"] -->|"HTTPS: zadania i wyniki"| K["Jądro: tożsamość, dane, komendy"]
    K --> E["Trwałe zdarzenia"]
    E --> A["Moduł alarmów"]
    A -->|"Zdarzenia awarii i powrotu"| N["Moduł powiadomień"]
    K --> R["Moduł raportów"]
    K --> P["Powłoka panelu i ekrany modułów"]
    W["Nadzorca poza serwerem i siecią"] -->|"Gotowość usług"| K
```

Procesy modułów korzystają z jednej bazy PostgreSQL, ale mają osobne pętle i
transakcje. Ciężki raport nie zatrzymuje pętli wysyłki. Awaria jednego workera
nie wyłącza odbioru wyników przez API. To modułowy system z osobnymi workerami,
a nie izolacja wszystkich rozszerzeń w kontenerach: błędny kod aktywnego routera
może nadal uszkodzić dany endpoint API. Moduły są zaufanym kodem administratora,
nie wtyczkami pobieranymi od dowolnych użytkowników.

## Stabilne interfejsy

1. API sond: `/api/v2/enrollment/*` (parowanie) i `/api/v2/probes/*` (praca), tylko przez bramę NGINX.
2. Manifest `Module` w `app/kernel/contracts.py`, z `kernel_api=1`.
3. Zdarzenie: `id`, `topic`, `subject_id`, `occurred_at`, `payload` (JSON).
4. Modele jądra i jawne usługi: `app.kernel.*`.
5. SDK ekranów: `register(sdk)` i `sdk.page(...)`, opisane w `MODULY.md`.

| Temat zdarzenia | Producent | Istotne pola |
| --- | --- | --- |
| `device.observed.v1` | Jądro | device_id, location_id, probe_id, outcome, tested_at |
| `recorder.observed.v1` | Jądro | recorder_id, location_id |
| `inventory.archived.v1` | Jądro | kind, id, at |
| `maintenance.cancelled.v1` | Jądro | device_id |
| `alarm.opened.v1` | Alarmy | incident_id, klient, lokalizacja, urządzenie, opis, początek, path |
| `alarm.closed.v1` | Alarmy | Jak wyżej + closed_at i closed_kind |
| `alarm.reminder.v1` | Alarmy | Jak wyżej + reminder_number, escalated |
| `alarm.resumed.v1` | Alarmy | incident_id |
| `notification.test.v1` | Powiadomienia | target_id, actor |
| `notification.replay.v1` | Powiadomienia | Kontekst nierozwiązanej awarii + target_id |

Identyfikatory UUID w payloadach mają postać tekstową; daty są ISO 8601 z UTC.
Pełny, aktualny kształt zdarzeń alarmów definiuje `alarms/service.py:snapshot`.
Zdarzenia nigdy nie zawierają poświadczeń kamer, pełnych URL RTSP ani obrazu.
`publish()` dodatkowo odrzuca znane nazwy pól sekretów; autor modułu odpowiada
za znaczenie pozostałych pól i nie może obchodzić tej ochrony.

Zmiana zgodna wstecz może dodać opcjonalne pole. Zmiana znaczenia lub usunięcie
wymaganego pola wymaga nowego tematu `.v2` i okresu obsługi obu wersji.

## Dostarczanie zdarzeń i awarie

Handler otrzymuje `(db, event, context)`. Zmienia własne tabele w przekazanej
transakcji; nie wykonuje `commit()` i nie łączy się wtedy z zewnętrznymi usługami.
Runtime zapisuje potwierdzenie `(module_id, event_id)` razem ze zmianami handlera.
Gdy handler zgłosi wyjątek, cała jego paczka zdarzeń zostaje cofnięta i może zostać
ponowiona. Inne moduły pracują dalej. Powtarzający się błąd blokuje kolejkę tego
modułu i powoduje błąd gotowości — wymaga naprawy, nie jest pomijany po cichu.

Potwierdzenia są per zdarzenie, a nie tylko „ostatni numer”. Transakcja o niższym
numerze może zakończyć się później bez zgubienia zdarzenia. Zdarzenia i
potwierdzenia nie mają automatycznej retencji; należy obserwować rozmiar bazy.
Retencja nie może usuwać danych potrzebnych wyłączonemu modułowi bez jawnej polityki.

Wysyłka do świata odbywa się z osobnej kolejki modułu powiadomień. Każda pozycja
ma własną dzierżawę, próby i zatwierdzenie. Możliwy jest duplikat, jeśli dostawca
przyjął wiadomość, a proces przerwał pracę przed zapisaniem sukcesu. SMTP i Web Push
nie zapewniają dokładnie jednokrotnego doręczenia. Stan „przyjęto przez usługę”
nie oznacza, że operator przeczytał wiadomość.

Uruchamiaj **dokładnie jeden worker danego modułu**. Zdarzenia i wysyłki
mają ochronę transakcyjną, lecz harmonogram zadań okresowych nie jest klastrowym
koordynatorem. Nie uruchamiaj kilku kopii `alarms` ani `reports`.

## Jak dokładać funkcje

Nowa funkcja dodaje katalog `app/modules/nazwa/`, własne modele i migracje,
router API, ewentualny handler/worker i ekran. Po przeglądzie migracji dopisujesz
nazwę do `ENABLED_MODULES` i restartujesz API oraz odpowiedni worker.
Nie ma wspólnego bundlera frontendu: przeglądarka ładuje osobny moduł ES.
Dokładna procedura i gotowy generator: `MODULY.md`.

Nie obiecujemy zmiany każdej funkcji bez zmiany jądra. Nowy protokół sond,
reguła uwierzytelniania, nowy rodzaj komendy lub własność wspólnego urządzenia
mogą wymagać rozszerzenia kontraktu jądra. PDF, integracja SMS, moduł wizyt
serwisowych czy kolejna analiza zdarzeń powinny mieścić się w rozszerzeniach.

Wyłączenie modułu nie kasuje jego tabel. Wyłączenie raportów zatrzymuje również
retencję surowych pomiarów — baza będzie rosnąć. Powiadomienia wymagają alarmów;
niepoprawne zależności są odrzucane przy starcie. Rdzeń działa przy
`ENABLED_MODULES=` i nadal obsługuje sondy oraz API urządzeń.

Migracje jądra i wbudowanych funkcji są w `alembic/versions/` (obecnie do 0012). Nie zmieniaj wykonanych migracji.
Moduły dodane generatorem `scripts.new_module` mają własny katalog `migrations/` i osobną gałąź Alembic.
