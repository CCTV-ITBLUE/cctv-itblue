# Kopie i nadzór

Panel **Stan systemu** pokazuje pracę usług, ostatnie błędy i wiek kopii. `/health` zwraca 503, gdy nie działa krytyczny
worker, kanał powiadomień albo wymagana kopia. `/health/live` bada tylko API i bazę.

## Codzienna kopia bazy

Program `scripts.backup` wykonuje `pg_dump`, odtwarza kopię w tymczasowym serwerze PostgreSQL, porównuje wersję schematu
i liczbę wierszy oraz sprawdza, czy hasła kamer pasują do klucza Fernet. Dopiero wtedy zapisuje sukces.
Zostaje 30 dni kopii, zawsze co najmniej 7 ostatnich.

```sh
sudo install -d -m 700 -o cctv-backup -g cctv-backup /var/backups/cctv-itblue
sudo cp deploy/cctv-backup.service deploy/cctv-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start cctv-backup
sudo journalctl -u cctv-backup -n 30 --no-pager
sudo systemctl enable --now cctv-backup.timer
```

Kopia startuje o 02:15 UTC. Gdy się nie uda albo przez 36 h nie ma nowej, odbiorcy wszystkich lokalizacji dostają
wiadomość na telefon, powtarzaną co dobę, i drugą po naprawie.

## Kopia poza serwerem

Kopia na tym samym dysku nie chroni przed jego awarią, kradzieżą ani pożarem. W `/etc/cctv-backup.env`
([wzór](../deploy/backup.env.example), root, 600) ustaw `CCTV_BACKUP_OFFSITE=konto@host:/katalog/`.
Użytkownik `cctv-backup` potrzebuje własnego klucza SSH w `/var/lib/cctv-backup/.ssh` i sprawdzonego wpisu `known_hosts`.

- Program wysyła plik przez SSH, ale go **nie szyfruje**. Magazyn musi szyfrować dane w spoczynku.
- Konto na magazynie nie powinno móc kasować starych kopii. Retencję ustaw po stronie magazynu.
- Hasła kamer są w kopii zaszyfrowane. Bez klucza Fernet ich nie odzyskasz, więc trzymaj go osobno.
- `OPS_REQUIRE_OFFSITE=false` wyłącza ten wymóg na czas instalacji. Przed odbiorem usuń to ustawienie.

Oddzielnie zabezpiecz `/etc/cctv-itblue.env`, `/etc/cctv-notifications.env` i `/etc/itblue/`.

## Odtworzenie

Na oddzielnym serwerze: pusta baza `cctv_itblue`, potem
`pg_restore --no-owner --no-acl --exit-on-error --dbname=ADRES KOPIA.dump` i `scripts.check_config --check-database`.
Uruchom centralę z właściwym kluczem Fernet, ale bez konfiguracji powiadomień, żeby nie wysłać wiadomości do klientów.
Odtworzenie na produkcji wymaga przerwy, zatrzymania usług i zgody właściciela.

## Nadzorca poza serwerem i jego łączem

`python -m scripts.watchdog` to niezależny program standardowej biblioteki
Python, uruchamiany na innym komputerze/VPS, najlepiej w innej sieci i z osobnym
kanałem SMTP. Sprawdza HTTPS `/health` co 30 s. Dwa kolejne niepowodzenia
wywołują e-mail; powtarza go co godzinę, a po powrocie wysyła osobny komunikat.
Stan jest zachowany na dysku. Błąd wysyłki nie jest oznaczany jako doręczenie.

Na **oddzielnym hoście Ubuntu** skopiuj katalog `scripts` i jednostkę watchdog
(zalecana jest pełna zgodna paczka kodu):

```sh
sudo adduser --system --group --home /var/lib/cctv-watchdog cctv-watchdog
sudo install -o cctv-watchdog -g cctv-watchdog -m 600 deploy/watchdog.ini.example /etc/cctv-watchdog.ini
sudoedit /etc/cctv-watchdog.ini
sudo cp deploy/cctv-watchdog.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cctv-watchdog
```

Uzupełnij adres centrali i dane **osobnego** SMTP. Plik pozostaje prywatny,
właściciel `cctv-watchdog`, prawa 600. Kod ma znajdować się pod `/opt/cctv-itblue/current`.
Host nadzorcy musi widzieć centralę przez publiczny HTTPS lub odpowiedni VPN.
Nie uruchamiaj tej usługi na tym samym serwerze, którego utratę ma wykrywać.

Sprawdź realnym testem: zatrzymanie modułu alarmów, modułu powiadomień,
nieudany backup, następnie wyłączenie całej centrali oraz odtworzenie działania.
Watchdog też wymaga nadzoru operacyjnego: brak własnego zasilania/Internetu
uniemożliwi mu wysyłkę. Nie jest to gwarantowana usługa zewnętrznego dostawcy.
