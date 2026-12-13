# IT-BLUE CCTV

Monitoring kamer w wielu lokalizacjach. Centrala działa na serwerze Ubuntu, a sondy (Raspberry Pi) w sieciach
klientów. Sonda bada kamery lokalnie i sama łączy się z centralą przez HTTPS z własnym certyfikatem.
Na routerach klientów nie otwiera się portów.

| Katalog | Zawartość |
| --- | --- |
| `app/kernel/` | Logowanie, sondy, kamery, rejestratory, wyniki, zdarzenia, podgląd |
| `app/modules/` | Ekrany panelu, alarmy, powiadomienia, raporty, stan systemu |
| `agent/` | Program sondy i jej ekran |
| `alembic/` | Migracje bazy |
| `deploy/` | Wzory usług systemd, bramy NGINX, kopii i nadzorcy |
| `scripts/` | Konfiguracja, migracje, konta, kopia, paczka sondy |
| `tests/` | Testy automatyczne |

## Dokumenty

| Potrzebujesz | Dokument |
| --- | --- |
| Zacząć pracę, sprawdzić stan i braki | [STAN](docs/STAN.md) |
| Zainstalować lub zaktualizować centralę | [SERWER](docs/SERWER.md) |
| Sprawdzić zabezpieczenia przed uruchomieniem | [ZABEZPIECZENIA](docs/ZABEZPIECZENIA.md) |
| Dodać lub obsłużyć sondę | [SONDA](docs/SONDA.md), [ekran sondy](docs/EKRAN_SONDY.md) |
| Codzienna obsługa: progi alarmów, serwis, rejestratory | [EKSPLOATACJA](docs/EKSPLOATACJA.md) |
| Powiadomienia na telefon i e-mail | [POWIADOMIENIA](docs/POWIADOMIENIA.md) |
| Kopie i niezależny nadzór | [NADZOR_I_KOPIE](docs/NADZOR_I_KOPIE.md) |
| Zmieniać kod | [JADRO_SYSTEMU](docs/JADRO_SYSTEMU.md), [MODULY](docs/MODULY.md), [PANEL_GUI](docs/PANEL_GUI.md) |

## Testy

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dev.txt
.venv/bin/python -m ruff check .
.venv/bin/python -m pytest
```

Testy używają bazy SQLite w pamięci i nie potrzebują PostgreSQL ani pliku `.env`.

Obecnie wszyscy operatorzy mają te same prawa. Nie ma drugiego składnika logowania, zdalnych aktualizacji sond ani SMS.
