# Zmiany

## 1.21.0 — etap 10: co i jak sprawdzamy (sonda 1.10.0, migracja 0021)

- Trzy grupy testów zamiast trybów pilnowania obrazu: podstawowe (`basic.ping`, `basic.port`, `basic.quick`), zaawansowane (`advanced.auth`, `advanced.frame`), perymetryczne obrazu (`picture.covered`, `picture.moved`, `picture.frozen`, `picture.blurry`) z `picture_every_s` (0 = bez przerwy, 15–3600 s); przy rejestratorach `recorder.disks`, `recorder.recording`, `recorder.playback`, `recorder.retention`. Miniatury nie są testem.
- Ustawienia na sondzie (`probes.test_profile`), wyjątki przy kamerze (`devices.test_profile`) i rejestratorze (`recorders.test_profile`); brak wpisu = jak sonda. `app/kernel/test_profile.py` liczy ustawienia obowiązujące. Kamera musi mieć włączony choć jeden test łączności lub obrazu (422). Ciągłe oglądanie sprawdza pojemność sondy. Odstęp pełnego testu i szybkiego wykrywania ustawia się na sondzie (zapis do jej lokalizacji); kamera może mieć własny odstęp.
- API: `GET/PUT /probes/{id}/tests`, `GET/PUT /devices/{id}/tests`, `GET/PUT /recorders/{id}/tests`, `GET /locations/{id}/tests`, `POST/GET/DELETE /devices/{id}/trial`. `PUT /devices/{id}/image` dalej działa i zapisuje własne ustawienie kamery.
- Zadania sondy niosą `checks` i `picture_every_s`. Sonda 1.10.0 wykonuje tylko wybrane części testu (gdy wszystkie wyłączone — cały test) i ogląda obraz co wybrany czas. Starsza sonda robi wszystko jak dotąd.
- Wyłączony rodzaj obrazu lub część rejestratora nie otwiera alarmu, a otwarty alarm takiego rodzaju zamyka się jako zmiana ustawień.
- Próba sabotażu: 10 minut oglądania bez przerwy jednej kamery (najwyżej jedna próba na sondę), zakrycie/obrót/zamrożenie zapisywane w próbie i wysyłane (`picture.trial.v1`) tylko na kanały osoby, która ją zaczęła; bez alarmu i bez SLA. Koniec próby po czasie w przeglądzie alarmów.
- Migracja 0021: nowe kolumny; kamery „ochrona” dostają `picture_every_s: 0`, „wyłączone” — `picture: false`, „obchód” — nic (domyślnie co 45 s). Kolumna `image_mode` zostaje dla cofnięcia (downgrade odtwarza ją z ustawień).
- Panel: zakładka Testy w lokalizacji, „Ustawienia testów” w karcie sondy, okno testów kamery i rejestratora, okno próby sabotażu. Formularz lokalizacji nie ma już odstępów testów przy edycji. Słowa „obchód”, „ochrona”, „pilnowanie” zastąpione przez „bez przerwy” i „co wybrany czas”.
- Po niezależnym przeglądzie: nowa kamera, kamera włączona ponownie i lokalizacja dołączona do sondy oglądają obraz bez przerwy tylko w granicach pojemności sondy (pozostałe dostają własne „co 45 s”); próba sabotażu sprawdza pojemność i blokuje drugą próbę na tej samej sondzie także przy dwóch kliknięciach naraz; wynik zrobiony w czasie próby, a dostarczony po niej, nadal jest próbą; dobry obraz w czasie próby zamyka wcześniejszy prawdziwy alarm obrazu; sonda nie sprawdza hasła, gdy logowanie jest wyłączone (także przy stałym podglądzie), a nieudany sam ping przy wyłączonym porcie nie jest awarią, jeśli dalej sprawdzane jest logowanie lub obraz; odrzucone hasło nie wstrzymuje kamery sprawdzanej tylko pingiem i portem; sonda zastępująca inną w lokalizacji przejmuje jej ustawienia testów. Sonda starsza niż 1.10.0 wykonuje wszystkie części testu do czasu aktualizacji.

## 1.20.0 — etap 9: Start, sondy pod Lokalizacjami, karta sondy

- Pozycja menu „Teraz” nazywa się „Start” (adres `#/dashboard` bez zmian).
- Strona Lokalizacje: pod listą miejsc część „Sondy” z jednym wierszem na sondę (stan, obsługiwane lokalizacje, ostatni kontakt). Dane z `/probes` (Administrator) albo `/probes/brief` (Użytkownik, bez adresów); tylko Administrator otwiera kartę sondy (`probe-go`). Strona Sondy podświetla w menu Lokalizacje; wejście w Ustawieniach zostaje.
- Karta sondy: blok „Wymaga uwagi” albo „Wszystko w porządku”, kafle Kamery / Procesor (z temperaturą) / Łącze / Internet dziś, zakładki Stan · Kamery i rejestratory · Ekran sondy · Historia, sprawdzenia w zwiniętych grupach Łączność / Praca / Urządzenie, „Działania” w grupach Sprawdź / Zarządzaj / Nie do cofnięcia. Zakładka Sonda w lokalizacji pokazuje część Stan i ma przycisk „Karta sondy”. Strona Sondy jest pod Lokalizacjami także wtedy, gdy wejść z Ustawień (świadomie: jedno miejsce w menu).

## 1.19.0 — etap 8: obciążenie na żywo (sonda 1.9.0, migracja 0020)

- Strona „Obciążenie” (Ustawienia → Centrala, tylko administrator): serwer centrali odczyt co 5 s, każda sonda co 2 s, dopóki strona jest otwarta i widoczna. Procesor, pamięć, dysk/temperatura, ruch sieciowy, podglądy na żywo, zapytania i czas odpowiedzi centrali. Pasek „co zajmuje procesor teraz”: na sondzie testy kamer, pilnowanie obrazu, podgląd na żywo, miniatury, zdjęcia na żądanie, rejestratory, łączność z centralą, pomiary, reszta systemu; na centrali panel i API, baza danych, brama HTTPS, alarmy, powiadomienia, raporty, bot Telegram, reszta systemu. Historia godzina/doba/7 dni z próbką co minutę i podziałem średnim w okresie.
- Sonda 1.9.0: `agent/cost.py` czyta czas procesora własnych wątków (po nazwie) i procesów potomnych (po słowie `--for=` w wierszu polecenia) co 5 s, co 2 s gdy ktoś patrzy (`POST /api/v2/probes/load/live`, dzwonek `load` w odpowiedzi na `/wait`). Próbka obciążenia co minutę (wcześniej co 5 min) z podziałem; do centrali starszej niż 1.19.0 idą tylko dotychczasowe pola. Na ekranie sondy wiersz „Obciążenie” z trzema największymi pracami.
- Centrala: pomiar serwera w procesie API (`/proc`, cgroup każdej usługi systemd) i czas odpowiedzi API (bez długo trzymanych zapytań); `central_load` co minutę, 7 dni. `probe_load` trzymane 7 dni (wcześniej 90). Migracja 0020: nowe kolumny `probe_load` i tabela `central_load`.
- Alarmy: przyczyny `cpu_busy`, `ram_full`, `cpu_warm`, `streams_dropping` w alarmie „Problem działania sondy” (z próbek ostatnich 10 minut); przeciążenie serwera centrali (procesor ponad 85% przez 10 min, pamięć ponad 90%, dysk poniżej 10% wolnego, odpowiedzi wolniejsze niż 2 s przez 10 min) jako powiadomienie systemowe tylko dla administratorów, jak przy kopiach bazy; „znów działa” po 5 spokojnych minutach.

## 1.18.0 — etap 7: miniatury z kamer (sonda 1.8.0)

- Kafle kamer na ekranie lokalizacji i karty alarmów na ekranie Teraz pokazują małe zdjęcie z kamery (480×270) z godziną jego zrobienia. Panel pyta co 3 minuty, tylko gdy strona jest widoczna; „Odśwież obraz” prosi o nowe zdjęcie jednej kamery (nie częściej niż co 15 s).
- Centrala: `POST /api/v1/locations/{id}/thumbnails` (jedno zlecenie na lokalizację, wspólne dla wszystkich patrzących), `GET /api/v1/devices/{id}/thumbnail`. Zdjęcia tylko w pamięci procesu (najwyżej 5 min, razem do 10 MB), bez bazy, kopii i dzienników; tylko dla osób widzących lokalizację. Kamery wyłączone i z zablokowanym logowaniem są pomijane. Bez migracji.
- Sonda 1.8.0: zgłasza `X-Probe-Thumbnails`; kamery w trybie ochrony i patrolu dają ostatnią klatkę z pilnowania obrazu (do 90 s), pozostałe — jedno zdjęcie przez lżejszy strumień, po kolei, z pominięciem kamer z odrzuconym hasłem. Wysyłka: `POST /api/v2/probes/camera-previews/{zlecenie}/thumbnails/{kamera}`.
- Ze starszą sondą panel zostawia ikonę i przycisk „Podgląd”.
- Po niezależnym przeglądzie: najwyżej 12 kamer w jednym zleceniu, najpierw te bez zdjęcia (duże lokalizacje dostają zdjęcia po kolei); czas zlecenia liczony od odebrania przez sondę i wydłużany po każdym zdjęciu; miniatury nie czekają na testy i odwrotnie (osobna kolejka, najwyżej dwa dekodery naraz); odrzucone hasło od razu wstrzymuje kolejne logowania; kamera nieosiągalna nie jest próbowana drugi raz pełnym strumieniem; „Odśwież obraz” działa tylko dla jednej kamery; zdjęcia starsze niż 10 minut znikają z panelu; panel odróżnia starszą sondę od sondy chwilowo zajętej.

## 1.17.2 — etap 7: ekran Lokalizacja

- Ekran lokalizacji: otwarte alarmy tej lokalizacji na górze, w tych samych kartach co na ekranie Teraz (zwarte wiersze, z „Przyjmuję”); problem bez alarmu w karcie „do sprawdzenia”. Kamery jako kafle z miejscem na obraz i przyciskiem „Podgląd”: nazwa, stan zwykłymi słowami (otwarty alarm obrazu ma pierwszeństwo, np. „Zakrycie kamery”), tryb pilnowania obrazu, czas ostatniego testu, rada i przyciski Testuj i Obraz; adres i ustawienia w „Szczegóły”. Filtr „Wszystkie / Z problemem”. Zakładki w jednym rzędzie (wcześniej układały się w kolumnie), na telefonie zawijane. Po niezależnym przeglądzie: powód stanu lokalizacji widać zawsze (także przy otwartych alarmach kamer), bez drugiego „Przyjmuję” dla całej lokalizacji nad kartami alarmów; jeden przycisk „Podgląd wszystkich kamer”; filtr kamer działa jak dotąd z polem „Filtruj”; filtr „Z problemem” nie włącza się sam po zniknięciu problemów.

## 1.17.1 — etap 7: nowy ekran Teraz

- Ekran Teraz od nowa (te same kolory panelu): na górze jedno zdanie o stanie („Jeden alarm czeka na Ciebie”, „Wszystko działa”). Każdy otwarty alarm ma własną kartę: krótka nazwa przyczyny, kamera, miejsce, od kiedy, rada zwykłymi słowami i przycisk „Przyjmuję, zajmę się tym” dla tego jednego alarmu; przyjęty pokazuje, kto i o której. Trzy pierwsze alarmy w dużych kartach z przyciskiem „Obraz na żywo”, kolejne w zwartych wierszach. Problemy bez alarmu w części „Do sprawdzenia”. Wszystkie lokalizacje jako kafle z paskiem stanu każdej kamery.

## 1.17.0 — pilnowanie obrazu i zasoby sondy (sonda 1.7.0)

- Sonda 1.7.1: sonda z certyfikatem (Raspberry Pi, `agent.probe_v2`) ma własne pobieranie zadań, które w 1.7.0 nie przekazywało kamer do pilnowania obrazu — pilnowanie się nie włączało (próbki obciążenia działały). Wspólna metoda `watch_pictures` dla obu rodzajów sondy; test na prawdziwym rodzaju sondy.
- Migracja 0019: `test_logs.image_*` (jasność, kontrast, ostrość, zmiana między klatkami, tryb nocny; same liczby, nigdy obraz), `devices.image_mode` (`off`/`patrol`/`guard`, domyślnie `patrol`) i `devices.image_learn_from`, tabela `probe_load` (próbka obciążenia sondy co 5 minut, trzymana 90 dni), cztery przyczyny incydentów: `image_covered`, `image_moved`, `image_frozen`, `image_blurry`.
- Sonda 1.7.0: osobny proces `agent.watch` pilnuje obrazu wszystkich kamer naraz (dane kamer przez stdin, na wyjściu tylko liczby i stany). Ochrona: stałe połączenie z lżejszym strumieniem, klatka co sekundę; obchód: dwie klatki co około 45 s, szybciej po podejrzanym obrazie. Zakrycie po 10 s bez przerwy, obrócenie po 45 s, zamrożenie po 60 s. Ciemna scena nigdy nie jest uznawana za zakrycie. Zmiana obrazu albo zerwany strumień od razu uruchamia pełny test kamery (`QuickChecks.wake`). Test co 5 minut kamery w ochronie nie otwiera drugiego strumienia, gdy stały podgląd daje klatki. Proces zatrzymany po awarii startuje ponownie po 5 s–5 min; bez niego testy działają jak dotąd.
- Sonda 1.7.0 wysyła z heartbeatem próbki obciążenia (`load`): procesor średnio i najwyżej, pamięć cała i programu sondy, temperatura, kamery w ochronie i obchodzie, klatki, czas pracy na klatkę, ruch z kamer do sondy, zerwane strumienie. Wysyła je i liczby obrazu tylko do centrali, która je przyjmuje (`accepts_load`, `accepts_image`).
- Naprawa: kolejka wyników sondy odrzucała pole `detail` (kod przyczyny dodany w sondzie 1.4.3), więc wyniki `stream_error` i część `unknown` nie trafiały do centrali i nie dawały alarmu. Ostatni taki wynik na serwerze był z 18.12.2026.
- Po niezależnej recenzji: stan „zakryta/obrócona/zamrożona” na sondzie nie wygasa sam po 5 minutach (wcześniejsze dobre klatki są trzymane do końca kłopotu); mgła i zaparowanie nie są zakryciem (zakrycie tylko przy niemal płaskim obrazie), ciemne klatki nie są zamrożeniem; zakrycie dające ciemny obraz otwiera alarm dopiero, gdy kamera ma 2 dni historii obrazu; ciemne wyniki z czasu zgłoszonego zakrycia nie uczą „nocy”, a otwarte zakrycie nie zamyka się przez filtr nocy; stary wynik odtworzony po przerwie (ponad 10 min) nie otwiera alarmu; po nieudanym otwarciu strumienia proces obrazu czeka 30 s–5 min (blokady kamer po wielu logowaniach), a po odrzuconym haśle kamera nie jest pilnowana do udanego logowania; test kamery w ochronie co pół godziny czyta główny strumień; sonda po 422 wysyła wyniki bez nowych pól (powrót do starszej centrali); zmiana obrazu podczas trwającego testu daje ponowny test po 5 s.
- Alarmy: zakrycie, obrócenie i zamrożenie wg stanu zgłoszonego przez sondę; rozmazanie wg centrali (trzy wyniki z rzędu poniżej 40% mediany ostrości z 7 dni, w tym samym trybie dzień/noc, po 7 dniach nauki; ostrzeżenie z przypomnieniem raz na dobę). Zakrycie o godzinie, o której obraz tej kamery był ciemny w co najmniej 2 wcześniejsze dni, to zgaszone światło i nie otwiera alarmu. Obrócenie zamyka się, gdy sonda pamięta miejsce sprzed obrócenia, albo po „ucz się od nowa”. Wynik online bez raportu obrazu nie zamyka alarmów obrazu.
- Powiadomienia: zakrycie i obrócenie bez 20-sekundowego wstrzymania, z pominięciem ciszy nocnej i własnego opóźnienia, administrator dostaje je zawsze; tytuł „ZAKRYCIE KAMERY” / „KAMERA OBRÓCONA”.
- API: `PUT /api/v1/devices/{id}/image` (tryb; ochrona odrzucona 409, gdy sonda nie ma już miejsca), `POST /api/v1/devices/{id}/image/learn`, `GET /api/v1/devices/{id}/image`, `GET /api/v1/probes/{id}/load` (próbki i wyliczenie: ile kamer w ochronie/obchodzie jeszcze się zmieści, przy limitach procesor 70%, pamięć 70%, temperatura 75 °C; koszt jednej kamery mierzony po pół godzinie pilnowania, wcześniej szacunek).
- Panel: przy kamerze przycisk „Obraz” (tryb, liczby obrazu, nauka, „Obraz zmienił się celowo”), przy sondzie „Zasoby sondy”.
- SLA bez zmian: liczone jak dotąd z wyników testów; alarmy obrazu nie obniżają dostępności.

## 1.16.0 — powiadomienia, etap 5: pewność, że alarm dociera

- Migracja 0018: rodzaj incydentu `drill` (próbny alarm). Zmienia tylko listę dozwolonych przyczyn w `incidents.cause`; cofnięcie usuwa próby z ich notatkami.
- `POST /api/v1/locations/{id}/drill` (Administrator): próbny alarm lokalizacji. Idzie zwykłą drogą (`alarm.opened.v1`, ustawienia osób, cisza nocna, opóźnienie, pauza, przyciski Telegrama), z tytułem „PRÓBA ALARMU”, nigdy nie łączy się z prawdziwymi alarmami w jedną wiadomość, nie przypomina. Trwa 10 minut także po przyjęciu (wiadomości jeszcze wstrzymane mają dojść); potem zamyka się jako `drill_done` (przyjęta) albo `drill_over`; żadne z nich nie wysyła „DZIAŁANIE PRZYWRÓCONE”. Podsumowanie dnia pomija próby. Druga próba tej samej lokalizacji czeka, aż skończy się pierwsza (409).
- `GET /api/v1/notifications/incidents/{id}/deliveries` (Administrator): każda wysyłka o incydencie — osoba, kanał, rodzaj, stan, powód pominięcia, po ilu sekundach od początku. Panel pokazuje ją przy incydencie („Komu poszło powiadomienie”, przy próbie „Wynik próby”).
- Kanał, który przestał działać: gdy wysyłka kończy się trwałym błędem (zablokowany bot, unieważniony push, odrzucone wiadomości, wyczerpane próby), właściciel kanału dostaje najwyżej raz na dobę wiadomość `notification.channel_down.v1` swoimi pozostałymi kanałami (odbiorcę z konfiguracji pilnują administratorzy). `GET /api/v1/notifications/me/broken` (każda rola) zwraca takie kanały z ostatnich 7 dni; ekran Teraz pokazuje je nad kartami (`sdk.widget({top:true})`), także Użytkownikowi. Administrator bez żadnego działającego kanału widzi ostrzeżenie.
- Bez zmian w sondzie.

## 1.15.0 — nowy panel, etap D

- Incydenty: grupy po lokalizacji (nagłówek z klientem i liczbą), w grupie najpierw nieprzyjęte, potem przyjęte, na końcu zamknięte; otwarte od najstarszego, zamknięte od najnowszego. Grupa z najpilniejszym incydentem jest pierwsza. Formularz strony ma `data-own-search`, więc powłoka nie dokłada drugiego pola wyszukiwania.
- Klienci: Archiwizuj pod „Więcej” (wymaga wpisania nazwy, jak dotąd). Kanały powiadomień: Wyłącz / Cofnij zaproszenie odbiorcy w oknie potwierdzenia.
- Opis jednym zdaniem na każdej stronie (m.in. Klienci, Sondy, Dziennik działań, Raporty, Kanały).
- Tekst treści co najmniej 13 px (przyciski w kartach, opisy, podpowiedzi pól, liczniki); etykiety odznak 12 px. Długa odznaka w „Sprawdzenie sondy” zawija się zamiast nachodzić na nazwę.
- Zakładka Sonda lokalizacji: IP, MAC, wersja i kolejka wyników pod „Dane techniczne”. Odliczanie do testu działa też na stronie lokalizacji.
- `app/modules/workspace/static/index.js` podzielony na 9 części (`base`, `probes`, `live`, `now`, `location`, `devices`, `forms`, `actions`, `index`); usunięty martwy kod dawnego Przeglądu, zmienny stan strony w jednym obiekcie `S`. Treść wszystkich stron w obu rolach porównana przed i po: bez różnic. Test pilnuje, że każda funkcja brana przez część z `W` jest gdzieś udostępniona.
- Bez migracji, bez zmian w API i w sondzie.

## 1.14.0 — nowy panel, etap C

- Strona lokalizacji `#/location/<id>/<zakładka>` (strona `location`, rodzic: Lokalizacje): nagłówek ze stanem (Przyjmuję, Podgląd wszystkich kamer) i zakładki Kamery, Sonda, Rejestrator (gdy jest), Historia i SLA (incydenty miejsca i średnia dostępność za 30 dni z `/reports`, liczona najwyżej co 5 minut), Ustawienia (tylko Administrator; Archiwizuj pod „Więcej”). „Otwórz” w całym panelu prowadzi tutaj.
- Lokalizacje: jedna lista wierszy od miejsc z problemem, polskie sortowanie (`localeCompare('pl')`); przyciski Serwis, Alarmy, Edytuj są w zakładce Ustawienia.
- Urządzenia (Ustawienia): tabela nazwa, lokalizacja, typ, stan z filtrem listy; nazwa otwiera zakładkę miejsca.
- Sondy: stan opisuje tylko zdrowie sondy (łączność, zegar, kolejka, dysk, tempo); awarie kamer są w stanie lokalizacji.
- Nazwy rejestratorów bez powtórzeń („Rejestrator Rejestrator”).
- `sdk.heading(tytuł, opis)` w powłoce: strona o jednej rzeczy podaje jej nazwę w tytule i ścieżce.
- Incydenty miejsca (przycisk Przyjmuję, historia) liczone po `location_ids`, jak na ekranie Teraz, więc obejmują incydenty sondy obsługującej kilka miejsc.
- Zakładki to nawigacja (`aria-current`); po wyborze fokus zostaje na wybranej zakładce. Otwarcie zakładki Sonda lub ekranu sondy zostawia tę sondę rozwiniętą na stronie Sondy.
- Bez migracji, bez zmian w API i w sondzie.

## 1.13.0 — nowy panel, etap B

Na podstawie audytu panelu (audyt_panelu.html) i zaakceptowanego podglądu (panel_nowy_podglad.html).

- Menu ma 4 miejsca (`MAIN` w `app/static/app.js`): Teraz, Lokalizacje, Raporty, Ustawienia (tylko Administrator). Pozostałe strony mają swoje miejsce nadrzędne (`PARENT`, `SETTINGS`), które jest podświetlone, a ścieżka u góry prowadzi z powrotem. Na telefonie menu jest paskiem na dole ekranu.
- Ekran Teraz (dawny Przegląd): podsumowanie jednym zdaniem i karta dla każdej lokalizacji z awarią lub uwagą — powód, od kiedy, kto przyjął, przyciski Przyjmuję (przyjmuje wszystkie otwarte incydenty tej lokalizacji) i Otwórz. Lokalizacje „Do dokończenia” i działające są zwinięte. Liczba lokalizacji z awarią przy pozycji Teraz w menu.
- Widżet „Otwarte incydenty” usunięty (karty Teraz pokazują to samo); widżet centrali pokazuje się tylko przy problemie.
- Ustawienia: spis stron administracji w sekcjach Instalacje, Ludzie i powiadomienia, Monitoring, Centrala.
- Jedna skala stanów z kształtem (kwadrat, trójkąt, kółko, kółko przerywane): Awaria, Uwaga (dawniej „Do sprawdzenia”), Do dokończenia, Działa; działające bez koloru.
- Telefon: cele dotyku min. 44 px, „Moje powiadomienia” mieści się w 375 px.
- Bez migracji, bez zmian w API i w sondzie.

## 1.12.1

- Poprawka z audytu panelu: sonda połączona z centralą, ale z problemem działania (zegar, mało miejsca, zaległa lub pełna kolejka, odrzucone wyniki, testy nie nadążają, przegrzanie), zmienia stan swoich lokalizacji na „Do sprawdzenia” z powodem. Wcześniej panel sprawdzał tylko zegar i pełną kolejkę, a Użytkownik nie widział żadnego z tych problemów.
- Jedna reguła dla alarmu „Problem działania sondy” i dla panelu (`app/kernel/probe_health.py`); `/probes` i `/probes/brief` podają same słowa (`health_issues`), bez szczegółów sondy.
- Lista Lokalizacje używa tej samej oceny co Przegląd zamiast własnego „Sprawdź kamery” / „Wszystko działa”.
- Bez migracji i bez zmian w sondzie.

## 1.12.0 i sonda 1.6.0

- Sonda 1.6.0 dołącza do raportu co 30 sekund skrót stanu strażnika sieci: fazę, początek utraty routera, ostatni krok i do 10 ostatnich kroków z czasem. Tylko znane słowa i znaczniki czasu, nic więcej z pliku strażnika. Sonda wysyła go dopiero, gdy centrala potwierdzi, że go przyjmuje (`accepts_netwatch`), więc kolejność aktualizacji nie ma znaczenia. Błąd odczytu nigdy nie zatrzymuje raportu.
- Centrala 1.12.0 zapisuje ten stan i pokazuje go w panelu (wiersz „Strażnik sieci” w liście kontrolnej sondy, te same opisy co na ekranie sondy) oraz w Telegramie w /sondy. Strażnik, który przestał pisać, jest pokazywany jako „nie działa”.
- Bez migracji.

## 1.11.0

- Bot Telegram według roli. Menu poleceń w rozmowie zależy od roli osoby i zmienia się po zmianie roli. Polecenia administratora wpisane przez Użytkownika są odrzucane i zapisywane w Dzienniku (`access.denied`, raz na 10 minut dla polecenia).
- Dla wszystkich: /ustawienia (rodzaje alarmów, przypomnienia, próg, godziny ciszy włącz/wyłącz, tryb e-maila; te same zasady co w panelu), /lokalizacja (stan jednej lokalizacji) i „Testuj teraz” przy kamerze, z potwierdzeniem; przycisk „Testuj teraz” także pod alarmem kamery.
- Tylko administrator: /przerwa (przerwa serwisowa lokalizacji na 1 godzinę, 4 godziny albo do rana, z potwierdzeniem i przyciskiem zakończenia), /sondy i /system (tylko odczyt).
- Restart i aktualizacja sondy, konta, kamery, rejestratory, kanały i konfiguracja pozostają wyłącznie w panelu.
- Rola i lokalizacje sprawdzane przy każdym kliknięciu; najwyżej 12 zmian na minutę z jednej rozmowy; zmiany z Telegrama zapisywane w Dzienniku z dopiskiem „(Telegram)”.
- Bez migracji.

## 1.10.0

- Nowy ekran Moje powiadomienia dla każdego konta; administrator otwiera go dla dowolnej osoby (Użytkownicy → Powiadomienia). Bez zapisanych ustawień wszystko działa jak dotąd.
- Kanały: Telegram i push włączane osobno; e-mail na bieżąco, jako podsumowanie dzienne o 7:00 albo wyłączony. Push można włączyć na własnym telefonie, a swój kanał wysłać testowo lub usunąć.
- Rodzaje alarmów: awaria sondy lub lokalizacji, kamery, rejestratory, powroty do działania, sprawy systemowe (tylko administrator). Administrator zawsze dostaje awarie sond i lokalizacji, także w godzinach ciszy i podczas wstrzymania; nie da się zapisać ustawień, po których żaden administrator nie dostawałby ich żadnym kanałem.
- Przypomnienia: jak w centrali, wyłączone, co 30 minut, co godzinę albo co 4 godziny. Próg: alarm od razu, po 5 lub po 15 minutach; krótsze przerwy tylko w panelu i w podsumowaniu.
- Godziny ciszy (domyślnie 22–7, wyłączone): w tym czasie przychodzi tylko awaria sondy lub lokalizacji, reszta po ciszy, jeśli awaria trwa. „Wstrzymaj wszystko” na 1 godzinę, 4 godziny albo do rana, w panelu i w Telegramie (/cisza).
- Użytkownik może zawęzić powiadomienia do części swoich lokalizacji, nigdy rozszerzyć.
- Podgląd na ekranie: ile wiadomości przyszło w ostatniej dobie i ile byłoby z nowymi ustawieniami.
- Migracja 0017: tabela `notification_preferences` (jeden wiersz na osobę, tylko dodanie).

## 1.9.0

- Dwie role kont: Administrator ma dostęp do wszystkiego; Użytkownik widzi tylko lokalizacje wybrane przez administratora (przegląd, lokalizacje, kamery, incydenty, raporty SLA, podgląd obrazu) i może w nich przyjąć lub wyciszyć alarm, dodać notatkę i uruchomić test kamery. Nie zmienia instalacji, sond, kont ani powiadomień.
- Każdy adres panelu jest domyślnie tylko dla administratora; Użytkownik dostaje się wyłącznie do wypisanej listy adresów, każdy ograniczony do jego lokalizacji. Próba wejścia gdzie indziej jest odrzucana i zapisywana w Dzienniku (`access.denied`).
- Nowy ekran Użytkownicy: dodawanie osób, zmiana roli i lokalizacji, wyłączanie kont, nowe hasło tymczasowe (pokazywane raz, do zmiany przy pierwszym logowaniu), osoby tylko z powiadomieniami (bez konta w panelu). Ostatniego administratora nie można odebrać ani wyłączyć. Zmiana roli lub wyłączenie konta wylogowuje tę osobę.
- Powiadomienia i bot Telegram trzymają się zakresu osoby: Użytkownik dostaje alarmy i widzi /stan oraz /alarmy tylko ze swoich lokalizacji; sprawy systemowe (kopie bazy, nieudane logowania) tylko administratorzy. Użytkownik dostaje tylko alarmy przypisane do jego lokalizacji; awaria sondy stojącej w innej lokalizacji (także gdy ta sonda testuje i jego lokalizację) trafia do administratorów, bo jej treść wymienia inne miejsca i klientów. Administrator tworzy odbiorców i link do Telegrama dla wybranej osoby.
- Migracja 0016: kolumny roli, nazwy, dostępu do panelu, obowiązku zmiany hasła i ostatniego logowania w `operators` oraz tabela `operator_locations`. Istniejące konta stają się administratorami.

## 1.8.0

- Kilka awarii w jednej lokalizacji (awarie należne w tej samej chwili, przypomnienia i powroty w ciągu 2 minut) przychodzi jako jedna wiadomość z listą urządzeń. Pojedyncza awaria wygląda jak dotąd, z przyciskami w Telegramie.
- Wyniki, które sonda zebrała w czasie, gdy centrala jej nie widziała, nie otwierają już nowych alarmów kamer; brak świeżych pomiarów liczy się od powrotu sondy. Usuwa to falę alarmów i powrotów po powrocie sondy (18.12).
- Pierwsze przypomnienie 30 minut po wysłaniu alarmu (nie od wstecznie ustalonego początku awarii), potem co 1, 2 i 4 godziny; przypomnienia jednej lokalizacji należne w ciągu 15 minut idą razem.
- Oznaczenie PILNE godzinę po wysłaniu alarmu bez przyjęcia (było: 30 minut od początku awarii).
- Brak kopii bazy poza serwerem zgłaszany raz w tygodniu; inne problemy kopii jak dotąd raz na dobę.

## Sonda 1.5.2

- Ekran sondy pokazuje stan strażnika sieci: „czuwa”, kroki przywracania łącza (ponowne połączenie, restart sieci, restart sondy) i ostatni wykonany krok. Gdy strażnik działa lub przestał odpowiadać, wiersz trafia do „DO SPRAWDZENIA”. Bez strażnika wiersza nie ma.

## Sonda 1.5.1

- Pierwsza wersja wgrana z panelu (próba aktualizacji zdalnej). Program bez zmian względem 1.5.0; w paczce jest też plik strażnika sieci, którego program nie używa.

## Sonda: strażnik sieci (`deploy/install-probe-netwatch.sh`)

- Osobna usługa root `cctv-probe-netwatch`. Działa, gdy sonda od 3 minut nie ma kontaktu z centralą i nie odpowiada jej własny router, czyli zawiodło łącze samej sondy.
- Kroki, każdy raz na jedną utratę łącza: po około 5 minutach ponowne połączenie interfejsu, po 9 restart NetworkManagera, po 15 restart sondy. Restart sondy najwyżej raz na 6 godzin i nigdy w pierwszych 20 minutach po starcie.
- Strażnik nic nie robi, gdy router odpowiada (awaria centrali albo internetu), gdy router nigdy nie odpowiedział na ping, gdy program sondy nie działa, i w trakcie aktualizacji sondy. Nie zmienia żadnych ustawień sieci.
- Centrala bez zmian. Instalacja jednorazowa, na miejscu, razem z sondą 1.5.0.

## 1.7.0 (agent 1.5.0)

- Aktualizacja programu sondy z panelu: menu sondy, „Aktualizacja programu”. Panel pokazuje wersję sondy, dostępną wersję i wynik ostatniej aktualizacji; każde zlecenie trafia do dziennika zmian.
- Paczkę podpisuje kluczem Ed25519 skrypt `scripts/agent_package.py`, uruchamiany przez roota przy wdrożeniu. Klucz prywatny czyta tylko root; usługi centrali i panel go nie widzą.
- Sonda pobiera paczkę przez swoje połączenie z certyfikatem i sprawdza podpis. Instaluje ją osobna usługa root (`cctv-probe-update`), która sprawdza podpis ponownie kluczem publicznym, którego program sondy nie może zmienić. Podmienia tylko katalog `agent/`, nigdy systemu, usług ani konfiguracji. Starszej ani tej samej wersji nie zainstaluje.
- Gdy nowa wersja nie połączy się z centralą w 150 s, albo instalacja przerwie się po przełączeniu (także zanikiem zasilania), usługa wraca do poprzedniej. Zostają dwa wydania: bieżące i poprzednie. Wynik (np. „zainstalowano”, „wrócono do poprzedniej”) widać w historii poleceń.
- Jednorazowo, na miejscu: `sudo bash deploy/install-probe-update.sh update-signing.pub` z sondą w wersji 1.5.0. Agent 1.5.0 zawiera zmiany z 1.4.3.
- Wersja programu sondy na karcie sondy w panelu i na początku dolnego wiersza ekranu sondy (wcześniej ekran ją obcinał).
- Bez migracji: polecenie `ota_update` było już w bazie. Kolejność: centrala, potem sonda.

## 1.6.1 (agent 1.4.3)

- Alarm „kamera nie odpowiada” i „brak obrazu” po dwóch nieudanych testach z rzędu. Sonda powtarza nieudany test po 3 sekundach, więc prawdziwa awaria i tak trafia do alarmów w kilkanaście sekund. Gdy powtórki brak, alarm otwiera się po minucie.
- Kamery lokalizacji tracą łączność razem (okno: interwał testów, minuta zapasu i 20 sekund na kamerę), a sonda łączy się z centralą: jeden alarm o sieci lokalnej sondy zamiast osobnego dla każdej kamery. Kamery, które nie działały już wcześniej, nie przeszkadzają. Druga kamera bez łączności czeka z alarmem, aż wyjaśni się, czy to cała lokalizacja, najdłużej jedno okno.
- Ustawienie lokalizacji „liczba prób stanu nieznanego” zostaw na co najmniej 3: sonda robi teraz dwie próby na test.
- Wiadomość „krótka przerwa” nie przychodzi, gdy przerwa trwała krócej niż 3 minuty, a o awarii nikogo nie powiadomiono.
- Pojedynczy stan nieznany czeka na następny test. Sonda powtarza też test o nieznanym wyniku.
- Wynik testu zapisuje krótki kod powodu, np. `frame_timeout` albo `onvif_timeout:GetStreamUri`. Tylko kody, nigdy tekst z RTSP.
- Bez migracji. Kolejność: centrala, potem sonda. Powrót do 1.6.0 bez zmian w bazie.

## Agent 1.4.2

- Komunikaty systemu wypisywane na konsoli przy starcie nie zostają już na ekranie sondy. Duża czcionka wczytuje się także po późniejszym włączeniu monitora. Centrala bez zmian.

## 1.6.0 (agent 1.4.0)

- Nowy ekran sondy (docs/EKRAN_SONDY.md): pasek stanu, cztery duże liczby, problemy z radą na górze, nazwy kamer. Długa lista przewija się sama.
- Poprawka: rejestrator usunięty w panelu był na ekranie sondy jeszcze do 30 minut, pod starą nazwą lokalizacji.
- `deploy/setup-probe-appliance.sh`: ekran startowy IT-BLUE CCTV, start bez pulpitu i odinstalowanie pulpitu.
- Bez migracji. Kolejność: centrala, potem sonda. Nowy ekran na starej centrali nie ma podglądu w panelu.
- Powrót do 1.5.0: najpierw sonda, potem centrala. Baza bez zmian.

## 1.5.0 (agent 1.3.0)

- Import kamer z rejestratora: lista kanałów, jedno wspólne konto kamer, kontrola najpierw jednej kamery (docs/REJESTRATORY.md).
- Rejestrator na ekranie sondy i w zakładce Sondy: połączenie, nagrywanie, dysk, ostatnia próba odtworzenia.
- Jedna sonda może obsługiwać kilka lokalizacji. Kamery i rejestratory są wtedy pogrupowane.
- Migracja 0015: nowa tabela `probe_extra_locations`. Nie zmienia dotychczasowych danych.
- Kolejność: migracja, centrala, potem sonda. Starsza sonda działa, ale nie pokazuje rejestratora ani grup.
- Powrót do 1.4.0: bez zmian w bazie, ale dodatkowe lokalizacje przestają być sprawdzane (docs/SERWER.md).

## 1.4.0 (agent 1.2.0)

- Kontrola rejestratora BCS Point: nagrywanie kanałów, ostatnie nagranie, dni archiwum, dyski, SMART, zegar i próba odtworzenia.
- Kanał łączy się z kamerą po adresie IP; można to zmienić ręcznie albo przestać pilnować kanału.
- Nowe alarmy rejestratora (docs/REJESTRATORY.md). Ostrzeżenia przypominają się raz na dobę.
- Migracja 0014: tabela `recorder_channels`, nowe kolumny w `recorders` i `incidents`, więcej przyczyn awarii. Dane zostają.
- Kolejność: migracja, centrala, potem sonda. Starsza sonda działa, ale bez nowych odczytów.
- Powrót do 1.3.0 po pierwszym alarmie rejestratora wymaga cofnięcia migracji 0014 (docs/SERWER.md).

## 1.3.0

- Ustawienia bota Telegram i poczty w panelu (Powiadomienia). Zapis zaszyfrowany, działa bez restartu, ma pierwszeństwo przed plikiem na serwerze.
- Migracja 0013: nowa tabela `notification_channels`. Nie zmienia dotychczasowych danych. Wykonaj ją przed restartem.
- Powrót do 1.2.0: tabela zostaje, ale stara wersja czyta token i pocztę tylko z pliku na serwerze.
- Usunięty skrypt `scripts.set_telegram_token`; zastępuje go panel.
- Poczta obsługuje też port 465 (SSL).

## 1.2.0

- Nowy moduł `telegram_bot`: przyciski pod alarmem, `/stan`, `/alarmy`, zaproszenia jednorazowym linkiem.
- Wdrożenie: najpierw nowy kod, potem `telegram_bot` w `ENABLED_MODULES` i `cctv-module@telegram_bot`. Bez zmian w bazie.
- Powrót do 1.1.0: najpierw usuń `telegram_bot` z `ENABLED_MODULES`, inaczej starsza wersja się nie uruchomi (docs/SERWER.md).
- Token bota wpisuje `scripts.set_telegram_token`. Agent sondy bez zmian (1.1.0).

## 1.1.0 (agent 1.1.0)

- Zakładka Sondy: stan jednym zdaniem, problemy na górze, szczegóły zamiast okna Diagnostyka, czynności pod „Więcej".
- Ekran sondy w panelu, wysyłany tylko podczas oglądania. Bez zapisu w bazie i bez nowych portów.
- Sonda podaje adres z sieci lokalnej, a nie z tunelu do centrali.
- Kolejność wdrożenia: centrala, potem sondy. Starsze sondy działają bez podglądu ekranu.

## 1.0.1 (agent bez zmian, 1.0.0)

- „Wykryj połączenie" przy dodawaniu kamery działa także na Pythonie 3.12 serwera (kończyło się błędem 500).

## Przed pierwszym uruchomieniem — po niezależnej kontroli

- Blokada logowania dotyczy konta i urządzenia. Nie zdradza, które konta istnieją, i nie blokuje innych urządzeń.
- Skrypt przygotowania bramy, wzory NGINX tylko na adresach prywatnych, kontrola klucza urzędu sond.
- Wpisy o nieudanych logowaniach są usuwane po 90 dniach.
- Sonda dostaje jedną odpowiedź o zmianie przypisania i podglądu zamiast dwóch osobnych.

## 1.0.0 — czysta wersja na serwer (agent 1.0.0)

- Punkt startowy. Wcześniejsza historia i próby pozostały w prywatnym archiwum.
- Sondy łączą się wyłącznie certyfikatem (`/api/v2`). Usunięto sondy na token, ich API, program i ekrany.
- Produkcja wymaga HTTPS, bazy na tym samym serwerze i bezpiecznych ustawień, inaczej się nie uruchomi.
- Nieudane logowania w dzienniku i ostrzeżenie o serii prób.
- Kopia bazy z próbnym odtworzeniem jako usługa systemd.
- Schemat bazy bez zmian: migracje 0001–0012.
