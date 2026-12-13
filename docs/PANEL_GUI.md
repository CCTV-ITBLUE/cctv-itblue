# Panel: układ i zasady rozbudowy

Panel to zwykły JavaScript bez budowania. Poniższe zasady pozwalają dokładać informacje
i funkcje bez przebudowy układu.

## Szkielet

- Menu po lewej, podzielone na grupy: **Monitoring** (Przegląd, Incydenty, Raporty),
  **Instalacje** (Klienci, Lokalizacje, Urządzenia, Sondy), **System** (Powiadomienia,
  Stan systemu, Dziennik). Strona wybiera grupę polem `group` w `sdk.page({...})`.
  Nieznana grupa trafia na koniec menu.
- Szerokość ≥ 1101 px: pełne menu. 761–1100 px: wąski pasek ikon (nazwa w `title`).
  ≤ 760 px: pasek poziomy pod logo.
- Treść: nagłówek strony, strona, stopka z czasem odświeżenia.

## Przegląd

Przegląd odpowiada na pytanie „czy jest dobrze?” w kilka sekund: baner stanu, cztery filtry,
lista lokalizacji. Obok listy są **okna** dodawane przez moduły:

```js
sdk.widget({id:'moj-modul', title:'Tytuł', order:30,
  link:{label:'Wszystkie', page:'moj-modul'},   // opcjonalnie
  async render(){ return '<p>HTML okna</p>'; }});
```

Błąd jednego okna nie psuje reszty. Okna dostają stałą ramkę, więc moduł dostarcza tylko
treść. Dane szczegółowe zostają na stronie modułu, w oknie wystarczy kilka najważniejszych wierszy.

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
