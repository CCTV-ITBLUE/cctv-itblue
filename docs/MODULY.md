# Dodawanie modułu bez przebudowy jądra

Najpierw przeczytaj `JADRO_SYSTEMU.md`. Moduły to zaufany lokalny kod Pythona.
Jądro odkrywa je w `app/modules/`, a włącza wyłącznie nazwy z `ENABLED_MODULES`.
Wyłączony moduł nie jest importowany przy starcie API. Migrator ładuje wszystkie
zainstalowane moduły, także wyłączone, aby utrzymać pełny schemat danych.

## Gotowy szablon

W katalogu projektu, w kopii deweloperskiej:

```sh
.venv/bin/python -m scripts.new_module service_visits --title "Wizyty serwisowe"
```

Powstaje samodzielny przykład z działającą listą i dodawaniem wpisów:

- `models.py`: własna tabela `ext_service_visits_entries`;
- `api.py`: chronione `/api/v1/extensions/service_visits/entries`;
- `module.py`: manifest zgodny z kernel API 1;
- `static/index.js`: osobny ekran, ładowany przez powłokę panelu;
- `migrations/x_service_visits_0001.py`: osobna gałąź od migracji 0002;
- `README.md`: instrukcja modułu.

Generator odmawia nadpisania istniejącego katalogu. Przykład wpisów nie jest
pełnym systemem zleceń serwisowych — to uruchamialny szkielet do dalszej rozbudowy.
Test automatyczny generuje taki moduł w katalogu tymczasowym, sprawdza API i ekran
oraz potwierdza, że żaden plik jądra nie został zmieniony.

Przed uruchomieniem w bazie obejrzyj migrację i SQL:

```sh
.venv/bin/python -m scripts.migrate heads
.venv/bin/python -m scripts.migrate upgrade heads --sql > migracje-do-przegladu.sql
less migracje-do-przegladu.sql
# Po przeglądzie, na bazie deweloperskiej:
.venv/bin/python -m scripts.migrate upgrade heads
.venv/bin/python -m scripts.migrate check
```

Dopisz `service_visits` do istniejącej listy `ENABLED_MODULES`. Zrestartuj API.
Nie dopisuj importów ani warunków dla nowego modułu do jądra, `app/main.py`
lub wspólnego `app/static/app.js`. Nie zmieniaj historycznych migracji 0001/0002.
Przy wielu niezależnych gałęziach używaj `upgrade heads`, nie `upgrade head`.

## Manifest i proces

`Module` przyjmuje pola: `id`, `name`, `version`, `kernel_api`, `requires`,
`routers`, `handlers`, `jobs`, `dashboard`, `health`, `assets`, `ui_entry`,
`settings_type`. Wymagane moduły muszą być jawnie włączone; zależności cykliczne
lub nieobsługiwana wersja kernel API uniemożliwiają start.

`Job(name, interval_s, run, critical=True)` wywołuje `run(context)` w osobnym
procesie workera modułu. Funkcja zadania sama zarządza sesją i transakcją.
`context.sessions()` tworzy sesję bazy; `context.config()` daje konfigurację
konkretnego modułu. Własne ustawienia definiuj przez `BaseSettings` z odrębnym
prefiksem środowiska, np. `VISITS_`. Sekrety muszą być `SecretStr` i nie mogą
wchodzić do odpowiedzi API ani dziennika zdarzeń.

Dla modułu ze zdarzeniami lub zadaniami uruchom:

```sh
.venv/bin/python -m app.worker --module service_visits --once
sudo systemctl enable --now cctv-module@service_visits
```

Moduł bez zadań/handlerów nie wymaga workera. W produkcji działa jedna instancja
workera na moduł. Zmiana tylko plików JS wymaga odświeżenia strony; zmiana Pythona
wymaga restartu procesu, który go importuje. To rozszerzalność, nie instalowanie
kodu podczas trwającego żądania bez restartu.

## Własność danych i zdarzenia

Moduł posiada własne tabele, migracje i testy. Może odczytywać publiczne modele
jądra, ale nie zmienia jego statusów, haseł ani stanu tożsamości sond „przy okazji”.
Zmianę wspólnej konfiguracji wykonuj przez jawną usługę jądra lub jego API.

Handler `handler(db, event, context)` zapisuje własną projekcję i ewentualnie
nowe zdarzenie `publish(db, "nazwa.zdarzenie.v1", subject_id, payload)`.
Nie zatwierdza transakcji i nie wysyła wiadomości. Powinien być deterministyczny,
krótki i odporny na ponowienie. Zewnętrzne efekty wykonuj z własnej trwałej kolejki.

Nowe migracje modułu trafiają do jego `migrations/`; następną rewizję połącz
z poprzednią rewizją tego samego modułu. Unikaj konfliktów nazw tabel i rewizji.
Nie usuwaj katalogu rozszerzenia, którego migracje znajdują się w bazie. Wyłącz
je konfiguracją, pozostawiając kod migracji w dystrybucji.

## Interfejs panelu

Ekran eksportuje `register(sdk)` i rejestruje obiekt:

```javascript
sdk.page({
  id: 'service_visits', title: 'Wizyty serwisowe', order: 100,
  description: 'Zlecenia i historia wizyt.',
  async render(parts) { /* parts zawiera dalsze fragmenty adresu #/ */ },
  async action(name, id) { /* obsługa data-action */ },
  create() { /* opcjonalny przycisk Dodaj */ }
});
```

SDK udostępnia `api`, `navigate`, `refresh`, `saved`, `toast`, `modal`,
`formDialog`, `field`, `selectField`, `esc`, `fmt`, `pct`, `table`, `badge`,
`button`, `empty`, `stat`, `icon`, `$`, `hasPage`. `api` ustawia sesję/CSRF
oraz nie buforuje danych. Do HTML wstawiaj dane wyłącznie po `esc()`.
Nie zapisuj danych logowania w localStorage. Adres `/#/modul/id` pozwala
zachować wybrany obiekt przez logowanie. Dodanie modułu nie wymaga npm ani
przebudowy całego frontendu.

Własne style mogą być umieszczone w katalogu `static/` modułu i załadowane przez
jego ekran z tego samego pochodzenia. CSP nie dopuszcza skryptów inline ani
zewnętrznych skryptów. Nie osłabiaj CSP dla wygody nowego dodatku.

## Testy modułu

Testuj zachowanie, nie samą obecność plików: walidację, prawa dostępu, ponowienie
zdarzenia, błąd zewnętrznego dostawcy i migrację z poprzednich danych. Dla zmiany
w UI sprawdź telefon i wejście przez bezpośredni link. Korzystaj z izolowanej bazy
`APP_ENV=test` oraz fikcyjnych transportów powiadomień. Nie wysyłaj prób do klientów
z testów automatycznych.
