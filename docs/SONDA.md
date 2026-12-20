# Sonda

Raspberry Pi z 64-bitowym systemem w sieci kamer klienta. Łączy się z centralą tylko wychodząco, przez HTTPS, i okazuje
własny certyfikat. Na kamerach niczego się nie instaluje.

## Od przygotowania do pracy

1. **Znaleziona.** Nowa sonda zgłasza się do centrali i czeka na dodanie.
2. **Przygotowana.** Ma lokalizację, ale nie dostaje haseł ani zadań i nie wywołuje alarmów.
3. **Aktywna.** Po kliknięciu **Uruchom monitoring** testuje kamery i podlega alarmom.

Zmiana lokalizacji zawsze wymaga ponownego uruchomienia monitoringu. Dzięki temu sonda nie bada przypadkiem cudzych
kamer o takim samym adresie. Przed przeniesieniem użyj **Wstrzymaj i opróżnij kolejkę**.

## Instalacja

System: Raspberry Pi OS Lite 64-bit (Debian 13), Python 3.12–3.14, zgodny czas.

```bash
sudo apt install python3-venv ca-certificates iputils-ping libglib2.0-0t64 libgomp1
timedatectl show -p NTPSynchronized --value
```

1. Na centrali przygotuj katalog z plikami `probe.ini` ([wzór](../deploy/cctv-probe-v2.ini.example)) oraz `pilot-ca.pem`
   (publiczny certyfikat urzędu, który wystawił certyfikaty bramy). W `probe.ini` wpisz
   `ca_file = /etc/cctv-probe-pilot-ca.pem`, bo tam umieści go instalator.
2. Zbuduj paczkę. Opcjonalne `--wheels KATALOG` dołącza pakiety Pythona 3.13 do instalacji bez internetu.

   ```bash
   .venv/bin/python -m scripts.package_probe --runtime KATALOG --output KATALOG_WYNIKU
   ```

3. Skopiuj paczkę na Pi, sprawdź sumę (`sha256sum -c`), rozpakuj i uruchom. Trzeci argument podaj tylko z `--wheels`.

   ```bash
   sudo bash install-probe-v2.sh probe.ini pilot-ca.pem wheels
   ```

4. W panelu **Sondy** znajdź sondę po adresie MAC, nazwie lub IP. Porównaj kod z dziennikiem
   (`sudo journalctl -u cctv-probe-v2 -n 20`) albo z [ekranem sondy](EKRAN_SONDY.md). Adres MAC można podrobić.
5. Kliknij **Dodaj**, wybierz lokalizację, dodaj kamery i na miejscu kliknij **Uruchom monitoring**.
   Wykonaj **Testuj teraz** na jednej kamerze.

Nie klonuj karty SD działającej sondy, bo obie miałyby ten sam klucz. Nowe wydanie agenta kładzie się obok poprzedniego
w `/opt/itblue-probe-v2/releases/` i przełącza dowiązanie `current`.

## Działanie

- Wysyłka wyników w osobnym wątku, bez czekania na zakończenie cyklu kamer.
- Regularny kontakt z centralą, niezależnie od diagnostyki; odbiera komendy i świeżą konfigurację.
- Harmonogram od centrali, domyślnie co 300 s. Testy są sekwencyjne: jeden aktywny
  dekoder, co ogranicza pamięć małych urządzeń. Dobierz interwał do liczby kamer
  i timeoutów; jeśli cykl trwa za długo, pominięte próbki obniżą SLA.
- ICMP, następnie TCP na skonfigurowanym porcie, jeśli ICMP nie odpowiada.
  Brak obu oznacza brak łączności. Poprawny ping nie kończy testu.
- RTSP `DESCRIBE`, Basic lub Digest MD5/SHA-256 i warianty `-sess`.
  Początkowe `401` z wyzwaniem logowania nie jest błędem hasła. Tylko `401`
  po wysłaniu danych uwierzytelniających liczy się do blokady. Nieobsługiwany
  schemat, timeout, inny kod lub przeterminowany nonce dają `unknown`.
- OpenCV próbuje pobrać jedną klatkę dopiero po poprawnym RTSP. Proces dekodera
  jest przerywany po 12 s. Obraz z testu nie jest zapisywany ani wysyłany do centrali.
- Po dwóch błędach autoryzacji testy kamery są zawieszone. Stan pozostaje w
  centrali i lokalnej bazie sondy, także po awarii łącza i restarcie.
  Zmiana hasła nie odblokowuje centralnej blokady — użyj „Odblokuj”.

Hasła kamer są jedynie w RAM. Na dysku są: klucz i certyfikat sondy, wyniki,
liczniki blokad i identyfikatory wykonanych komend. Python nie gwarantuje
wymazania RAM. Konfiguracja kamer jest buforowana w RAM maksymalnie 24 h po
utracie centrali, aby krótkie przerwy łącza nie zatrzymywały pomiarów. Po restarcie
bez kontaktu z centralą sonda czeka na nowe zadania, bo nie ma haseł na dysku.
Dla docelowego obrazu ogranicz swap i zrzuty pamięci; usługa ustawia `LimitCORE=0`.

## Kolejka offline

Baza SQLite w `/var/lib/cctv-probe-v2` korzysta z SQLite WAL i pełnej
synchronizacji zapisu. Nie kasuj plików WAL podczas pracy sondy.

Każdy wynik dostaje stały UUID. Sonda usuwa go dopiero po odpowiedzi centrali
`accepted` albo `duplicate`. Wyniki odrzucone trafiają do kwarantanny w tej samej
bazie (`rejected` z kodem powodu). Zerwane połączenie, 500 lub błędne potwierdzenie
nie usuwają kolejki. Wyniki starsze niż 7 dni są odrzucane przez centralę.

Limit kolejki to 100 000 zapisów, razem z kwarantanną. Po jego osiągnięciu
pomiary są wstrzymywane; stare wyniki nie są automatycznie nadpisywane.
W pilotażu sprawdzaj `queue_pending`, `queue_rejected`, wolne miejsce i długość
cyklu. Panel pokazuje licznik kwarantanny i alarm jej obecności; szczegółowe
rekordy pozostają lokalnie na sondzie. Kwarantannę analizuj
lokalnie poleceniami SQLite po zatrzymaniu usługi; zachowaj kopię przed sprzątaniem.
Nie przekazuj katalogu stanu na czat, bo zawiera klucz sondy i dane instalacji.

## Konflikt, usunięcie i certyfikat

Certyfikat jest związany z jedną instalacją. Gdy pojawi się druga kopia tej samej sondy, centrala blokuje dostęp
i zgłasza konflikt. Zbadaj przyczynę, zanim usuniesz sondę i dodasz ją ponownie.

**Usuń sondę** odbiera dostęp. Urządzenie kasuje swój certyfikat i niewysłane wyniki, a potem wraca na listę
znalezionych. Po utracie lub kradzieży zmień także hasła kamer tej lokalizacji.

Certyfikat odnawia się sam w ostatnich 30 dniach ważności.

## Profile połączeń z kamerami

W panelu **Kamery → Dodaj kamerę** wybierz lokalizację i wpisz adres IP.
Kliknij **Wykryj połączenie**. Sonda sprawdzi typowe porty ONVIF i RTSP tylko
pod tym adresem. Po wybraniu wyniku kliknij **Użyj tego połączenia**, aby przejść
do logowania. Jeśli znasz port i profil, możesz wybrać **Wpisz ustawienia ręcznie**.
Wpisz dane kamery, odczytaj parametry, sprawdź połączenie i zapisz formularz.
Wykrywanie nie wysyła danych logowania. Kamera z RTSP wymagającym logowania
może nadal wymagać ręcznego wskazania ścieżki strumienia. Jeżeli wybierzesz
wykryty port RTSP, formularz zachowa ostatnio wybrany profil producenta i
ustawioną ścieżkę, o ile sonda nie potwierdziła konkretnej ścieżki.
Przycisk **Pobierz dane kamery** odczytuje przez ONVIF identyfikację
kamery i profile wideo przed zapisaniem. Wpisz lokalizację, adres IP, port
i dane logowania. Formularz wypełni puste pola nazwy, modelu i numeru seryjnego.
Możesz używać odczytu także z profilem BCS, Hikvision lub RTSP, jeśli kamera
udostępnia usługę ONVIF.
Przed zapisaniem użyj **Sprawdź połączenie**. Test wykona działająca sonda
przypisana do wybranej lokalizacji. Wynik pojawi się w formularzu i nie trafi
do historii monitoringu. Do testu potrzebna jest aktualna wersja sondy i centrali.

Na karcie zapisanej kamery wybierz **Podgląd na żywo**, a po wybraniu lokalizacji
także **Podgląd wszystkich kamer**. Dla kamery ONVIF **Inny strumień** pozwala wybrać profil. Wybór dotyczy
bieżącego podglądu i nie zmienia ustawień urządzenia.
Sonda utrzymuje połączenie RTSP i przesyła do pięciu klatek JPEG na sekundę. Centrala
udostępnia najnowszą klatkę operatorowi i kończy podgląd po zamknięciu okna
lub 15 sekundach bez kontaktu z panelem. Jedna sonda obsługuje do 4 podglądów naraz. Testy monitoringu działają w czasie podglądu.

Klatki z podglądu nie trafiają do bazy, lokalnej kolejki sondy ani historii monitoringu.

| Profil | Konfiguracja |
| --- | --- |
| RTSP (ręcznie) | Adres IP, port RTSP i ścieżka strumienia. |
| BCS (RTSP) | Domyślnie `/cam/realmonitor?channel=1&subtype=0`. Zmień ścieżkę zgodnie z dokumentacją modelu. |
| Hikvision (RTSP) | Domyślnie `/Streaming/Channels/101`. Dla podstrumienia kanału 1 użyj `102`. |
| ONVIF | Włącz ONVIF w kamerze. Wpisz jej adres IP, port usługi i dane konta z dostępem do ONVIF oraz strumienia RTSP. Opcja HTTPS wymaga certyfikatu zaufanego przez sondę i zgodnego z adresem IP. |

W trybie ONVIF sonda używa usługi Device pod `/onvif/device_service` oraz
ONVIF Media 1. Pobiera pierwszy profil z konfiguracją kodera wideo i sprawdza jego
strumień RTSP. Awaria zapytania ONVIF daje wynik nieustalony, gdy urządzenie
odpowiada, i nie jest liczona jako odrzucone logowanie RTSP. Zaktualizuj sondę
przed przełączeniem istniejącej kamery na ONVIF.

## Czas dostarczenia i cisza sondy

- Sonda w każdym heartbeat podaje opóźnienie do centrali, różnicę zegara, wersję protokołu i możliwości
  (`link`), a w każdej paczce wyników czas wysłania (`sent_at`). Pola są opcjonalne: starsza sonda działa.
  Centrę trzeba wdrożyć przed agentem, bo nieznane pola są odrzucane (HTTP 422).
- Statystyki opóźnienia dostarczenia: `GET /api/v1/probes/{id}/delivery?hours=24` (p50, p95, maks.).
- Tabela `probe_outages` (migracja 0011) zapisuje ciszę sondy od ostatniego kontaktu do powrotu.
- Raport SLA: `uptime_percent` pozostaje ostrożny (brak pomiaru nigdy nie jest sukcesem). Dodatkowo
  `probe_unavailable_tests` (brakujące pomiary w czasie ciszy sondy przypisanej do obiektu),
  `camera_missing_tests` i `uptime_percent_camera` (SLA bez tych pomiarów). Dzienne agregaty
  (`daily_stats`) tych pól jeszcze nie zawierają. Cisza otwarta (sonda nadal milczy) trwa do teraz.

## Stałe połączenie

- Agent trzyma jedno zapytanie `POST /api/v2/probes/wait` na osobnym połączeniu. Centrala odpowiada
  po 25 s albo od razu, gdy coś się zmieniło. Odpowiedź to tylko `preview` i `control` (tak/nie) oraz
  `cursor`. Nie zawiera poleceń, zadań ani haseł: sonda pobiera je zwykłymi zapytaniami.
- Certyfikat, unieważnienie i konflikt instancji są sprawdzane przy każdym zapytaniu. Unieważnienie
  przerywa oczekiwanie od razu. Odmowa na samym `wait` nie zatrzymuje sondy, rozstrzyga heartbeat.
- Na czas oczekiwania centrala oddaje połączenie z bazą i blokadę wiersza sondy.
- Stan dzwonka jest w pamięci procesu, dlatego API działa z jednym workerem. Po restarcie centrali
  `cursor` jest nieważny i sonda sprawdza wszystko od nowa.
- Gdy centrala nie zna `wait` (404) lub jest niedostępna, sonda odpytuje jak dawniej co 5 s.
- Zadania są pobierane po zmianie, a bez zmian co 150 s. Próg offline: trzy heartbeaty, co najmniej 90 s
  i nie więcej niż `PROBE_OFFLINE_AFTER_S`. Sondy bez pola `heartbeat_s` używają samego ustawienia.
- Pomiar (nginx, TLS, jedna kamera, 5 minut ciszy): 8,9 MB na dobę.
  Na prawdziwej sondzie przez Wi-Fi (5 minut, w tym jedno „Testuj teraz”): 11 MB danych na dobę,
  ok. 14 MB z nagłówkami TCP/IP.
- Każda sonda zajmuje w nginx do czterech połączeń, więc `worker_connections 512` wystarcza na około 120.
  Podgląd na żywo dodaje do dwóch połączeń na każdą oglądaną kamerę.

## Podgląd na żywo

- Obraz to kolejne klatki JPEG, do 5 na sekundę, najwyżej 960×540. Są tylko w pamięci centrali i znikają
  z końcem podglądu. Bez nagrywania i bez dźwięku.
- Limity: 4 podglądy z sondy (agent podaje swój limit w `X-Probe-Live-Streams`), 8 osób przy
  kamerze. Jeden podgląd trwa najwyżej 6 minut, panel pyta po 5. Bez klatki przez 40 s centrala go kończy.
- Wybór strumienia: ONVIF najmniejszy o rozmiarze co najmniej 320×240, BCS `subtype=1`, Hikvision kanał `…02`.
  Gdy nie daje obrazu, sonda bierze główny. „Inny strumień” w panelu wymusza wybrany profil ONVIF.
- Każdy podgląd ma własne połączenie TLS. Na wolnym łączu spada liczba klatek, a obraz pozostaje aktualny.
- Dopóki nie ma obrazu, sonda co sekundę pyta pustą klatką, czy ktoś jeszcze ogląda, i od razu zwalnia miejsce.
- Archiwizacja lub wyłączenie kamery blokuje nowe podglądy, a trwający kończy się najpóźniej po 6 minutach.
- Pomiar na kamerze 2688×1520 z Raspberry Pi 5: strumień główny zajmował cały rdzeń procesora
  i 1,25 GB na godzinę, lżejszy 720×576 14% rdzenia i 0,75 GB.
- Pomiar obecnego podglądu: 0,42 GB na godzinę i 16% rdzenia, tyle samo przy 1 i 3 oglądających.
  Strumień główny nadal zajmuje cały rdzeń, więc cztery kamery bez lżejszego strumienia obciążą całe Pi 5.

## Szybkie sprawdzanie kamer

- Co 10 s (edycja lokalizacji, od 5 do 300 s, 0 wyłącza) sonda wysyła ping, a bez odpowiedzi próbuje portu RTSP
  lub ONVIF. Kamery sprawdza równolegle. Centrala nie dostaje nic, dopóki nic się nie zmienia.
- Brak odpowiedzi potwierdza po 3 s i od razu robi pełny test, który daje wynik i alarm. Po powrocie portu
  RTSP czeka 10 s i powtarza pełny test najwyżej 5 razy, aż pojawi się obraz. Na kamerę najwyżej jeden taki test na 30 s.
- Gdy odłączona jest sieć samej sondy (kabel lub Wi-Fi), szybkie sprawdzanie nie zgłasza kamer.
- Nie dotyczy kamer w serwisie, z zablokowanym logowaniem i przed pierwszym testem. Błędnego hasła nie powtarza.
- Kamerę, która odpowiada w sieci, ale nie daje obrazu, wykrywa tylko pełny test.
- Te testy są poza harmonogramem, więc nie zmieniają liczenia SLA.

## Pilnowanie obrazu

Od wersji 1.7.0 osobny proces `agent.watch` patrzy na obraz kamer i zgłasza, gdy kamera jest
zakryta lub oślepiona, obrócona albo wysyła ciągle tę samą klatkę. Każda kamera ma w panelu
(przycisk „Obraz”) jeden z trybów:

- **ochrona**: stałe połączenie z lżejszym strumieniem kamery, klatka oceniana co sekundę;
  zakrycie zgłoszone po 10 sekundach bez przerwy, zamrożenie po minucie, obrócenie po 45 s,
- **obchód** (domyślny): co około 45 s dwie klatki w odstępie 2 s, po podejrzanym obrazie
  następna wizyta po 10 s; najwyżej 4 wizyty naraz,
- **wyłączone**.

Do centrali idą tylko liczby (jasność, kontrast, ostrość, zmiana między klatkami, tryb nocny)
i stan obrazu; żadna klatka nie jest zapisywana ani wysyłana. Dane kamery (z hasłem) proces
dostaje przez stdin. Strumień, który się nie otwiera, jest próbowany ponownie po 30 s, 1, 2,
potem co 5 minut (każda próba to logowanie), a kamera z odrzuconym hasłem nie jest pilnowana
aż do udanego logowania. Ciemna scena (kontrast poniżej 10) nigdy nie jest uznawana za zakrycie;
zgaszone światło o zwykłej porze rozpoznaje centrala po historii kamery. Gdy stan obrazu się
zmienia albo strumień w ochronie się zrywa, sonda od razu robi pełny test tej kamery. Test co
5 minut kamery w ochronie sprawdza wtedy tylko sieć i logowanie, bez drugiego strumienia;
co pół godziny czyta jednak główny strumień, bo pilnowanie patrzy na lżejszy.
Proces, który się zatrzymał, startuje ponownie po 5 s, 15 s, 1 min, potem co 5 min; bez niego
kamery są testowane jak wcześniej.

## Zasoby sondy

Co 5 minut sonda liczy: procesor (średnio i najwyżej), pamięć całą i własną (z procesem
obrazu), najwyższą temperaturę, liczbę kamer w ochronie i obchodzie, przeanalizowane klatki,
średni czas pracy na klatkę, ruch z kamer do sondy i zerwane strumienie. Próbki idą z
heartbeatem (do 24 zaległych), centrala trzyma je 90 dni. Panel („Zasoby sondy”) pokazuje
wykresy z doby i ile kamer jeszcze się zmieści przy limitach: procesor 70%, pamięć 70%,
temperatura 75 °C. Koszt jednej kamery jest mierzony po pół godzinie pilnowania obrazu;
wcześniej to szacunek dla Raspberry Pi 4 (2% procesora i 25 MB na kamerę w ochronie).

## Zużycie internetu

- Sonda liczy dane wymieniane z centralą z liczników TCP systemu: treść, szyfrowanie, powtórzenia oraz 52 bajty
  nagłówków na pakiet. Kategorie: `monitoring` oraz `preview` (podgląd na żywo, zdjęcia i testy na żądanie).
- `network` to cały ruch kart sieciowych sondy, razem z obrazem z kamer w sieci lokalnej. Nie zużywa pakietu.
- Sumy dobowe są w bazie sondy i co 10 minut trafiają do centrali. Po przerwie w łączności dosyła zaległe dni.
- Prognoza to średnia z ostatnich 14 dni razy 30, a pakiet ma 30% zapasu. Wiarygodna po około 3 dniach.
- Poza licznikiem: aktualizacje systemu, DNS i czas, SSH, nieudane nawiązania połączenia, inne urządzenia
  za tym samym modemem.

## Aktualizacja z panelu

Od wersji 1.5.0 program sondy aktualizuje się z panelu: menu sondy, „Aktualizacja programu”.
Monitoring przerywa się na około minutę.

1. Przy wdrożeniu centrali root podpisuje paczkę programu sondy:
   `scripts/agent_package.py build --key /etc/itblue/agent-signing.key --source <wydanie> --output /var/lib/cctv-itblue/agent-packages`.
   Klucz tworzy raz `scripts/agent_package.py keygen`. Czyta go tylko root.
2. Panel tworzy polecenie `ota_update` z opisem paczki i podpisem. Polecenie wygasa po 15 minutach.
3. Sonda sprawdza podpis, pobiera paczkę i zostawia ją w `/var/lib/cctv-probe-v2/update`.
4. Usługa root `cctv-probe-update` sprawdza podpis jeszcze raz kluczem `/etc/cctv-probe-v2/update-signing.pub`.
   Potem rozpakowuje tylko katalog `agent/` obok obecnego wydania, sprawdza, czy program się uruchamia, przełącza `current` i restartuje sondę.
5. Gdy nowa wersja nie połączy się z centralą w 150 s, usługa wraca do poprzedniego wydania.
   Wynik trafia do historii poleceń.

Instalacja usługi jest jednorazowa, na miejscu, z sondą w wersji 1.5.0:
`sudo bash deploy/install-probe-update.sh update-signing.pub`.
Nowe biblioteki Pythona i zmiany usług systemu nadal wymagają aktualizacji na miejscu.
Paczka zawiera tylko `agent/*.py`. Usługi instalującej (`probe_update.py`) aktualizacja z panelu nie zmienia.

Zasady:
- Katalog paczek na serwerze: `root:cctv`, `0750`. Usługi centrali tylko go czytają.
- Zmiana bazy stanu sondy (`state.sqlite3`) musi działać także ze starszą wersją.
  Powrót do poprzedniego wydania nie cofa tej bazy.
- Usługa trzyma bieżące i poprzednie wydanie, starsze usuwa.
- Instalację przerwaną np. zanikiem zasilania usługa kończy albo cofa przy następnym starcie systemu.

## Strażnik sieci

Usługa `cctv-probe-netwatch` (root) przywraca łącze samej sondy.
Działa tylko wtedy, gdy sonda od 3 minut nie ma kontaktu z centralą i nie odpowiada jej router.

- około 5 minut po utracie łącza: `nmcli device connect <interfejs>` (gdy się nie uda, restart NetworkManagera),
- około 9 minut: restart NetworkManagera,
- około 15 minut: restart sondy, najwyżej raz na 6 godzin, nigdy w pierwszych 20 minutach po starcie.

Gdy router odpowiada, winna jest centrala albo internet, więc strażnik nic nie robi.
Nic nie robi też przy routerze, który nigdy nie odpowiedział na ping, i w trakcie aktualizacji sondy.
Router blokujący ping rozpoznaje po odpowiedzi na zapytanie o adres (ARP).
Ponowne połączenie najwyżej co 10 minut, restart NetworkManagera (także zastępczy, gdy ponowne połączenie się nie uda) najwyżej co 30 minut.
`nmcli device connect` może włączyć zapisane połączenie sondy, także wyłączone ręcznie.
Plik strażnika instaluje się raz; aktualizacja sondy z panelu go nie zmienia. Kroki liczy zegarem, którego nie przestawia NTP.
Nie zmienia sieci Wi-Fi, haseł ani adresów. Kroki zapisuje w dzienniku: `journalctl -u cctv-probe-netwatch`.
Instalacja: `sudo bash deploy/install-probe-netwatch.sh`, usunięcie: `--remove`.
