# Centrala na Ubuntu

Wzór instalacji. Nie był jeszcze wykonany na docelowym serwerze. Każdy etap wymaga zgody właściciela.
Przed wystawieniem czegokolwiek poza serwer wykonaj [listę zabezpieczeń](ZABEZPIECZENIA.md).

Wymagania: Ubuntu Server 24.04 LTS lub nowszy, Python 3.12–3.14, PostgreSQL **17 lub nowszy**. Dotychczasowa baza pochodzi
z wersji 17, a PostgreSQL 16 nie odczyta jej kopii. W Ubuntu 24.04 wersję 17 daje
[repozytorium PostgreSQL](https://www.postgresql.org/download/linux/ubuntu/).

## 1. Układ na dysku

| Miejsce | Zawartość | Właściciel |
| --- | --- | --- |
| `~/projekty/cctv-itblue` | Kopia robocza i testy | Twoje konto |
| `/opt/cctv-itblue/releases/WERSJA` | Wydania z własnym `.venv` | root, reszta tylko czyta |
| `/opt/cctv-itblue/current` | Dowiązanie do działającego wydania | root |
| `/etc/cctv-itblue.env`, `/etc/cctv-notifications.env` | Konfiguracja i sekrety | root:cctv, 640 |
| `/etc/itblue/` | Certyfikaty bramy i urząd sond | root, klucze 600 (klucz urzędu: root:cctv, 640) |
| `/var/backups/cctv-itblue` | Kopie bazy | cctv-backup, 700 |

```sh
sudo apt install python3-venv nginx rsync libglib2.0-0t64
sudo adduser --system --group --no-create-home cctv
sudo adduser --system --group --home /var/lib/cctv-backup cctv-backup
```

## 2. Baza

```sh
sudo -u postgres createuser --pwprompt cctv_user
sudo -u postgres createdb -O cctv_user cctv_itblue
```

Hasło ma mieć co najmniej 16 znaków. Nazwa `cctv_itblue` jest wymagana w trybie produkcyjnym.
PostgreSQL ma nasłuchiwać tylko na 127.0.0.1.

## 3. Wydanie

W kopii roboczej, na sprawdzonym commicie, z wersją z `app/releases.py`:

```sh
V=1.0.0
sudo install -d -m 755 /opt/cctv-itblue/releases/$V
git archive HEAD | sudo tar -x -C /opt/cctv-itblue/releases/$V
cd /opt/cctv-itblue/releases/$V
sudo python3 -m venv .venv
sudo .venv/bin/python -m pip install --require-hashes -r requirements.txt
sudo ln -sfn /opt/cctv-itblue/releases/$V /opt/cctv-itblue/current
```

## 4. Konfiguracja

```sh
cd /opt/cctv-itblue/current
sudo .venv/bin/python -m scripts.make_env --production --output /etc/cctv-itblue.env
sudo chown root:cctv /etc/cctv-itblue.env && sudo chmod 640 /etc/cctv-itblue.env
```

Program tworzy **nowy** klucz Fernet. Przy przenoszeniu istniejącej bazy trzeba użyć klucza, którym zaszyfrowano
hasła kamer. Właściciel wpisuje go sam. Kopię klucza trzymaj poza serwerem, osobno od kopii bazy.

Do obsługi sond dopisz w tym pliku komplet czterech ustawień:

```ini
PROBE_V2_CA_CERT=/etc/itblue/probe-ca/probe-client-ca.pem
PROBE_V2_CA_KEY=/etc/itblue/probe-ca/probe-client-ca.key
PROBE_V2_ENROLLMENT_URL=https://ADRES_PAROWANIA
PROBE_V2_GATEWAY_SECRET=LOSOWE_43_ZNAKI_BASE64URL
```

Centrala odmówi startu w produkcji, gdy ciasteczka nie wymagają HTTPS, brakuje `PUBLIC_BASE_URL`, baza jest na innym
komputerze, hasło bazy jest krótkie albo włączone jest wypisywanie SQL. Pozostałe ustawienia: `.env.example`.

## 5. Migracja i pierwsze konto

Najpierw zapisz SQL i pokaż właścicielowi. Przełącznik ochronny podaj tylko dla tego jednego polecenia.

```sh
sudo env CCTV_ENV_FILE=/etc/cctv-itblue.env ALLOW_PRODUCTION_MIGRATIONS=true .venv/bin/python -m scripts.migrate upgrade heads --sql > ~/migracje.sql
sudo env CCTV_ENV_FILE=/etc/cctv-itblue.env ALLOW_PRODUCTION_MIGRATIONS=true .venv/bin/python -m scripts.migrate upgrade heads
sudo env CCTV_ENV_FILE=/etc/cctv-itblue.env .venv/bin/python -m scripts.check_config --check-database
sudo env CCTV_ENV_FILE=/etc/cctv-itblue.env .venv/bin/python -m scripts.manage create-admin --username LOGIN
```

Polecenia `reset-password` i `disable-user` tego samego programu zmieniają hasło i wyłączają konto.
Reset kończy wszystkie sesje konta.

## 6. Brama NGINX

Urząd certyfikatów sond utwórz raz. Klucz zostaje na centrali, NGINX potrzebuje tylko pliku `.pem`.

```sh
umask 077
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -noenc -days 730 -sha256 -subj '/CN=ITBLUE Probe Client CA' -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign,cRLSign' -keyout probe-client-ca.key -out probe-client-ca.pem
```

- [Brama sond](../deploy/nginx-probe-v2.conf.example): osobne nazwy do parowania i pracy. Sekret bramy wpisz w pliku
  dołączanym jako `proxy_set_header X-ITBLUE-Probe-Gateway "SEKRET";` (root, 600).
- [Panel](../deploy/nginx-panel.conf.example): nazwa z `PUBLIC_BASE_URL`, tylko adres sieci administracyjnej.

W obu plikach zmień `listen` na konkretne adresy prywatne. Sprawdź `sudo nginx -t`.

## 7. Usługi

```sh
sudo cp deploy/cctv-api.service deploy/cctv-module@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cctv-api cctv-module@alarms cctv-module@notifications cctv-module@reports
curl http://127.0.0.1:8000/health/live
```

API słucha tylko na 127.0.0.1:8000 i działa w jednym procesie. Uruchamiaj po jednym workerze modułu.
Potem włącz [kopię](NADZOR_I_KOPIE.md) i [powiadomienia](POWIADOMIENIA.md), a na końcu sprawdź **Stan systemu**.

## Aktualizacja i powrót

1. Sprawdź testy, zmiany i migracje. Uruchom `sudo systemctl start cctv-backup` i potwierdź udaną próbę odtworzenia.
2. Przygotuj nowe wydanie jak w kroku 3, jeszcze bez przełączania `current`.
3. Przełącz `current` i zrestartuj usługi. Migrację wykonuj tylko po zgodzie na pokazany SQL.
4. Sprawdź `/health`, **Stan systemu**, świeży pomiar, podgląd i powiadomienie.
5. Zapisz w `app/deployments.json` wydania czas wdrożenia, np. `{"1.0.0": "2026-12-20T18:00:00Z"}`.

Bez zmiany schematu powrót polega na przestawieniu `current` na poprzednie wydanie i restarcie. Po migracji potrzebna
jest kopia bazy i osobny plan. Nie używaj `alembic downgrade`, bo może usunąć tabele.

## Przeniesienie danych z innej centrali

Dopiero po odbiorze serwera i osobnej zgodzie. Tylko jedna centrala może obsługiwać daną sondę i wysyłać alarmy.

1. Zatrzymaj starą centralę i wykonaj końcową kopię.
2. Odtwórz ją do pustej bazy: `pg_restore --no-owner --no-acl --exit-on-error`.
3. Użyj dotychczasowego klucza Fernet. Usuń konta próbne.
4. Sondy sparuj z nową centralą, bo zmienia się adres i urząd certyfikatów.
5. Sprawdź wersję schematu, liczbę kamer, świeże pomiary, podgląd i odbiór alarmu. Telefony mogą wymagać ponownego
   włączenia powiadomień, bo zmienia się adres panelu.
