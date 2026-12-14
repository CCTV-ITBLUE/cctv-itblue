# Codzienna obsługa

## Czas reakcji alarmów per lokalizacja

W **Lokalizacje → Alarmy** można nadpisać dla jednej lokalizacji trzy progi,
które decydują, jak szybko panel pokaże alarm dla kamer w tej lokalizacji.
Puste pole = wartość domyślna całej instalacji (ustawienia `ALARM_*`, wzór w `.env.example`).

Zanim zmienisz te wartości, poznaj trzy rodzaje statusu kamery:

1. **Jednoznaczny wynik** (`device_offline`, `auth_error`, `stream_error`) —
   sonda dostała jasną odpowiedź: brak sieci, odrzucone logowanie albo brak
   obrazu. Alarm powstaje **natychmiast po jednym** takim wyniku. Te trzy
   ustawienia na niego nie wpływają — jedyny regulator szybkości to **odstęp
   testów kamery/lokalizacji** (pole „Pełny test kamer co” w edycji lokalizacji albo
   indywidualnie dla kamery), bo to on decyduje, jak często sonda w ogóle
   próbuje.
2. **Wynik niejednoznaczny** (`unknown`) — sonda nie mogła potwierdzić ani
   awarii, ani działania (np. chwilowy timeout RTSP, nieobsługiwany sposób
   logowania, przeterminowany nonce). Żeby jeden przypadkowy zgrzyt nie
   wywołał fałszywego alarmu, system czeka, aż **oba** warunki się spełnią:
   - **Niejasnych wyników z rzędu przed alarmem** (`unknown_samples`,
     domyślnie 3, minimum 1) — ile kolejnych wyników `unknown` musi się
     powtórzyć,
   - **Minimalny czas trwania niejasnego stanu** (`unknown_after_s`,
     domyślnie 120 s, minimum 30 s) — jak długo stan `unknown` musi trwać.
3. **Brak jakiegokolwiek wyniku** (`data_stale`) — sonda żyje (ma kontakt z
   centralą), ale z jakiegoś powodu nie przysyła już wyników dla tej kamery
   (np. zawieszony proces testowy na sondzie). Regulator: **Ile cykli
   testowych ciszy przed alarmem** (`stale_intervals`, domyślnie 2, minimum
   2) — mnożnik odstępu testów kamery/lokalizacji. Przykład: odstęp 30 s ×
   mnożnik 2 = alarm po 60 s ciszy.

Mniejsze wartości = szybsze wykrycie, ale większe ryzyko fałszywego alarmu
przy jednorazowym, chwilowym zakłóceniu łącza. Do testów na jednej kamerze
laboratoryjnej rozsądny zestaw to: odstęp testów 30 s, `unknown_samples=1`,
`unknown_after_s=30`, `stale_intervals=2` (minimum dozwolone).

Nadpisanie dotyczy wyłącznie kamer w danej lokalizacji. **Nie** wpływa na
wykrycie offline samej sondy — ten próg (`PROBE_OFFLINE_AFTER_S`, domyślnie
180 s) jest globalny dla całej instalacji, bo współdzieli go jądro systemu
m.in. z `/health`.

## Testowy odczyt rejestratora

W **Urządzenia → Dodaj rejestrator** wybierz lokalizację i zapisz adres, port
ONVIF oraz dane konta. Rejestrator jest na tej samej liście co kamery.
Akcja **Odczytaj dane** zleca sondzie jednorazowy odczyt informacji o urządzeniu,
źródłach wideo, katalogu nagrań, zadaniach nagrywania i konfiguracji magazynu.
Lista pokazuje odpowiedź na każde zapytanie. Konfiguracje magazynu ONVIF
nie oznaczają fizycznych dysków. Odczyt nie zmienia ustawień urządzenia.

Przycisk **Wykryj ONVIF** sprawdza typowe porty rejestratora pod wpisanym IP.
Po zapisaniu danych konta sonda sprawdza rejestrator co pięć minut: [Kontrola rejestratora](REJESTRATORY.md).

## Jedna sonda, kilka lokalizacji

Sonda stoi w jednej lokalizacji, ale może sprawdzać też inne: Sondy → Więcej → Lokalizacje sondy.

- Sonda musi mieć dostęp do sieci tych lokalizacji, na przykład przez VPN.
- Lokalizacja ma tylko jedną sondę. Wszystkie lokalizacje jednej sondy należą do tego samego klienta.
- Urządzenia w różnych lokalizacjach tej samej sondy muszą mieć różne adresy IP. Dotyczy to kamer i rejestratorów.
- Awaria sondy to jeden alarm. Wymienia pozostałe lokalizacje i trafia też do ich odbiorców.
- Przeniesienie albo archiwizacja sondy odłącza dodatkowe lokalizacje.

## Usuwanie i ponowne dodawanie kamery

Na karcie kamery wybierz **Usuń kamerę**. Kamera znika z aktywnej listy,
a historia pomiarów zostaje zachowana. Ponowne dodanie kamery pod tym samym
IP w tej samej lokalizacji przywraca istniejący wpis. Gdy kilka kanałów
korzysta z jednego IP, wpisz ten sam port i ścieżkę RTSP co wcześniej.

## Planowany serwis lokalizacji

W panelu wybierz **Lokalizacje → Serwis → Zaplanuj serwis** i podaj przedział
czasu oraz powód. Okno obejmuje także kamery dodane później do tej lokalizacji.
W czasie okna sonda pomija testy kamer, moduł alarmów wstrzymuje nowe alarmy
kamer i sondy tej lokalizacji, a raporty SLA wyłączają nakładające się pomiary.
Z poziomu listy okien możesz zakończyć serwis wcześniej. Lista pokazuje także
wcześniej zapisane okna poszczególnych kamer.

## Alarm o odrzuconych wynikach

Alarm `probe_health` ze szczegółem `queue_quarantine` oznacza, że centrala odrzuciła część wyników sondy. Sonda nie kasuje
ich sama. Najczęstsze przyczyny to źle ustawiony zegar sondy albo wyniki zebrane poza obowiązującym harmonogramem kamery.
Sprawdź `journalctl -u cctv-probe-v2` na sondzie i usuń przyczynę, zanim wyczyścisz kolejkę.

## Zgłaszanie błędu

Podaj numer wersji, kroki, oczekiwany i rzeczywisty wynik oraz czas zdarzenia. Przy kamerze także model i status z panelu.
Nie wklejaj haseł, kluczy, plików konfiguracji ani adresów RTSP z danymi logowania.
