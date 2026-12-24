# EMS-GPT HP 0.3.0 — profil Panasonic K i kalibracja badawcza
24 grudnia 2026 r. | **RESEARCH ONLY, actuation=false**

Nie zainstalowano pakietu na produkcyjnym urządzeniu. HASS odczytano wyłącznie
przez konektor (history + statistics). EMS-GPT Core i HASS niezmienione.
Rozwój z wersji badawczej 0.2.0, bez scalania z main. Brak surowej historii
domu w repozytorium, CI korzysta z danych syntetycznych.

## 1. Profil dokładnego urządzenia

Użytkownik potwierdził: Panasonic Aquarea High Performance K,
KIT-WC07K3E5, jednostka wewnętrzna WH-SDC0309K3E5, zewnętrzna
WH-UDZ07KE5, 3 kW grzałka. R32, jednofazowa, moc nominalna 7 kW.
Źródło: [strona producenta](https://www.aircon.panasonic.eu/GB_en/model/kit-wc07k3e5-wh-sdc0309k3e5-wh-udz07ke5-kit-wc07k6e5-wh-sdc0309k6e5-wh-udz07ke5/)
i [katalog Panasonic 2024–2025, s. 52 PDF](https://cdn.aircon.panasonic.eu/uploads/CZ/Catalogues/Panasonic%20tepeln%C3%A1%20%C4%8Derpadla%20%28A2W%29%20velk%C3%BD%20katalog%20v%20angli%C4%8Dtin%C4%9B%202024-2025.pdf#page=52).

| A (°C) | W (°C) | Moc cieplna kW | COP |
|---:|---:|---:|---:|
| -7 | 35 | 5,75 | 2,95 |
| -7 | 55 | 5,35 | 1,98 |
| 2 | 35 | 6,85 | 3,43 |
| 2 | 55 | 6,25 | 2,23 |
| 7 | 35 | 7,00 | 4,86 |
| 7 | 55 | 7,00 | 2,92 |

W jest temperaturą zasilania, nie średnią zasilanie/powrót.
Interpolacja biliniowa mocy cieplnej i elektrycznej (COP = Q/P),
domena [-7,7] × [35,55]. Dane przy obciążeniu nominalnym, nie pełna mapa
modulacji i nie twardy limit maksymalnej mocy urządzenia.
Inne modele można dodać jako osobne, jawnie zweryfikowane profile.

W25–W35: od W35 stosujemy fizycznie motywowany stosunek idealnych COP
Carnota dla założonych różnic wymienników po 5 K. To **priorytet modelowy,
nie katalogowa charakterystyka Panasonic**. Brak ekstrapolacji temperatury
zewnętrznej poza [-7,7]. Poniżej 35°C nie zwracamy katalogowej mocy cieplnej.
Obserwowane zasilanie podczas stabilnego CO: 29,50–33,34°C; żaden stabilny
punkt treningowy/holdout nie leży w nominalnej domenie W35–55.
Zatem nie jest to bezpośrednia walidacja 6 katalogowych punktów.

## 2. Rzeczywista telemetria oraz defrost

17.12.2026 06:00 – 24.12.2026 06:00 UTC (CET 07:00–07:00):
2016 oryginalnych statystyk pięciominutowych per channel, 14 serii
(temp. pompy i ogrodu, salon, zasilanie, powrót, przepływ, sprężarka,
moc CO CWU/cool, RH, PV AC, wiatr ze stacji). Trzy pełne statystyki
5 min = jeden kwadrans; 672 kwadranse, wszystkie liczbowe pola obecne.
Statystyki Recorder nie dowodzą kompletności próbek wewnątrz każdej z nich.
Odczyt historii stanów zaworu trójdrożnego, trybu, defrost i active heater
(internal/external/force). Brak stanu początkowego i unknown nie są wypełniane
wstecz, przejścia stanów w kwadransie wykluczają stabilne CO. Defrost/AUX
mają priorytet nad kwalifikacją grzania. Stabilna sprężarka oznacza
każdą z trzech średnich 5 min co najmniej 10 Hz; to nie dowodzi
braku krótszych zmian między oryginalnymi próbkami.

| Klasa kwadransu | Liczba |
|---|---:|
| HEAT (stabilne CO) | 518 |
| DEFROST (co najmniej część kwadransu ze stanem on) | 69 |
| CWU | 22 |
| MIXED | 33 |
| AUX/grzałka | 6 |
| UNKNOWN | 23 |
| IDLE | 1 |

**46 pełnych przejść on→off flagi defrost**, średnia 8,64 min, zakres
8,33–9,42 min; łącznie 397,25 min flagi on (6,62 h przez tydzień),
0,145 min unknown. Nie jest to czas całego pogorszenia sprawności ani
czas powrotu do warunków stabilnych. 69 kwadransów dotkniętych, nie 69 cykli.

Signed proxy: średnia z iloczynów 5-minutowych średnich przepływu,
różnicy zasilanie/powrót i 0,06977 kW/(L/min·K) dla wody. Nie jest
strumieniem ciepła zmierzonym niezależnym ciepłomierzem, a iloczyn
średnich nie jest średnią iloczynu próbek. Dostępny w 49 z 69
kwadransów defrost; żaden z dostępnych kwadransów nie miał ujemnej
średniej netto. Nie oznacza to braku strat podczas odszraniania:
agregacja miesza fazy i brakuje 20 signed proxy. Nie obliczamy straty
defrost jako znanego zera i nie dodajemy arbitralnej korekty do COP.

## 3. COP warunkowy: niezależny holdout chronologiczny

537/135 kwadransów (80/20). Wykluczono defrost, CWU, nieznane stany,
grzałki, zmiany trybu, niestabilną sprężarkę, brak danych oraz COP poza
[1,8]. Kwalifikujące stabilne CO: 391 train, 121 holdout.
295 punktów treningowych w domenie referencji, wszystkie W<35.
Ridge na log(COP_meas/COP_reference) względem temperatury zewnętrznej,
zasilania i mocy cieplnej; porównanie czystej empirycznej regresji log(COP)
na tych samych punktach z identycznym maskowaniem. Bez dopasowania na
holdout, bez ekstrapolacji poza min/max treningu i bez klipowania prognozy.
Zakres treningu: A −3,03…7,00°C; W 29,65…33,34°C; Q 2,74…6,12 kW.
Porównanie na 88/121 kwalifikujących się punktach holdout (72,73% pokrycia).
Wspólny mianownik, identyczne momenty, ten sam pomiar.

| Model warunkowy | MAE elektryczne kW | WAPE | Prognozowana kWh | Pomiar kWh |
|---|---:|---:|---:|---:|
| Priorytet fizyczny W<35 oparty o katalog W35 | 0,2146 | 41,17% | 16,1905 | 11,4685 |
| Kalibrowany hybrydowy 0.3.0 | 0,0387 | 7,43% | 12,2772 | 11,4685 |
| Czysto empiryczny log(COP) | 0,0269 | 5,17% | 11,9622 | 11,4685 |

Bramka **RESEARCH_ACCEPTED** względem fizycznego prior (≥60% pokrycia,
≥96 train, ≥24 test, MAE ≤0,5 kW i poprawa względem prior).
Hybryda poprawia MAE o 81,97% względem prior, lecz nie przewyższa
czysto empirycznej kalibracji (ten ma o 30,39% mniejszy MAE).
NIE jest to zatwierdzenie produkcyjne. Nie stosować na przyszłe
godziny bez zewnętrznej prognozy mocy cieplnej i zasilania.
Wyliczenia korzystają ze zmierzonych danych termicznych z **tego samego**
kwadransu, nie z przyszłej pogody. HeishaMon to źródło danych
urządzenia, nie referencyjny niezależny licznik energii.

Modulacja, ograniczona próba A2…5, W29…33 (stabilne CO):
| Częstotliwość Hz | n | Śr. Q kW | Śr. P kW | COP ważone energią |
|---|---:|---:|---:|---:|
| 10–<25 | 87 | 2,95 | 0,466 | 6,33 |
| 25–<35 | 102 | 3,48 | 0,598 | 5,82 |
| 35–<50 | 6 | 4,51 | 0,908 | 4,97 |

Korelacja, nie dowód przyczynowości i nie rekomendacja ustawienia Hz.
Model przyszłego obciążenia nie domyśla się częstotliwości sprężarki.

## 4. Pilot bezwładności domu

Uproszczony jedno-węzłowy model odpowiedzi salonu: średnie temperatury,
signed hydronic proxy, PV AC jako kowariata słońca (nie W/m²), wiatr
ze stacji, 446 treningowych par i 120 dostępnych holdout.
3 pełne rozłączne bloki 6 h (72 kwadranse): RMSE 0,771°C, persistence
0,756°C, maksymalny błąd 1,418°C i niespełnione znaki parametrów.
**Nie zatwierdzono kalibracji fizycznej.** Nie wyznaczamy z tego
pojemności cieplnej budynku, strat, czy ustawień krzywej. Wersja 0.1.0
zachowuje ścisłe bramki: ≥7 pełnych dni TRAIN po burn-in i niezależny
holdout; rekomendacja 40 dni kompletnej historii, irradiancja W/m².
Średnie temperatury nie są dokładnymi pomiarami na granicy kwadransu.

## 5. Kontrakt offline

- numeric.json: obiekt {name:{unit,rows:[[start_epoch_ms,end_epoch_ms,mean],...]}}.
  Nazwy: outdoor,inlet,outlet,flow,freq,heat,electric,dhw,cool,room,rh,garden,pv,wind.
  Jednostki: °C, L/min, Hz, kW, %, W, km/h zgodnie z telemetry.UNITS.
- events.json: obiekt {channel:[[epoch_ms,state],...]}; wymagane klucze
  defrosting_state, threeway_valve_state, twoway_valve_state,
  internal_heater_state, external_heater_state, force_heater_state.
  Bez stanu początkowego tryb pozostaje UNKNOWN. Duplikaty, błędna
  jednostka, nierealistyczny pomiar = odmowa.
- prepare-quarters: tworzy siatkę czasu i zapis CSV atomowo; brak liczb = null.
- hybrid-fit: plik JSON model_parameters tylko jeśli bramka badawcza
  zaliczona. Osobny prywatny model konkretnej instalacji poza Git/CI.
- hybrid-scenario: CSV start,mode,ambient_c,supply_c,heat_kw,
  opcjonalnie electric_override_kw. Do 192 kwadransów, po końcu walidacji.
  Braki/out of domain = null; poza HEAT wyłącznie jawna energia.
  Jeżeli brakuje choć jednego kwadransu, całkowity electric_kwh=null
  i osobno znana suma. Żadnych poleceń wykonawczych.
- house-pilot: tylko raport eksperymentalny, nigdy akceptacja fizyki.

## 6. Testy

100 lokalnych testów (62 wcześniejsze, 38 nowych), Python 3.12 x86_64.
Nowe testy: każdy punkt producenta, interpolacja, brak ekstrapolacji,
exact model ID, złe jednostki, braki i stany, defrost i grzałki,
mieszanie CO/CWU, signed proxy, niezależny holdout, zachowanie starego
modelu, scenariusz częściowy, zakaz prognozy przed walidacją i CLI.
Benchmark syntetyczny x86_64/ARM64 sprawdza istniejące obciążenia oraz
fit 672 kwadranse, scenariusz 192 kwadranse i pilot domu. Lokalny
x86_64 (median): 7,09 ms, 2,06 ms, 0,94 ms, RSS procesu 30,09 MiB
(wraz z syntetycznymi workloadami poprzednich wersji).
Wyniki CI zostaną odnotowane w PR po weryfikacji.

## 7. Następne kroki

Pozyskać dłuższe dane z signed heat i rzeczywistą irradiancją,
zweryfikować jakość mocy HeishaMon z niezależnym pomiarem,
powtórzyć walk-forward przy zimnej i ciepłej pogodzie, dodać
model epizodu defrost i okresu powrotu do stabilnego CO.
Porównanie czystego empirycznego vs hybrydowego powtórzyć bez
dostrajania do niniejszego holdoutu. Wciąż bez zmian w EMS-GPT Core
i bez sterowania do czasu osobnej zgody.
