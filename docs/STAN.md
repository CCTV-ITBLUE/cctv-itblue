# Stan projektu

Wersja startowa 1.0.0, 13.12.2026.

To repozytorium nie zawiera informacji o konkretnej instalacji. Adresów, nazw kont, danych o łączu i stanu zabezpieczeń
nie zapisuj w nim. Przechowuj je w prywatnych notatkach poza Git.

## Dwa miejsca pracy

- **Produkcja** działa na serwerze Ubuntu. Trafiają tam poprawki i sprawdzone wydania.
- **Rozwój i próby** odbywają się na osobnym komputerze.
- Na serwerze kod roboczy jest w `~/projekty/cctv-itblue`, a działająca wersja w `/opt/cctv-itblue`. Nie mieszaj ich.

## Stan wersji 1.0.0

Testy automatyczne przechodzą na Windows z Pythonem 3.14. Przed użyciem na Ubuntu uruchom je na docelowym systemie
i sprawdź działanie z prawdziwą sondą. Pliki w `deploy/` są wzorami do dostosowania.

## Do zrobienia na serwerze, po kolei

1. Sprawdzić wersje systemu, Pythona i PostgreSQL. Uruchomić testy w kopii roboczej.
2. Zlecić niezależną recenzję bezpieczeństwa.
3. Zainstalować centralę według [SERWER.md](SERWER.md), najpierw z pustą bazą.
4. Wykonać listę z [ZABEZPIECZENIA.md](ZABEZPIECZENIA.md).
5. Uruchomić kopię, szyfrowany magazyn poza serwerem i próbę odtworzenia.
6. Podłączyć jedną sondę testową, potem ustalić z właścicielem przeniesienie danych i przełączenie sond.
7. Przygotować prosty program aktualizacji i powrotu do poprzedniego wydania.

## Zasady wdrożenia

- Panel, baza i brama sond są dostępne tylko w sieci prywatnej.
- Nowe funkcje powstają poza produkcją. Wdrożenie zawsze za osobną zgodą właściciela.

## Pierwsze polecenie dla Claude Code na serwerze

> Przeczytaj CLAUDE.md i docs/STAN.md. Sprawdź wersje systemu, Pythona i PostgreSQL, uruchom testy w kopii roboczej
> i przedstaw plan instalacji. Niczego jeszcze nie instaluj ani nie uruchamiaj w systemie.
