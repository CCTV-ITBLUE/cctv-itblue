# Panel: układ i zasady rozbudowy

Panel to zwykły JavaScript bez budowania. Poniższe zasady pozwalają dokładać informacje
i funkcje bez przebudowy układu.

## Szkielet

- Menu ma 4 miejsca (`MAIN` w `app/static/app.js`): **Teraz**, **Lokalizacje**, **Raporty**,
  **Ustawienia** (tylko Administrator). Pole `group` w `sdk.page({...})` nie tworzy już
  pozycji menu. Strona podrzędna ma miejsce nadrzędne: `PARENT` (np. Incydenty → Teraz)
  albo sekcję na stronie Ustawienia (`SETTINGS`); nieznana strona trafia do Ustawień,
  sekcja „Inne”. Ścieżka u góry prowadzi z powrotem do miejsca nadrzędnego.
- „Moje powiadomienia” są przy nazwie konta, nie w menu.
- Szerokość ≥ 1101 px: pełne menu. 761–1100 px: wąski pasek ikon (nazwa w `title`).
  ≤ 760 px: pasek na dole ekranu, przyciski co najmniej 44 px.
- `sdk.navCount(id, n)` pokazuje liczbę przy pozycji menu (Teraz: lokalizacje z awarią).

## Teraz

Teraz odpowiada na pytanie „co wymaga uwagi?”: jedno zdanie podsumowania, karta dla każdej
lokalizacji z awarią lub uwagą (powód, od kiedy, kto przyjął, Przyjmuję, Otwórz), a
lokalizacje „Do dokończenia” i działające zwinięte do jednej linii. Stany mają kształt i słowo,
nie tylko kolor: Awaria (kwadrat), Uwaga (trójkąt), Do dokończenia (kółko przerywane),
Działa (kółko, bez koloru).

Pod kartami są **okna** dodawane przez moduły; okno, które zwraca pusty tekst, jest ukryte:

```js
sdk.widget({id:'moj-modul', title:'Tytuł', order:30,
  link:{label:'Wszystkie', page:'moj-modul'},   // opcjonalnie
  async render(){ return problem ? '<p>HTML okna</p>' : ''; }});
```

Błąd jednego okna nie psuje reszty. Okno pokazuj tylko wtedy, gdy jest coś do zrobienia.

## Gdzie jest kod strony

| Strona | Plik |
| --- | --- |
| Powłoka: menu, nagłówek, ścieżka, wyszukiwanie list | `app/static/app.js` |
| Teraz, stan lokalizacji | `app/modules/workspace/static/now.js` |
| Strona lokalizacji (zakładki) | `app/modules/workspace/static/location.js` |
| Lokalizacje, Urządzenia, karty kamer i rejestratorów, okno „Obraz” | `app/modules/workspace/static/devices.js` |
| Sondy, stan sondy, ekran sondy, zużycie internetu, zasoby sondy | `app/modules/workspace/static/probes.js` |
| Podgląd na żywo | `app/modules/workspace/static/live.js` |
| Formularze (dodawanie, edycja, potwierdzenia) | `app/modules/workspace/static/forms.js` |
| Przyciski (`data-action`) modułu workspace | `app/modules/workspace/static/actions.js` |
| Wspólny stan i dane modułu workspace | `app/modules/workspace/static/base.js` |
| Rejestracja stron workspace, Klienci, tytuły, opisy | `app/modules/workspace/static/index.js` |
| Incydenty | `app/modules/alarms/static/index.js` |
| Raporty SLA | `app/modules/reports/static/index.js` |
| Kanały powiadomień | `app/modules/notifications/static/index.js` |
| Stan centrali | `app/modules/operations/static/index.js` |
| Użytkownicy | `app/static/users.js` |
| Moje powiadomienia | `app/static/mine.js` |

Części modułu workspace to moduły ES. `index.js` wywołuje ich `install(W, sdk)` po kolei;
każda część kładzie swoje funkcje na wspólnym obiekcie `W` i woła funkcje innych części
przez `W` w chwili użycia, więc kolejność instalacji nie ma znaczenia dla wywołań. Zmienny
stan strony jest w `S` (`base.js`). Nowa funkcja potrzebna w innej części trafia do
`Object.assign(W, {...})` na końcu swojej części; test `test_workspace_parts_are_wired`
wykryje brak.

Strona z własnym polem wyszukiwania oznacza formularz `data-own-search`; powłoka nie
dodaje wtedy swojego. Każda strona ma opis jednym zdaniem (`description`). Działania
nieodwracalne (archiwizacja, usunięcie) są pod „Więcej” albo w oknie potwierdzenia, nigdy
obok „Edytuj” jako zwykły przycisk.

## Wygląd

- Kolory, odstępy, promienie i rozmiary są w `app/static/css/tokens.css`. Nowe style
  używają `var(--...)`, nie wpisanych na stałe wartości.
- Warstwy (od najsłabszej): `legacy`, `tokens`, `base`, `layout`, `components`, `pages`.
  Późniejsza warstwa wygrywa bez względu na szczegółowość selektora. Nowy kod idzie do
  `components` lub `pages`; `legacy` tylko się kurczy.
- Stan nigdy nie jest wyrażony samym kolorem: zawsze towarzyszy mu słowo lub kształt.
- Tekst treści ma co najmniej 13 px; mniejsze (12 px) są tylko krótkie etykiety: odznaki,
  nagłówki tabel, stopka.
- Dozwolone filtry i widoki powinny mieć adres (`#/strona/wartość`), aby dało się je zapisać.

## Dostarczanie plików

Strona i moduły dostają odcisk zawartości (`?v=…`) liczony przy starcie centrali
(`app/kernel/assets.py`). Adres z właściwym odciskiem jest trzymany rok, pozostałe adresy
są sprawdzane przy każdym otwarciu. Po zmianie plików wystarczy restart centrali.
