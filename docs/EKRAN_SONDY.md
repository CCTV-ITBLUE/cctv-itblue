# Ekran sondy na konsoli

Sonda (Raspberry Pi) pokazuje swój stan na podłączonym monitorze. To zwykły program tekstowy
(`python -m agent.screen`, biblioteka `curses`): bez serwera WWW, bez nowych portów, tylko do odczytu.

## Jak to działa

- Agent (`cctv-probe-v2`) co 5 s zapisuje migawkę stanu do `/run/cctv-probe-v2/status.json`
  (plik 0640, grupa `cctv-probe`, zapis atomowy). Pola są wybierane pojedynczo (`agent/status.py`,
  `CertificateProbe.status_snapshot`). Nie trafiają tam hasła kamer, tokeny, klucze ani ścieżki RTSP.
- Ekran (`cctv-probe-screen`) działa jako osobny użytkownik `cctv-screen`, czyta tylko migawkę
  i liczniki systemu (`/proc`, `/sys`). Nie ma dostępu do `/var/lib/cctv-probe-v2` (klucz, certyfikat,
  kolejka) ani do `/etc/cctv-probe-v2.ini`.
- Gdy migawka jest starsza niż 30 s albo jej brak, ekran pokazuje „AGENT NIE DZIALA”.

## Co widać

1. Kolorowy pasek stanu: WSZYSTKO DZIAŁA (tylko gdy wszystko jest sprawdzone i dobre), DZIAŁA, NIEPEŁNE DANE
   (coś czeka na test, jest w serwisie albo rejestrator nie podaje danych; kolor niebieski), DO SPRAWDZENIA (liczba spraw), BRAK ŁĄCZNOŚCI, CZEKA NA DODANIE
   (z dużym kodem porównania), BEZ LOKALIZACJI, USUNIĘTA, CERTYFIKAT WYGASŁ, ZEGAR ROZSTROJONY, AGENT NIE DZIAŁA
   albo URUCHAMIANIE (do 150 s po włączeniu urządzenia).
2. Cztery duże liczby: działające kamery, nagrywane kanały, opóźnienie centrali w ms i temperatura sondy.
3. DO SPRAWDZENIA: tylko to, co nie działa, zawsze z radą. Gdy wszystko działa, tej części nie ma.
4. Urządzenia według lokalizacji, najpierw lokalizacje z problemem. Przy kamerze jest nazwa, adres, wynik i czas testu.
   Gdy lista się nie mieści, strony zmieniają się same co 12 s.
5. Stan samej sondy (sieć, zegar, certyfikat, dane) i ostatnie zdarzenia, jeśli jest miejsce.

Widok `Kamery` (klawisz 2) ma etapy testu Ping, Port, Hasło i Obraz, a `Dziennik` (3) ostatnie paczki z wynikami.
Centrala podaje sondzie listę rejestratorów, które nadal istnieją, więc usunięty znika z ekranu w około minutę.

W panelu, w zakładce **Sondy**, widok **Stan** pokazuje te same nazwy wierszy i przerwy w łączności,
a widok **Ekran sondy** ten sam ekran na żywo. Treść rad przy kamerach jest wspólna: `agent/hints.py`.

Usługa ustawia na konsoli czcionkę `Uni2-TerminusBold32x16` (polskie znaki). Na monitorze 2560×1440
daje to 160×45 znaków. Bez tej czcionki ekran działa z czcionką systemową. Opcja `--ascii` usuwa
polskie znaki.

Klawisze (opcjonalne, ekran działa bez klawiatury): `1` Stan, `2` Kamery, `3` Dziennik, `4` Sieć,
`c` test połączeń z centralą i kamerami (tylko adresy z migawki). Na konsoli (`--kiosk`) nie ma klawisza
wyjścia i ekran nie wygasa. Zdalnie: `python -m agent.screen` przez SSH (`q` kończy, `--once` drukuje
jeden ekran tekstem).

## Podgląd w panelu

Panel pyta centralę co 3 s. Centrala budzi sondę przez jej stałe połączenie (`wait`, pole `screen`), a sonda wysyła
gotowe linie tekstu (`POST /api/v2/probes/screen`) na osobnym połączeniu. Kończy, gdy przez 15 s nikt nie ogląda. Panel sam zatrzymuje podgląd po 5 minutach.
Centrala trzyma w pamięci tylko ostatni obraz każdej sondy. Zawsze jest to widok `Stan`, niezależnie od klawiszy
naciśniętych na sondzie. Ruch liczy się do „Podgląd i zdjęcia".

## Instalacja i cofnięcie

```bash
sudo bash deploy/install-probe-screen.sh            # instaluje usługę i zastępuje getty@tty1
sudo bash deploy/install-probe-screen.sh --remove   # przywraca zwykłe logowanie na konsoli
```

Instalator dodaje agentowi `RuntimeDirectory=cctv-probe-v2` i restartuje go. SSH nie jest zmieniane.
Nowe wydanie agenta kładzie się w `/opt/itblue-probe-v2/releases/agent-<wersja>` i przełącza dowiązanie
`current`; poprzednie wydania zostają do cofnięcia.

## Sonda bez pulpitu

`deploy/setup-probe-appliance.sh` zmienia Raspberry Pi z pulpitem w urządzenie, które startuje od razu do ekranu sondy.
Skrypt sam niczego nie uruchamia ponownie. Rób to etapami, najlepiej gdy ktoś jest przy urządzeniu:

```bash
sudo bash deploy/setup-probe-appliance.sh --check            # tylko lista pakietów do usunięcia
sudo bash deploy/setup-probe-appliance.sh --boot             # ekran startowy i start bez pulpitu
# uruchom ponownie i obejrzyj ekran
sudo bash deploy/setup-probe-appliance.sh --remove-desktop   # odinstalowanie pulpitu
sudo bash deploy/setup-probe-appliance.sh --undo-boot        # powrót do poprzedniego startu
```

- Znika pulpit, VNC, przeglądarki, LibreOffice, KiCad, Scratch, drukowanie i Bluetooth. Pliki w `/home` zostają.
- Zostają SSH, WireGuard, sieć, Docker, `ffmpeg` i terminal Raspberry Pi Connect. Skrypt przerywa pracę, gdy na liście
  do usunięcia jest coś potrzebnego sondzie.
- Poprzednie ustawienia startu i lista pakietów są w `/var/backups/itblue/appliance`. `--undo-boot` nie instaluje pulpitu;
  pakiety trzeba doinstalować z tej listy.
- Obrazy ekranu startowego są w `deploy/plymouth/itblue`.
