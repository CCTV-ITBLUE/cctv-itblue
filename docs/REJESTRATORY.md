# Kontrola rejestratora

Pełna kontrola działa z rejestratorami **BCS Point** (interfejs LAPI). Inne marki pokazują tylko, czy rejestrator odpowiada.
Sonda niczego w rejestratorze nie zmienia. Pobrany obraz sprawdza w pamięci i nie zapisuje go.

| Pytanie | Skąd wiemy | Jak często |
|---|---|---|
| Czy nagrywa? | Lista nagrań z ostatnich godzin; sam stan kanału nie wystarcza, gdy lista jest pusta | co 5 minut |
| Czy dysk jest sprawny? | Stan dysku i SMART podane przez rejestrator | co 5 minut |
| Czy nagranie da się odtworzyć? | Sonda odczytuje klatkę z nagrania przez RTSP | każdy kanał co 6 godzin |
| Z ilu dni są nagrania? | Kalendarz nagrań kanału | razem z próbą odtworzenia |

## Kiedy powstaje alarm

| Alarm | Warunek |
|---|---|
| Obraz nie jest nagrywany | Brak nagrania od 15 minut, a przy nagrywaniu na ruch od doby |
| Nagrań nie da się odtworzyć | Dwie nieudane próby w odstępie 30 minut, jeśli wcześniej choć raz się udało |
| Problem z dyskiem | Błąd, brak, formatowanie lub zniknięcie dysku widzianego wcześniej |
| Brak połączenia, odrzucone logowanie | Dwa odczyty z rzędu. Po złym haśle sonda próbuje co godzinę, żeby nie zablokować konta |
| Ostrzeżenie SMART | Rejestrator podał słowo oznaczające problem. Kody liczbowe tylko pokazujemy |
| Zbyt krótkie archiwum | Co najmniej dwa dni mniej, niż ustawiono. Jeden dzień różnicy daje zwykłe nadpisywanie |
| Nie można sprawdzić nagrywania | Rejestrator przestał podawać dane, które podawał wcześniej |

- Brak odpowiedzi to „brak danych”: nie otwiera i nie zamyka alarmu.
- Gdy rejestrator twierdzi, że nagrywa, a lista nagrań jest pusta, alarm przychodzi po około 2 godzinach.
- Wyłączona kamera ma własny alarm, więc alarm nagrywania wtedy nie powstaje.
- Gdy stanie więcej niż trzy kanały naraz, przychodzi jeden alarm całego rejestratora.
- Macierzy RAID, dysków sieciowych i trybu tylko do odczytu nie oceniamy. Skutek, czyli brak nagrań, jest wykrywany.
- Pełny dysk nie jest awarią. Rejestrator nadpisuje najstarsze nagrania.

## Import kamer

Po dodaniu rejestratora panel sam otwiera listę kamer. Później służy do tego przycisk „Importuj kamery" przy rejestratorze.

- Rejestrator podaje nazwy i adresy kamer, ale nie hasła. Wspólne konto kamer wpisujesz raz, inne konto przy danej kamerze.
- Sonda najpierw sprawdza jedną kamerę. Jeśli nie potwierdzi ona wspólnego konta, pozostałe nie są sprawdzane.
- Kamera trafia do systemu dopiero po udanym logowaniu przez ONVIF i od razu łączy się z kanałem.
- Pomijane są kamery już zapisane oraz kanały ze wspólnym adresem. Trzeba je dodać albo powiązać ręcznie.
- Okno musi być otwarte do końca importu. Zamknięcie przerywa pracę, a dodane kamery zostają.

## Konto w rejestratorze

Załóż osobne konto z podglądem i odtwarzaniem, bez uprawnień administratora. Jeśli karta nie pokaże dysku,
konto prawdopodobnie nie ma prawa do jego odczytu. Sonda potrzebuje portów HTTP/ONVIF i RTSP rejestratora.
