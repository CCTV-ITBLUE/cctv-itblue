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
| `/etc/itblue/` | Certyfikaty bramy i urząd sond | Tworzy `prepare-gateway.sh` |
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

Certyfikaty, sekret bramy i cztery ustawienia `PROBE_V2_*` przygotowuje jeden skrypt. Niczego nie nadpisuje
i nie wypisuje sekretu. Podaj dwie różne nazwy, np. `parowanie.itblue.internal` i `sondy.itblue.internal`.

```sh
sudo bash deploy/prepare-gateway.sh NAZWA_PAROWANIA NAZWA_PRACY
```

Zapisz w kalendarzu datę końca certyfikatu, którą pokaże skrypt.

Centrala odmówi startu w produkcji, gdy ciasteczka nie wymagają HTTPS, brakuje `PUBLIC_BASE_URL`, baza jest na innym
komputerze, hasło bazy jest krótkie albo włączone jest wypisywanie SQL. Pozostałe ustawienia: `.env.example`.

## 5. Migracja i pierwsze konto

Najpierw zapisz SQL i pokaż właścicielowi. Przełącznik ochronny podaj tylko dla tego jednego polecenia.

```sh
as_cctv() { sudo -u cctv env CCTV_ENV_FILE=/etc/cctv-itblue.env PYTHONDONTWRITEBYTECODE=1 "$@"; }
as_cctv ALLOW_PRODUCTION_MIGRATIONS=true .venv/bin/python -m scripts.migrate upgrade heads --sql > ~/migracje.sql
as_cctv ALLOW_PRODUCTION_MIGRATIONS=true .venv/bin/python -m scripts.migrate upgrade heads
as_cctv .venv/bin/python -m scripts.check_config --check-database
as_cctv .venv/bin/python -m scripts.manage create-admin --username LOGIN
```

`check_config` uruchamiaj zawsze jako `cctv`, bo sprawdza też, czy usługa odczyta klucz urzędu sond.
Polecenia `reset-password` i `disable-user` tego samego programu zmieniają hasło i wyłączają konto.
Reset kończy wszystkie sesje konta.

## 6. Sieć i NGINX

Serwer ma publiczny adres, dlatego brama i panel słuchają tylko na adresach prywatnych.

| Ruch | Droga |
| --- | --- |
| Sonda | WireGuard `wg0` → NGINX 10.66.0.1:443 → 127.0.0.1:8000 |
| Operator | Tailscale HTTPS → NGINX 127.0.0.1:8080 → 127.0.0.1:8000 |
| Internet | Tylko SSH i port UDP WireGuard |

Tailscale domyślnie omija zaporę serwera. Uruchom je z `--netfilter-mode=off`, żeby decydowały reguły ufw.
Regułę SSH dodaj przed `ufw enable`, inaczej odetniesz sobie dostęp. Reguły wiążą port z interfejsem. Nie używaj ogólnego `ufw allow 443`, bo otworzyłoby panel sondom i internetowi.

```sh
sudo ufw default deny incoming
sudo ufw default deny routed
sudo ufw allow PORT_SSH/tcp
sudo ufw allow 51820/udp
sudo ufw enable
sudo ufw allow in on wg0 to 10.66.0.1 port 443 proto tcp
sudo ufw allow in on tailscale0 to any port 443 proto tcp
sudo install -d /etc/systemd/system/nginx.service.d
sudo install -m 644 deploy/nginx-itblue.conf /etc/systemd/system/nginx.service.d/itblue.conf
sudo tailscale serve --bg --https=443 http://127.0.0.1:8080
```

Wzory [bramy sond](../deploy/nginx-probe-v2.conf.example) i [panelu](../deploy/nginx-panel.conf.example) skopiuj do
`/etc/nginx/conf.d/` i wpisz własne nazwy. Usuń stronę domyślną NGINX, sprawdź `sudo nginx -t`.
Każda sonda dostaje w `wg0` osobny `[Peer]` z jednym adresem `/32`. Przekazywanie pakietów pozostaje wyłączone.

Po konfiguracji zrestartuj serwer i sprawdź, że NGINX, panel i brama wstają same, a z adresu sondy panel jest
niedostępny.

## 7. Usługi

```sh
sudo cp deploy/cctv-api.service deploy/cctv-module@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cctv-api cctv-module@alarms cctv-module@notifications cctv-module@reports cctv-module@telegram_bot
curl http://127.0.0.1:8000/health/live
```

API słucha tylko na 127.0.0.1:8000 i działa w jednym procesie. Uruchamiaj po jednym workerze modułu.
Potem włącz [kopię](NADZOR_I_KOPIE.md) i [powiadomienia](POWIADOMIENIA.md), a na końcu sprawdź **Stan systemu**.

## Aktualizacja i powrót

1. Sprawdź testy, zmiany i migracje. Uruchom `sudo systemctl start cctv-backup` i potwierdź udaną próbę odtworzenia.
2. Przygotuj nowe wydanie jak w kroku 3, jeszcze bez przełączania `current`.
3. Migrację wykonaj z katalogu nowego wydania, przed przełączeniem, tylko po zgodzie na pokazany SQL.
   Potem przełącz `current` i zrestartuj API oraz wszystkie workery.
4. Sprawdź `/health`, **Stan systemu**, świeży pomiar, podgląd i powiadomienie.
5. Zapisz w `app/deployments.json` wydania czas wdrożenia, np. `{"1.0.0": "2026-12-20T18:00:00Z"}`.

Bez zmiany schematu powrót polega na przestawieniu `current` na poprzednie wydanie i restarcie. Po migracji potrzebna
jest kopia bazy i osobny plan. Nie używaj `alembic downgrade`, bo może usunąć tabele.

Nowy moduł włączaj dopiero po przełączeniu `current`. Przy powrocie do wydania, które go nie zna, najpierw wyłącz
jego usługę i usuń go z `ENABLED_MODULES`. Inaczej nie uruchomi się ani API, ani żaden worker. Przykład dla bota
(powrót do 1.1.0): `sudo systemctl disable --now cctv-module@telegram_bot`, potem wpis w `/etc/cctv-itblue.env`,
przestawienie `current` i restart.

Powrót z 1.6.0 do 1.5.0 nie wymaga zmian w bazie. Najpierw cofnij sondy do agenta 1.3.0: centrala 1.5.0 nie przyjmie
podglądu nowego ekranu.

Powrót z 1.5.0 do 1.4.0 nie wymaga zmian w bazie. Starsza wersja nie zna dodatkowych lokalizacji sondy, więc przestaje je
sprawdzać. Przed powrotem odznacz je w panelu (Sondy → Więcej → Lokalizacje sondy).
`scripts.check_config --check-database` z wersji 1.4.0 zgłosi wtedy `MIGRATIONS_REQUIRED`, a `scripts.migrate` nie rozpozna
wersji 0015. To oczekiwane. Nie uruchamiaj migracji ze starszego wydania.

Powrót z 1.4.0 do 1.3.0: starsza wersja nie odczyta listy awarii, jeśli jest na niej alarm rejestratora. Zatrzymaj
usługi i **po zgodzie właściciela** wykonaj z katalogu najnowszego wydania `python -m alembic downgrade 0013`. To usuwa alarmy
rejestratorów z historii i ustawienia kanałów. Bez takich alarmów wystarczy przełączyć `current`.
Sondy z agentem 1.2.0 cofnij wtedy do 1.1.0, bo centrala 1.3.0 odrzuca ich odczyty rejestratora. Przy wgrywaniu kolejność
jest odwrotna: najpierw centrala, potem sondy.

Powrót z 1.3.0 do 1.2.0 nie wymaga zmian w bazie. Starsza wersja nie zna jednak ustawień z panelu, więc bot i poczta
zamilkną, dopóki ich dane nie trafią do `/etc/cctv-notifications.env`. Push działa dalej.

## Przeniesienie danych z innej centrali

Dopiero po odbiorze serwera i osobnej zgodzie. Tylko jedna centrala może obsługiwać daną sondę i wysyłać alarmy.

1. Zatrzymaj starą centralę i wykonaj końcową kopię.
2. Odtwórz ją do pustej bazy: `pg_restore --no-owner --no-acl --exit-on-error --role=cctv_user`.
3. Użyj dotychczasowego klucza Fernet. Usuń konta próbne.
4. Sondy sparuj z nową centralą, bo zmienia się adres i urząd certyfikatów.
5. Sprawdź wersję schematu, liczbę kamer, świeże pomiary, podgląd i odbiór alarmu. Telefony mogą wymagać ponownego
   włączenia powiadomień, bo zmienia się adres panelu.
