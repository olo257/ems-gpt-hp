# EMS-GPT HP 0.2.0 — audyt i badania offline, 24.12.2026

**Status: research only, no actuation, bez zatwierdzenia produkcyjnego.**
Nie zmieniono Core ani HASS, nie użyto usług sterujących, nie instalowano
pakietu na urządzeniu. Wersja fizyczna 0.1.0 zachowuje dotychczasowe bramki.

## Dane rzeczywiste: zakres i jakość

Odczyt przez konektor HASS Recorder, long-term statistics, period=hour,
statistic_types=mean, 24.11 00:00 UTC – 24.12 06:00 UTC 2026
(koniec wyłączny). 726 godzin dla CO consumption/production, inlet/outlet,
HP outside temperature, przepływu, częstotliwości, CWU i chłodzenia.
Jednostki: kW i °C, przepływ L/min, częstotliwość Hz. Źródło: HeishaMon,
nie niezależny licznik ciepła/energii; kompletność statystyk godzinowych
nie dowodzi kompletnego pokrycia oryginalnymi próbkami.

- Temperatura salonu: 456 godzin, od 4.12 14:00 UTC.
- Temperatura ogrodu: 436 godzin, od 5.12 15:00 UTC.
- Statystyki 5-minutowe: próby 13 i 15.12 puste; 17.12: 249/288
  podpróbek pięciominutowych (pierwsza dopiero w ciągu dnia);
  19.12: 288/288, 23–24.12: 360/360. Nie zakładamy pełnych 30 dni kwadransów.
- Znaleziono stan defrost (switch), zawór trójdrożny oraz źródła wiatru.
  Nie uzyskano pełnej zsynchronizowanej historii signed heat, stanu defrost,
  promieniowania W/m² i wiatru. Moc PV nie jest bezpośrednim pomiarem irradiancji.
- Nie rozciągano godzinowych średnich na 4 sztuczne kwadranse.
- Dokładny model Panasonic nadal nieznany; HeishaMon raportuje 7 kW
  oraz Unknown model for HeishaMon.

**Bramka termiczna: wstrzymana.** Nie dopasowano ani nie zatwierdzono
pojemności cieplnej budynku, strat, krzywej grzewczej i defrostu na
tych danych. Nie zamieniano brakujących danych na zero. Raport nie zawiera
surowej historii domu ani dokładnych identyfikatorów encji.

## Prognoza rzeczywista — CO elektryczne

Kandydat: ridge (stała kara 10) na średniej mocy CO 24 h, historycznej
temperaturze 24 h/6 h, średniej dla tej samej lokalnej godziny z ostatnich
7 dni, sinusie/kosinusie godziny i horyzoncie. Trening tylko ze zleceń,
których całe 48 h zakończyło się przed aktualnym wydaniem. Pierwsze 14 dni
na rozruch; siedem kolejnych niepokrywających się okien po 48 godzin.
Parametry dopasowywane od nowa na znanej historii. Nie użyto rzeczywistej
temperatury z przyszłości ani archiwalnych prognoz pogody. 336/336
wspólnych ocenianych godzin, 168/168 dla pierwotnych 24 h.
Próba jest mała i obejmuje jedną zimową pogodę oraz obserwowaną politykę
pracy pompy — nie dowodzi jakości w innych porach roku.

Core 0.41.5, commit 5edafae37502f8cb2ef88336ff52e8586e31b218,
[planner_hp_service.py](https://github.com/olo257/ems-gpt-core/blob/5edafae37502f8cb2ef88336ff52e8586e31b218/ems_gpt_core/planner_hp_service.py):
adaptacja funkcji historical_hp_power_kw do statystyk godzinowych,
wagi 50/25/25, przedział aktywności >0,08 kW (odpowiednik progu
0,02 kWh/kwadrans, nie równoważny filtrowaniu poszczególnych kwadransów),
odczyt wyłącznie godzin przed wydaniem, lokalny dzień celu.
**To proxy reguły historycznej, nie odtworzenie opublikowanych prognoz Core.**
Nie mamy slotów Core, flag publikacji/coverage, planu i override średniej
2 h z minimum 4 aktywnych kwadransów; nie rekonstruujemy ich. Profil 24/7,
więc porównanie celowo zakłada prognozę CO w każdej godzinie, bez planu CWU.
Dwa dodatkowe baseline'y: ostatnia średnia 24h i średnia tej samej godziny.

| Horyzont | Metoda | MAE (kWh/h) | WAPE | Suma prognozy (kWh) | Suma pomiaru (kWh) |
|---|---|---:|---:|---:|---:|
| 24h | Kandydat | 0,2365 | 30,43% | 143,97 | 130,55 |
| 24h | Core proxy | 0,3547 | 45,65% | 170,99 | 130,55 |
| 24h | Ostatnia 24h | 0,2528 | 32,54% | 144,85 | 130,55 |
| 24h | Ta sama godzina | 0,3426 | 44,09% | 160,65 | 130,55 |
| 48h | Kandydat | 0,2759 | 34,91% | 277,20 | 265,60 |
| 48h | Core proxy | 0,3435 | 43,45% | 339,89 | 265,60 |
| 48h | Ostatnia 24h | 0,2989 | 37,82% | 289,69 | 265,60 |
| 48h | Ta sama godzina | 0,3243 | 41,03% | 318,34 | 265,60 |

MAE względem proxy niższe o 33,3% (24h) i 19,7% (48h);
kandydat wygrał w 5 z 7 okien 48h. Względem prostszej średniej
poprzednich 24h zysk znacznie mniejszy: 6,5% i 7,7%.
Spadek błędu prognozy nie jest oszczędnością energii ani pieniędzy:
bez porównania rzeczywistych planów RCE/SoC nie można wycenić skutku ekonomicznego.

Eksperymentalna predykcja warunkowa COP: fit log(COP) z temperaturą
zewnętrzną, średnią zasilania i powrotu oraz mocą cieplną, filtrowanie
godzin z aktywnym CWU/chłodzeniem i fizycznie nielogicznych wartości.
254 godzin treningu; 121 godzin kwalifikujących się w chronologicznym
holdout, 59 w domenie modelu (48,8%), MAE elektryczne 0,0437 kW.
Używa zmierzonych danych termicznych tej samej godziny, zatem nie jest
prognozą wyprzedzającą. Odszranianie niezweryfikowane, próg pokrycia
60% z wersji 0.1.0 niespełniony. **COP niezatwierdzony** do przewidywania
energii przyszłej. Model fizyczny pozostaje bez kalibracji instalacji.

## Testy i wydajność

Lokalnie 62/62 testy (42 istniejące i 20 nowych), Python 3.12 x86_64.
Szczególnie: brak przecieku przyszłości, braki, prawdziwe zero, zgodne
maski porównania, brak ekstrapolacji COP, niezależne horyzonty, kontrakt
offline, atomowy zapis i niezmienność modelu po błędzie.

Benchmark wydajności wyłącznie na danych syntetycznych (3 przebiegi
fit+192 kwadranse, 5 przebiegów hourly issue, 3 przebiegi pełnego backtestu
768 godzin, 8 okien). Lokalny x86_64, Python 3.12.16, BLAS 1 wątek:
median 0,133 s, 0,090 s, 0,940 s odpowiednio; maks. RSS całego procesu
29,82 MiB. GitHub Actions weryfikuje natywne platformy poprzez platform.machine().
Runner ARM64 nie jest Raspberry Pi 5; nie wolno utożsamiać czasów i RAM.

## Następne kroki

Pozyskać co najmniej 40 dni poprawnie zsynchronizowanych kwadransów (CO/CWU,
defrost, signed thermal power, CO electric, temperatura budynku i wody,
pogoda z irradiancją i wiatrem), potwierdzić model pompy oraz reprezentatywność
temperatury salonu. Zdobyć rzeczywiste opublikowane prognozy Core z czasu
wydania i identyczny zakres rzeczywistych pomiarów. Dopiero wtedy powtórzyć
walidację modelu fizycznego i ekonomiczną z RCE, PV oraz magazynem 15 kWh/5 kW.
