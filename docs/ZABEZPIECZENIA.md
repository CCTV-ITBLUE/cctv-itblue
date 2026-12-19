# Zabezpieczenia serwera

Plan przed uruchomieniem produkcji. Publiczny adres IP służy tylko do zestawienia tunelu. Zabezpieczenia zmniejszają
ryzyko, ale nie dają gwarancji odporności na każdy atak.

## Kto ma dostęp do czego

| Skąd | Dozwolone | Uwagi |
| --- | --- | --- |
| Internet | Jeden port UDP (WireGuard) | Żadnych portów TCP na routerze, „DMZ host” wyłączony. Sprawdzić też IPv6. |
| Sonda w tunelu | Adres bramy, TCP 443 | Osobny klucz, adres i certyfikat dla każdej sondy. Bez panelu, SSH, bazy i innych sond. |
| Operator | Panel, TCP 443, sieć prywatna | Zatwierdzone urządzenia i drugi składnik logowania u dostawcy tej sieci. |
| Administrator | SSH, sieć prywatna | Klucze, bez hasła i bez logowania na root. Dostęp awaryjny przy serwerze. |
| Panel: Administrator | Wszystkie lokalizacje i ustawienia | Konta, sondy, instalacja, powiadomienia, dziennik. Co najmniej jeden zawsze zostaje. |
| Panel: Użytkownik | Tylko lokalizacje wybrane przez administratora | Podgląd, raporty, przyjęcie alarmu, test kamery. Każdy inny adres: odmowa i wpis `access.denied` w Dzienniku. |
| Sam serwer | API 127.0.0.1:8000, PostgreSQL 127.0.0.1:5432 | Nigdy na zewnątrz. |

## Lista przed uruchomieniem

**System**

- [ ] Zapora: domyślnie odmowa wejścia i przekazywania pakietów, reguły także dla IPv6, sprawdzone po restarcie.
- [ ] Automatyczne poprawki bezpieczeństwa i plan restartów. Zbędne usługi usunięte, AppArmor aktywny.
- [ ] SSH tylko z sieci prywatnej. Druga sesja i konsola sprawdzone przed zmianą ustawień.
- [ ] Dysk z danymi zaszyfrowany albo świadoma decyzja właściciela, że nie będzie.
- [ ] UPS dla serwera, urządzenia operatora i przełącznika. Bezpieczne zamknięcie i powrót usług sprawdzone.

**Sieć**

- [ ] WireGuard bez przekazywania ruchu do innych sieci i między sondami.
- [ ] Sonda może używać wychodzącego UDP także z łącza LTE.
- [ ] Serwer oddzielony od sieci biurowej. Jeśli router tego nie umie, ograniczenia na samym Ubuntu.
- [ ] Odpowiedź Netii w sprawie ochrony przed DDoS. Zapora nie odzyska zapchanego łącza.

**Aplikacja**

- [ ] `APP_ENV=production`, prywatny adres HTTPS w `PUBLIC_BASE_URL`.
- [ ] Brama i panel na osobnych adresach. Próba wejścia na panel z adresu sondy kończy się odmową.
- [ ] Klucz urzędu sond, klucz Fernet i sekret bramy czytelne tylko dla właściwej usługi, z kopią poza serwerem.
- [ ] Brak kont próbnych.
- [ ] Seria błędnych haseł daje wiadomość na telefon i wpis w dzienniku.
- [ ] Limity żądań w NGINX dobrane po pomiarze, tak aby nie odcinały zaległych wyników i podglądu.
- [ ] Logi NGINX bez sekretów i bez treści podglądu.

**Kopia i nadzór**

- [ ] Codzienna kopia odtwarza się próbnie, a kopia poza serwerem jest zaszyfrowana i chroniona przed skasowaniem.
- [ ] Pełne odtworzenie wykonane z kopii zewnętrznej razem z kluczem Fernet.
- [ ] Nadzorca poza siecią serwera wysyła alarm po wyłączeniu całej centrali.

**Sonda testowa z obcej sieci**

- [ ] Parowanie, pomiar, podgląd, alarm i powrót na zablokowanym telefonie.
- [ ] Po przerwie w łączności wyniki dochodzą z pierwotnym czasem i bez duplikatów.
- [ ] Bez certyfikatu i po usunięciu sondy brama odmawia dostępu.

## Parowanie i certyfikaty

Kanał parowania obsługuje też usunięcie sondy i wygasły certyfikat, dlatego pozostaje dostępny wewnątrz tunelu, a nie
w internecie. Przed dodaniem sondy porównaj jej kod. Adres MAC ani IP nie jest dowodem tożsamości. Certyfikat sondy
trwa 90 dni i odnawia się sam w ostatnich 30. Zapisz w kalendarzu końce certyfikatów serwera i urzędów.

## Po utracie sondy

1. Usuń sondę w panelu i wyłącz jej klucz WireGuard.
2. Zmień hasła kamer tej lokalizacji.
3. Sprawdź dziennik i alarmy od chwili utraty.
