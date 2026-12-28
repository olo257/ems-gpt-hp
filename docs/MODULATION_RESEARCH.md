# 0.5.3 — C+ (defrost i modulacja sprężarki)

Rozszerzenie badawcze dla Panasonic Aquarea, bez sterowania, bez zmiany
A/B/C, 192 kwadranse/48 godzin. C+ jest osobnym kandydatem, nie zastępuje
modelu A ani C. Wersja A pozostaje QUARTER_HOUR_CO_0.5.2, kontrakt
CO_INPUT_V2. Nie resetujemy walidacji A/B/C. Własny identyfikator
CO_C_PLUS_0.5.3 w kolejnych niezmiennych partiach shadow.

## Pomiar i przyczynowość

* Częstotliwość sprężarki: `freq` w Hz, pełne kwadranse live (15/15)
  lub natywne 3 × 5 min Recorder/recovery. Profil częstotliwości wyłącznie
  tryby HEAT (10–150 Hz) i IDLE (potwierdzone 0 Hz). Pozostałe tryby,
  w tym DEFROST, AUX, DHW, COOL, MIXED, UNKNOWN, nie są częścią profilu
  modulacji CO. Brak danych nie jest zerem.
* Rzeczywista liczba minut defrostu w kwadransie pochodzi wyłącznie z
  pełnych próbek live. Recorder nie zapewnia pomiaru minut i nie jest
  oznaczany jako brak defrostu (zero).
* Czas dostępności jak 0.5.2: późniejszy z czasu zakończenia i zapisu/importu
  + 1 min. Dane spóźnione nie są dostępne w poprzednich decyzjach.
* Wyłącznie rzeczywiście zapisane prognozy Open-Meteo powiązane z decyzją.
  Brak danych przyszłych, w szczególności rzeczywistej częstotliwości,
  czasu defrost, temperatury lub nastaw w horyzoncie prognozy.

## Modele

C w 0.5.2 uczy się włącznie mierzonego zużycia CO z pogodą i średnią
frakcją kwadransa w defroście (temperatura × wilgotność).

C+ wykorzystuje ten sam podstawowy wektor C i dodaje:
1. Empiryczne prawdopodobieństwo wystąpienia defrostu w kwadransie
   (temperatura co 3°C × wilgotność co 10 p.p.). Oczekiwana liczba minut,
   prawdopodobieństwo i warunkowa średnia minut w kwadransie z odszranianiem
   są osobnymi wielkościami. Nie jest to prognoza dokładnego początku
   defrostu ani długości całego cyklu.
2. Średnia częstotliwość HEAT/IDLE i udział potwierdzonego postoju zależne
   od temperatury zewnętrznej (koszyki 3°C).
3. Różnica ostatniej średniej częstotliwości (6 h) względem profilu oraz
   niedawny udział defrostu. Obie cechy wygasają z okresem połowicznym 6 h:
   jawne założenie badawcze, a nie zidentyfikowana stała pompy.
4. Odporne dopasowanie ridge, analogicznie do C, zawsze prognozujące
   całkowite zmierzone kWh CO. Nie doliczamy ponownie energii odszraniania.

Ostrożne warunki publikacji: >=24 poprawne kwadranse na koszyk z co
najmniej 2 różnych dni UTC, >=16 z ostatnich 24 kwadransów dla
częstotliwości i niezależnie dla defrostu; >=7 dni rzeczywistych
wcześniejszych emisji z dopasowanymi cechami, >=288 unikalnych etykiet
i >=576 przykładów treningowych. Utrzymane warunki B/C, w tym 14 dni
historii i komplet ostatnich 96 par. Brak pokrycia danego koszyka oznacza
NULL, a nie ekstrapolację. Każdy model zachowuje własną dostępność.

Porównanie ablazyjne: dopasowany C oraz C+ są uczone na dokładnie tych
samych przykładach; raport porównuje je na wspólnych dojrzałych slotach
i osobno pokazuje oryginalny C, dostępność oraz błąd. Nie mieszamy kohort
C+ z archiwalnym C. Błąd opcjonalnej ścieżki C+ nie ma blokować zapisu B/C.

## Archiwum i UI

Nowe pola w niezmiennym JSON istniejącej tabeli
`ems_gpt_hp_shadow_forecasts` (SELECT/INSERT); brak SQL DDL, nowych
uprawnień, SQLite, zapisów do Core czy modyfikacji dawnych partii.
C+ zaczyna być gromadzony przy najbliższej nowej emisji A w
dotychczasowym harmonogramie; nie wymuszamy ponownej publikacji A.
WebUI pokazuje dostępność C+, liczbę pomiarów częstotliwości, kontekst
6 h, liczbę etykiet i emisji, wspólne dojrzałe kwadranse oraz MAE.
Nie ma automatycznej promocji. Nie podajemy energii straconej na pełnym
defroście jako zmierzonej, nie identyfikujemy COP ani charakterystyki
fizycznej z samego profilu.

## Benchmark

`python -m benchmarks.modulation_research --output modulation.json`

40 dni syntetycznych, 6 scenariuszy × 4 rozłączne okna 48 h. Zmienna
modulacja, pogoda bez dodatkowego stanu, częstszy defrost, brak
częstotliwości, nieznany defrost i brak ostatniej częstotliwości.
Ablacja wymaga identycznych dotychczasowych prognoz B/C, zgodności
treningu dopasowanego C/C+, pomiaru MAE na wspólnych slotach i osobnej
dostępności. Raportuje czasy oraz diagnostykę częstotliwości i
prawdopodobieństwa/minut defrostu, także przy braku C+. Natywne x86/ARM64
w CI. Syntetyczny test nie dowodzi poprawy rzeczywistych prognoz,
sterowania, ekonomiki, COP ani fizycznego modelu sprężarki.
