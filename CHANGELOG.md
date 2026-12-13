# Zmiany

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
