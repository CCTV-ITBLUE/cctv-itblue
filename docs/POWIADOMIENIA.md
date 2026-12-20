# Alarmy i powiadomienia

Wszystkie czasy przechowywane są w UTC. Panel pokazuje strefę przeglądarki,
a treść alarmu strefę lokalizacji. Alarm wymienia klienta, lokalizację, kamerę lub
sondę, polski opis przyczyny, początek, ostatni dobry pomiar i link do incydentu.

## Progi i działanie

| Sytuacja | Reguła domyślna |
| --- | --- |
| Brak kontaktu sondy | Ponad 180 s; kontrola co około 10 s |
| Brak nowych pomiarów kamery | Ponad 2 jej interwały, niezależnie od heartbeat |
| Diagnoza unknown | 3 kolejne pomiary lub utrzymywanie się przez co najmniej 120 s |
| Konflikt sondy | Osobny incydent, także gdy centrala blokuje dalsze żądania sondy |
| Sonda nigdy się nie połączyła | 10 minut od utworzenia, jeśli monitoring jest uruchomiony |
| Telemetria | Zegar poza normą, mało dysku, zaległa/pełna kolejka, kwarantanna, za długi cykl, temperatura ≥80°C |
| Przypomnienie | 30 minut po wysłaniu alarmu, potem co 1, 2 i 4 godziny, dopóki nikt nie przyjmie incydentu; przypomnienia jednej lokalizacji należne w ciągu 15 minut idą razem |
| Eskalacja | Godzinę po wysłaniu alarmu bez przyjęcia: krytyczna ważność i oznaczenie PILNE |
| Nowa wiadomość o awarii | Odczekanie 20 s, aby zebrać krótki powrót; worker wysyłki co około 5 s |
| Kilka awarii jednej lokalizacji | Awarie należne do wysłania w tej samej chwili, a przypomnienia i powroty należne w ciągu 2 minut, idą jako jedna wiadomość z listą urządzeń |
| Powrót sondy po przerwie | Wyniki zebrane przez sondę w czasie, gdy centrala jej nie widziała, i dosłane ponad 90 s po teście, nie otwierają nowych alarmów; brak świeżych pomiarów liczy się od powrotu sondy |
| Brak kopii bazy poza serwerem | Raz w tygodniu; inne problemy kopii raz na dobę |

Parametry są w `alarms/settings.py` (`ALARM_...`) i `notifications/settings.py`
(`NOTIFY_INITIAL_DELAY_S`, `NOTIFY_MAX_ATTEMPTS`). Przykłady w `.env.example`.
Eskalacja korzysta z obecnych odbiorców i ich filtrów; automatyczne przekazanie
innemu dyżurnemu według grafiku oraz SMS nie są dostępne.

Dwa potwierdzone błędy logowania RTSP nadal blokują kamerę. Sonda nie wykonuje
szybkiej dodatkowej próby dla błędu hasła. Dla problemu sieci/strumienia może
wykonać jeden dodatkowy pomiar po 3 s; pomiar jest niezależny od próbki SLA.
Wyniki wysyła osobny wątek, także podczas badania kolejnej kamery.

Dla kilku krytycznych kamer ustaw 60 s i zmierz długość cyklu. Nie obiecujemy
alarmu w minutę: czas zależy od liczby kamer, diagnostyki, łącza i dostawcy.
Długie cykle powodują ostrzeżenie sondy i mogą uniemożliwić dotrzymanie interwału.

## Serwis i powrót

- Okno serwisowe pomija testy i próbki SLA zgodnie z dotychczasową regułą.
- Już istniejąca awaria zachowuje historię. Jej otwarcie/przypomnienia czekają
  do końca serwisu; anulowanie okna budzi odroczone powiadomienia.
- Przyjęcie incydentu oznacza „zajmuję się”, nie „naprawiono”; zatrzymuje przypomnienia.
- Osobne wyciszenie ma termin. Ustawienie 0 minut wznawia odłożoną wysyłkę.
- Świeży poprawny pomiar zamyka awarię i generuje wiadomość o przywróceniu.
  Archiwizacja, wyłączenie i zmiana przyczyny nie są ogłaszane jako naprawa.
- Jeżeli usterka zakończy się przed wysłaniem pierwszego alarmu, wysyłane jest
  jedno podsumowanie „krótka przerwa”. Wiadomości o powrocie nie są wyciszane
  przez okno serwisowe; pomagają zamknąć wcześniej zgłoszoną sprawę.
- Utrata sondy opisuje utratę widoczności lokalizacji. Nie tworzymy wtedy nowych
  alarmów stale dla każdej kamery, a oczekujące alarmy kamer są odraczane.

## Uruchomienie kanałów

Bota Telegram i pocztę ustawia się w panelu: **Powiadomienia**, **Ustawienia kanałów**. Panel sprawdza dane przed
zapisem, trzyma je zaszyfrowane kluczem Fernet i nigdy nie pokazuje sekretów. Zmiana działa bez restartu i ma
pierwszeństwo przed plikiem na serwerze. „Odłącz” wyłącza odbiorców danego kanału. Zmiana na innego bota także,
bo nowy bot może pisać tylko do osób, które go uruchomiły.

Plik na serwerze jest potrzebny tylko dla kluczy push. Na Ubuntu uruchom interaktywny kreator, który nie pokazuje sekretów:

```sh
.venv/bin/python -m scripts.configure_notifications --output notifications.env
sudo install -o root -g cctv -m 640 notifications.env /etc/cctv-notifications.env
sudo systemctl restart cctv-api cctv-module@notifications
```

Usuń roboczy plik tylko po bezpiecznym przeniesieniu i zachowaniu kopii.
Jednostki systemd automatycznie wczytują opcjonalny plik powiadomień.
Do uruchamiania poza systemd można przenieść ustawienia do prywatnej konfiguracji
aplikacji. Nie przesyłaj tych plików przez czat ani nie commituj ich do Git.

Kreator pyta o stały adres HTTPS, SMTP STARTTLS na 587, opcjonalny token Telegrama
i generuje klucze VAPID Web Push. Domena może być osiągalna przez VPN; sonda
oraz telefon muszą mieć do niej dostęp. Sam program nie rozwiązuje CGNAT.

W panelu **Powiadomienia**:

1. Dodaj e-mail albo wybierz „Połącz Telegram” (opis niżej).
2. Opcjonalnie wybierz lokalizację i minimalną ważność. Puste pole oznacza
   wszystkie lokalizacje. API obsługuje też listę wielu lokalizacji.
3. Na telefonie wybierz „Włącz push na tym urządzeniu” i udziel zgody.
4. Wyślij test, sprawdź historię prób oraz rzeczywisty odbiór na telefonie.
5. Dodaj drugi kanał jako rezerwowy. Zapisz, który kanał ma odbierać alarmy nocą.

Na Androidzie korzystaj z obsługującej push przeglądarki i dodaj panel do ekranu
głównego. Na iOS Web Push wymaga aplikacji dodanej do ekranu głównego i wspieranej
wersji systemu. Odbiór przy zablokowanym ekranie trzeba sprawdzić na danym telefonie.
Wiadomości push mają pilność `high` i czekają na wyłączony telefon do 24 godzin.
Nowy odbiorca dostaje trwające awarie, ale nie przerwy zakończone przed jego dodaniem.
Service worker nie buforuje danych kamer, sesji ani incydentów offline.

Opis klienta i lokalizacji przechodzi przez wybraną usługę SMTP/push/Telegram
oraz może być widoczny na ekranie blokady. Nie wysyłamy haseł, tokenów ani obrazu.
Web Push akceptuje tylko skonfigurowane domeny usług push, bez przekierowań.

## Bot Telegram

Załóż bota u @BotFather (`/newbot`) i wklej token w panelu: **Ustaw bota**.

„Połącz Telegram” w panelu tworzy link dla jednej osoby. Działa raz, przez godzinę; w bazie jest tylko jego skrót.
Bot odpowiada wyłącznie w rozmowie prywatnej osobom z listy odbiorców, w zakresie ich lokalizacji, dopóki
operator, który je dodał, jest aktywny. „Wyłącz” przy odbiorcy odbiera dostęp od razu.

- Przyciski pod alarmem: „Przyjmuję”, „Wycisz na godzinę”, „Wznów powiadomienia”. Wpis w dzienniku ma nazwę osoby.
- `/stan` i `/alarmy` nie podają adresów IP, haseł ani nazw klientów. Nazwę klienta można też ukryć w samych alarmach.
- Centrala sama pyta Telegram o wiadomości (`getUpdates`), więc nie otwiera portu i nie używa webhooka.
- Nieudane logowania (nazwy kont, adresy) i stan kopii bazy dostaje tylko osoba, dla której to zaznaczysz.
- Kto zablokuje bota, zostaje wyłączony z listy odbiorców.
- Grupę można dodać tylko przez API (`chat_id`). Dostaje alarmy bez przycisków.

## Próbny alarm i wynik wysyłek

W Ustawieniach lokalizacji Administrator wysyła próbny alarm. Dostają go ci sami ludzie
i tymi samymi kanałami co prawdziwą awarię sondy tej lokalizacji, według swoich ustawień:
opóźnienie, pauza i serwis działają tak samo, a cisza nocna nie wstrzymuje jej, tak jak nie
wstrzymuje awarii sondy. Tytuł zaczyna się od „PRÓBA ALARMU”. Próba nie łączy się
z prawdziwymi alarmami w jedną wiadomość i nie wysyła przypomnień. Przyjęcie (w panelu albo
przyciskiem w Telegramie) zapisuje, kto i kiedy przyjął, ale nie przerywa wysyłki do
pozostałych; próba kończy się po 10 minutach. Nie wysyła wiadomości o powrocie, nie wchodzi do podsumowania dnia ani do
SLA (SLA liczy się z pomiarów kamer, nie z incydentów).

Przy każdym incydencie Administrator widzi, komu poszło powiadomienie: kanał, stan, po ilu
sekundach od początku awarii i powód pominięcia (np. kanał wyłączony w ustawieniach osoby).

## Kanał, który przestał działać

Zablokowany bot albo unieważniony push wyłącza kanał sam. Od wersji 1.16.0 jego właściciel
dostaje wtedy, najwyżej raz na dobę, wiadomość „KANAŁ POWIADOMIEŃ NIE DZIAŁA” pozostałymi
kanałami, a ekran Teraz pokazuje ten kanał nad kartami przez 7 dni. To samo dotyczy kanału,
który zostaje włączony, ale nie dostarcza (odrzucone wiadomości, wyczerpane próby).

## Alarmy obrazu

Zakrycie i obrócenie kamery mogą oznaczać sabotaż, więc idą od razu: bez 20-sekundowego
wstrzymania, z pominięciem ciszy nocnej i własnego opóźnienia osoby. Administrator dostaje je
zawsze, Użytkownik według rodzaju „kamery” i swoich lokalizacji. Tytuł zaczyna się od
„ZAKRYCIE KAMERY” albo „KAMERA OBRÓCONA”, a początek jest podany co do sekundy. Zamrożony
obraz to zwykła awaria kamery, rozmazany obraz to ostrzeżenie z przypomnieniem raz na dobę.

## Próby wysyłki

Każdy odbiorca otrzymuje osobną pozycję kolejki. Błąd jednej wysyłki nie wycofuje
sukcesu innej. Domyślnie najwyżej 20 prób, opóźnienie rośnie od 15 s do 1 h;
trwały błąd trafia od razu do stanu wymagającego interwencji. Panel pozwala
ponowić albo anulować wiadomość, zachowując historię prób. Uszkodzenie procesu
po doręczeniu, ale przed zapisem sukcesu, nadal może skutkować duplikatem.

`ALERT_EMAIL` pozostaje obsługiwany jako globalny odbiorca konfiguracji. Nowe
wdrożenie powinno tworzyć odbiorców w panelu, aby przypisać je do konkretnego operatora. Globalny odbiorca i jego historia
są widoczne dla wszystkich operatorów. Adres kontaktowy klienta sam nie staje się odbiorcą alarmów.

`/health` będzie zdegradowane, gdy brakuje odbiorcy/kanału/adresu HTTPS,
worker nie pracuje albo wysyłki utknęły. `/health/live` bada tylko API i bazę.
Niedostępność samej centrali musi wykrywać osobny watchdog.

Dokumentacja dostawców: [MDN Push API](https://developer.mozilla.org/en-US/docs/Web/API/Push_API),
[MDN PWA](https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/Guides/Making_PWAs_installable),
[pywebpush](https://github.com/web-push-libs/pywebpush),
[Telegram Bot API](https://core.telegram.org/bots/api#sendmessage).
