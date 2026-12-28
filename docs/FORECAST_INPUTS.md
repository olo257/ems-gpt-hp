# 0.5.2 — wspólny kontrakt danych modeli CO

Tryb badawczy: A (historia), B (archiwizowana prognoza Open-Meteo),
C (B z uwzględnieniem defrost). Nie zmienia sterowania, planera Core,
modeli termicznych, historii fizycznej ani schematu/uprawnień MariaDB.

## Kontrakt CO_INPUT_V2

| Źródło kwadransa | CO (wejście kW) | Warunek |
|---|---|---|
| HA_MINUTE_SNAPSHOT | co_electric_kwh × 4 | 15/15 minut; zgodność z electric, gdy dostępne |
| HA_RECORDER_5MIN | electric | trzy natywne średnie 5-min (telemetry.prepare) |
| HA_RECORDER_5MIN_FLAG_BRIDGED | electric | jak wyżej; odtworzenie flag nie zmienia jednostki |
| Godzinowe / nieznane | brak | bez interpolacji i odgadywania |

Osobna projekcja SELECT dla prognoz: kompletna para CO/temperatura ma
pierwszeństwo nad wierszem częściowym. Przy remisie live > seed > recovery.
Nie łączymy kanałów z różnych rekordów. CO jest przypisane do
dedykowanego czujnika zużycia ogrzewania; braki przepływu, CWU czy flag
nie dyskwalifikują pary CO/temperatura. Niezmienna temperatura jest
prawidłowym pomiarem. NULL nie jest zerem. Nieprawidłowe liczby i konflikt
jednostek są brakiem danego kanału.

* A: minimum 1344 rzeczywiście poprawne pary (14 × 96, niekoniecznie
  kolejne dni), oryginalny warunek ostatnich 96, oryginalne dopasowanie
  i horyzont 192 slotów. Źródło CO jest obecnie jawne. Nowa wersja
  model_kind QUARTER_HOUR_CO_0.5.2; po aktualizacji jednorazowe wystawienie
  w kolejnym kwartale względem poprzedniej wersji, dalej dotychczasowy
  harmonogram oraz retry odzysku. Nie nadpisuje poprzednich partii.
* B: wspólne jednostki; indywidualnie dostępny pomiar CO może służyć
  jako etykieta nawet bez temperatury; kontekst zawsze wymaga par.
  Dostępność historyczna to późniejszy z zamknięcia kwadransa i stempla
  zapisu/importu + 1 min; nie wstecznie. Warunki archiwów i dopasowania
  bez zmian. Brak czasu dostępności wyklucza rekord z B/C.
* C: znana wilgotność i rzeczywista liczba minut defrost w pełnym
  kwadransie live; Recorder nie posiada tego pomiaru, nie przypisuje się
  mu zera. Brak flagi defrost pozostaje brakiem. Model C nadal shadow.

Diagnostyka: oczekiwane/obecne kwadranse, CO, temperatura, pary, zera,
źródła, konflikty jednostek, kompletność kontekstu A/B, dostępne
etykiety B i dostępność wilgotności/defrost C. Stan A/B/C w API/status i WebUI,
pełna diagnostyka w nowych niezmiennych partiach shadow. Metryki 40 dni
rozpoczynają się dla kontraktu CO_INPUT_V2 i nowej wersji A; dawne
partie zostają w bazie, ale nie są mieszane z nowym reżimem. Brak prawa
promocji i replay ekonomicznego.

## Testy i benchmark
`python -m benchmarks.forecast_normalization --output normalization.json`
porównuje odtworzoną ścieżkę wejściową 0.5.1 i 0.5.2 na syntetycznych
24 dniach, 9 scenariuszach i 192 slotach na scenariusz. MAE porównywany
tylko na wspólnych slotach; raportowana także indywidualna dostępność,
liczba przykładów uczenia i czas wykonania. Natywne x86/ARM w CI.
Syntetyczny benchmark nie jest walidacją rzeczywistych prognoz ani
kosztów/SOC instalacji. Faktyczna walidacja musi użyć nowych partii
Open-Meteo zarejestrowanych przed decyzją i późniejszych pomiarów.
