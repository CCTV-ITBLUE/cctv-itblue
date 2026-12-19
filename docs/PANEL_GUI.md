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

## Wygląd

- Kolory, odstępy, promienie i rozmiary są w `app/static/css/tokens.css`. Nowe style
  używają `var(--...)`, nie wpisanych na stałe wartości.
- Warstwy (od najsłabszej): `legacy`, `tokens`, `base`, `layout`, `components`, `pages`.
  Późniejsza warstwa wygrywa bez względu na szczegółowość selektora. Nowy kod idzie do
  `components` lub `pages`; `legacy` tylko się kurczy.
- Stan nigdy nie jest wyrażony samym kolorem: zawsze towarzyszy mu słowo lub kształt.
- Dozwolone filtry i widoki powinny mieć adres (`#/strona/wartość`), aby dało się je zapisać.

## Dostarczanie plików

Strona i moduły dostają odcisk zawartości (`?v=…`) liczony przy starcie centrali
(`app/kernel/assets.py`). Adres z właściwym odciskiem jest trzymany rok, pozostałe adresy
są sprawdzane przy każdym otwarciu. Po zmianie plików wystarczy restart centrali.
