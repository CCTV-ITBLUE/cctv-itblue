"""Rejestr wydań centrali: jedyne źródło numeru wersji i historii zmian.

Nowe wydanie dopisz na początku RELEASES. Czas wdrożenia dopisz po pozytywnej kontroli
do app/deployments.json, w ISO 8601 UTC, np. "2026-01-31T12:30:00Z". Plik jest czytany
przy każdym otwarciu historii, więc nie wymaga restartu. Starsze wydania mają czas
w polu deployed_at. Bez potwierdzonego czasu nie wpisuj niczego.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DEPLOYMENTS = Path(__file__).with_name("deployments.json")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Release:
    version: str
    changes: tuple[str, ...]
    deployed_at: str | None = None


# Najnowsze wydanie jest zawsze pierwsze.
RELEASES = (
    Release(
        version="1.21.0",
        changes=(
            "Nowa zakładka „Testy” w każdej lokalizacji: co jest sprawdzane przy każdej kamerze, "
            "jak często i jaki był ostatni wynik (ping, port, hasło, obraz).",
            "Testy są w trzech grupach: podstawowe (ping, port strumienia, szybkie wykrywanie "
            "awarii), zaawansowane (logowanie, pobranie klatki) i perymetryczne obrazu (zakrycie, "
            "obrót, zamrożenie, rozmazanie). Włączasz całą grupę albo pojedyncze testy.",
            "Ustawienia testów są na sondzie i obowiązują jej kamery; przy kamerze możesz wybrać "
            "inaczej („jak sonda”, włączone, wyłączone). Obraz sprawdzany bez przerwy albo co "
            "wybrany czas zastępuje dawne pilnowanie i obchód.",
            "Próba sabotażu: przez 10 minut sonda ogląda kamerę bez przerwy, wynik widać na żywo, "
            "a powiadomienie dostaje tylko osoba, która zaczęła próbę. Nie powstaje alarm "
            "i próba nie liczy się do SLA.",
        ),
    ),
    Release(
        version="1.20.0",
        changes=(
            "Pierwsza pozycja menu nazywa się teraz „Start” (wcześniej „Teraz”).",
            "Na stronie Lokalizacje, pod listą miejsc, są sondy: stan każdej w jednym wierszu. "
            "Administrator otwiera stąd kartę sondy.",
            "Uporządkowana karta sondy: na górze tylko to, co wymaga uwagi, cztery kafle, "
            "zakładki Stan, Kamery i rejestratory, Ekran sondy, Historia, a przyciski "
            "w grupach Sprawdź, Zarządzaj i osobno te, których nie da się cofnąć.",
        ),
    ),
    Release(
        version="1.19.0",
        changes=(
            "Nowa strona „Obciążenie” (Ustawienia → Centrala): na żywo serwer centrali i każda "
            "sonda, z podziałem na to, co zajmuje procesor (testy, pilnowanie obrazu, podgląd, "
            "miniatury, baza danych, panel i inne). Historia z próbką co minutę z 7 dni.",
            "Alarmy z obciążenia: procesor ponad 85% przez 10 minut, brak pamięci lub miejsca, "
            "sonda ponad 75 °C przez 10 minut, zrywające się strumienie. Wymaga sondy 1.9.0.",
        ),
    ),
    Release(
        version="1.18.0",
        changes=(
            "Zdjęcia z kamer w kaflach lokalizacji i na kartach alarmów na ekranie Teraz, "
            "odświeżane co 3 minuty, gdy ktoś patrzy, i przyciskiem „Odśwież obraz”.",
            "Zdjęcia są tylko w pamięci centrali przez kilka minut, bez zapisu w bazie i kopiach; "
            "widzą je tylko osoby z dostępem do lokalizacji. Wymaga sondy 1.8.0.",
        ),
    ),
    Release(
        version="1.17.2",
        changes=(
            "Nowy ekran lokalizacji: alarmy tej lokalizacji na górze z przyciskiem „Przyjmuję”, "
            "kamery jako kafle ze stanem zwykłymi słowami i filtrem „Z problemem”.",
            "Zakładki lokalizacji w jednym rzędzie zamiast w kolumnie.",
        ),
    ),
    Release(
        version="1.17.1",
        changes=(
            "Nowy ekran Teraz: na górze jedno zdanie o stanie, a każdy alarm ma własną kartę "
            "z radą, co zrobić, i przyciskiem „Przyjmuję, zajmę się tym”. Widać, kto przyjął "
            "alarm i o której.",
            "Lokalizacje na ekranie Teraz jako kafle z paskiem stanu każdej kamery.",
        ),
    ),
    Release(
        version="1.17.0",
        changes=(
            "Pilnowanie obrazu (z sondą 1.7.0): alarm, gdy ktoś zakryje lub oślepi kamerę "
            "(w trybie ochrony po około 10 sekundach), obróci ją, gdy obraz zamarznie "
            "albo wyraźnie się rozmaże. Tryb każdej kamery w oknie „Obraz”.",
            "Zasoby sondy: obciążenie procesora, pamięci i temperatura co 5 minut oraz ile "
            "kamer można jeszcze dodać, żeby sonda pracowała stabilnie.",
            "Naprawa w sondzie: wyniki „brak obrazu” i „niejasna odpowiedź” znów docierają do "
            "centrali (od sondy 1.5 były gubione).",
        ),
    ),
    Release(
        version="1.16.0",
        changes=(
            "Próbny alarm: w Ustawieniach lokalizacji przycisk wysyła alarm „PRÓBA ALARMU” tą "
            "samą drogą co prawdziwy i trwa 10 minut.",
            "Przy każdym incydencie tabela: komu poszło powiadomienie, którym kanałem, po ilu "
            "sekundach, a jeśli nie poszło, to dlaczego.",
            "Kanał, który przestał dostarczać alarmy (zablokowany bot, unieważniony push), jest "
            "pokazany na ekranie Teraz, a jego właściciel dostaje wiadomość innym kanałem.",
        ),
    ),
    Release(
        version="1.15.0",
        changes=(
            "Incydenty pogrupowane po lokalizacjach: najpierw nieprzyjęte, potem przyjęte, na "
            "końcu zamknięte. Jedno pole wyszukiwania zamiast dwóch.",
            "Klienci: Archiwizuj schowane pod „Więcej”, z wpisaniem nazwy. Wyłączenie odbiorcy "
            "powiadomień wymaga potwierdzenia.",
            "Każda strona ma jednozdaniowy opis, a drobny tekst jest większy.",
            "Dane techniczne sondy (IP, MAC, kolejka) w zakładce lokalizacji są pod rozwijanym "
            "„Dane techniczne”.",
            "Kod panelu podzielony na mniejsze pliki; działanie bez zmian.",
        ),
    ),
    Release(
        version="1.14.0",
        changes=(
            "Strona lokalizacji: wszystko o jednym miejscu w zakładkach Kamery, Sonda, "
            "Rejestrator, Historia i SLA oraz Ustawienia (tylko Administrator).",
            "Kamery: najpierw te z problemem; adres i parametry pod „Szczegóły”, Usuń oddzielone.",
            "Lokalizacje: jedna lista od miejsc z problemem, polskie sortowanie, wiersz otwiera "
            "lokalizację.",
            "Urządzenia w Ustawieniach jako tabela z wyszukiwaniem zamiast 151 kart.",
            "Stan sondy opisuje tylko samą sondę, bez awarii kamer. Koniec z „Rejestrator "
            "Rejestrator”.",
        ),
    ),
    Release(
        version="1.13.0",
        changes=(
            "Nowe menu z 4 pozycji: Teraz, Lokalizacje, Raporty, Ustawienia. Na telefonie pasek "
            "na dole ekranu.",
            "Ekran Teraz zamiast Przeglądu: tylko miejsca z problemem, od kiedy trwa, kto przyjął, "
            "i przycisk Przyjmuję. Działające lokalizacje zwinięte do jednej linii.",
            "Ustawienia zbierają administrację: klienci, urządzenia, sondy, użytkownicy, kanały "
            "powiadomień, incydenty, stan centrali, dziennik.",
            "Moje powiadomienia przy nazwie konta. Jedna skala stanów z kształtem: Awaria, Uwaga, "
            "Do dokończenia, Działa.",
            "Telefon: przyciski co najmniej 44 px, ekran Moje powiadomienia mieści się "
            "w szerokości.",
        ),
    ),
    Release(
        version="1.12.1",
        changes=(
            "Problem działania sondy (zegar, dysk, kolejka, tempo testów, temperatura) daje jej "
            "lokalizacjom stan „Do sprawdzenia” z powodem, zgodnie z alarmem centrali.",
            "Lista Lokalizacje pokazuje te same stany i słowa co Przegląd (Awaria, Do sprawdzenia, "
            "Do dokończenia, Działa).",
        ),
    ),
    Release(
        version="1.12.0",
        changes=(
            "Stan strażnika sieci sondy widać w panelu (lista kontrolna sondy) i w /sondy.",
            "Ostatni krok strażnika (ponowne połączenie, restart sieci, restart sondy) z czasem.",
            "Wymaga sondy 1.6.0; starsze sondy działają jak dotąd, bez tego wiersza.",
        ),
    ),
    Release(
        version="1.11.0",
        changes=(
            "Bot Telegram według roli: każdy widzi w menu tylko swoje polecenia.",
            "Nowe w bocie: /ustawienia, /lokalizacja i „Testuj teraz” przy kamerze.",
            "Dla administratora: /przerwa (z potwierdzeniem), /sondy i /system, tylko odczyt.",
            "Uprawnienia sprawdzane przy każdym kliknięciu; akcje z Telegrama w Dzienniku.",
        ),
    ),
    Release(
        version="1.10.0",
        changes=(
            "Nowy ekran Moje powiadomienia: każdy sam wybiera kanały i rodzaje alarmów.",
            "Przypomnienia, próg kilku minut, godziny ciszy i wstrzymanie na 1 h, 4 h lub do rana.",
            "E-mail na bieżąco albo jako podsumowanie dzienne o 7:00.",
            "Podgląd liczby wiadomości z nowymi ustawieniami. W Telegramie /cisza.",
        ),
    ),
    Release(
        version="1.9.0",
        changes=(
            "Dwie role: Administrator (wszystko) i Użytkownik (tylko wybrane lokalizacje).",
            "Nowy ekran Użytkownicy: dodawanie osób, rola, lokalizacje, hasło tymczasowe.",
            "Użytkownik widzi i dostaje alarmy tylko ze swoich lokalizacji, też w Telegramie.",
            "Administrator ustawia powiadomienia i link do Telegrama dla każdej osoby.",
        ),
    ),
    Release(
        version="1.8.0",
        changes=(
            "Kilka awarii w jednej lokalizacji przychodzi jako jedna wiadomość, z listą urządzeń.",
            "Po powrocie sondy zaległe wyniki z czasu awarii nie wywołują już fali alarmów kamer.",
            "Przypomnienia rzadziej: po 30 min, potem co 1, 2 i 4 godziny; z lokalizacji razem.",
            "Brak kopii bazy poza serwerem zgłaszany raz w tygodniu zamiast codziennie.",
        ),
    ),
    Release(
        version="1.7.0",
        changes=(
            "Aktualizacja programu sondy z panelu: Sondy, menu sondy, Aktualizacja programu.",
            "Sonda instaluje tylko paczkę z podpisem centrali i sama wraca do starej wersji.",
            "Wersja programu sondy widoczna na karcie sondy, bez rozwijania szczegółów.",
        ),
    ),
    Release(
        version="1.6.1",
        changes=(
            "Alarm kamery dopiero po dwóch nieudanych testach z rzędu, nie po jednym.",
            "Gdy sonda traci naraz wszystkie kamery lokalizacji: jeden alarm o sieci sondy.",
            "Krótka przerwa, o której nie wysłano alarmu, zostaje tylko w historii.",
            "Stan nieznany po jednym teście czeka na kolejny test. W historii widać powód błędu.",
        ),
    ),
    Release(
        version="1.6.0",
        changes=(
            "Nowy ekran sondy: duże liczby, problemy na górze, nazwy kamer zamiast samych adresów.",
            "Usunięte urządzenie i zmieniona nazwa lokalizacji znikają z ekranu sondy w minutę.",
            "Sonda może działać bez pulpitu Raspberry Pi i startować od razu do swojego ekranu.",
        ),
    ),
    Release(
        version="1.5.0",
        changes=(
            "Kamery z rejestratora można dodać razem: lista kanałów i jedno wspólne konto.",
            "Stan rejestratora jest na ekranie sondy i w zakładce Sondy.",
            "Jedna sonda może sprawdzać kilka lokalizacji, a urządzenia są wtedy pogrupowane.",
        ),
    ),
    Release(
        version="1.4.0",
        changes=(
            "Rejestrator odpowiada na trzy pytania: czy nagrywa, czy dysk jest sprawny i czy "
            "nagranie da się odtworzyć.",
            "Przy kamerze widać, czy rejestrator ją nagrywa.",
            "Alarmy o braku nagrywania, dysku, braku połączenia i zbyt krótkim archiwum.",
            "Bot Telegram podaje stan rejestratorów w /stan.",
        ),
    ),
    Release(
        version="1.3.0",
        changes=(
            "Bota Telegram i pocztę ustawisz w panelu, w zakładce Powiadomienia. "
            "Bez poleceń na serwerze i bez restartu.",
        ),
    ),
    Release(
        version="1.2.0",
        changes=(
            "Bot Telegram: alarmy z przyciskami „Przyjmuję” i „Wycisz na godzinę”, "
            "pytania /stan i /alarmy.",
            "Dodawanie osób do bota jednorazowym linkiem z zakładki Powiadomienia.",
        ),
    ),
    Release(
        version="1.1.0",
        changes=(
            "Nowa zakładka Sondy: jedno zdanie o stanie każdej sondy, problemy na górze, "
            "szczegóły po rozwinięciu.",
            "Podgląd ekranu sondy na żywo w panelu (wymaga programu sondy 1.1.0).",
        ),
    ),
    Release(
        version="1.0.1",
        changes=("Naprawione „Wykryj połączenie” przy dodawaniu kamery.",),
    ),
    Release(
        version="1.0.0",
        changes=(
            "Monitoring kamer przez sondy z certyfikatami: ping, port, logowanie i obraz, "
            "szybkie sprawdzanie co 10 sekund.",
            "Alarmy z przyjęciem, wyciszeniem i przypomnieniami, powiadomienia na telefon, "
            "e-mailem i przez Telegram.",
            "Podgląd na żywo, raporty SLA, rejestratory oraz prognoza zużycia internetu.",
            "Codzienna kopia bazy z próbnym odtworzeniem i ostrzeżeniem, gdy jej brakuje.",
            "Centrala nie uruchomi się na serwerze z niebezpiecznymi ustawieniami. "
            "Nieudane logowania trafiają do dziennika, a seria prób na telefon.",
        ),
    ),
)

VERSION = RELEASES[0].version

MONTHS = (
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)


def warsaw_time(value: str) -> str:
    """Zamień znacznik ISO UTC na polski opis daty i godziny w Warszawie."""
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() != timedelta(0):
        raise ValueError("Czas wdrożenia musi być podany w UTC")
    local = moment.astimezone(ZoneInfo("Europe/Warsaw"))
    return f"{local.day} {MONTHS[local.month - 1]} {local.year}, {local:%H:%M} czasu warszawskiego"


def deployment_times(path: Path | None = None) -> dict:
    """Czasy wdrożeń zapisane po starcie procesu. Uszkodzony wpis nie blokuje historii."""
    try:
        recorded = json.loads((path or DEPLOYMENTS).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        log.warning("Nie odczytano czasów wdrożeń (%s)", type(exc).__name__)
        return {}
    valid = {}
    for version, value in recorded.items() if isinstance(recorded, dict) else ():
        try:
            warsaw_time(value)
        except (ValueError, TypeError, OverflowError):
            log.warning("Pominięto błędny czas wdrożenia wersji %s", version)
        else:
            valid[version] = value
    return valid


def public_releases(releases: tuple[Release, ...] = RELEASES) -> dict:
    """Dane dla panelu; pierwsze wydanie w rejestrze jest wersją działającą."""
    recorded = deployment_times()
    items = []
    for index, release in enumerate(releases):
        deployed_at = release.deployed_at or recorded.get(release.version)
        if deployed_at is not None:
            label = warsaw_time(deployed_at)
        else:
            label = "oczekuje na potwierdzenie" if index == 0 else "brak danych"
        items.append(
            {
                "version": release.version,
                "current": index == 0,
                "changes": list(release.changes),
                "deployed_at": deployed_at,
                "deployed_label": label,
            }
        )
    return {"version": releases[0].version, "releases": items}
