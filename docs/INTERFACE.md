# Format wejściowy i wyjściowy v1

Dane lokalne, UTF-8 CSV z nagłówkiem i przecinkami, kropki dziesiętne.
Znaczniki ISO 8601 z jawnym przesunięciem UTC; normalizowane do UTC.
Nie stosujemy lokalnych niejednoznacznych godzin podczas zmiany czasu.
Znacznik oznacza początek kwadransa; room_c i water_c to pomiar na granicy
kwadransa, moc i pogoda to średnia dla rozpoczynającego się kwadransa.
Puste pole to brak pomiaru, nie 0. Dane muszą być uporządkowane, bez duplikatów.

## history.csv

```csv
start,room_c,water_c,outdoor_c,wind_kmh,irradiance_wm2,heat_into_water_kw,electric_kw,mode
2026-12-01T00:00:00+00:00,21.5,30.1,2.0,12,0,2.4,0.8,HEAT
2026-12-01T00:15:00+00:00,21.5,30.2,2.0,12,0,2.4,0.8,HEAT
```

Dwie linie to przykład formatu — nie wystarcza do kalibracji.
water_c oznacza przybliżoną średnią temperaturę **obiegu CO**, a nie wyłącznie
temperaturę wylotu HP. W czasie ładowania CWU woda obiegu CO może nie być
mierzona przez czujnik pompy; nie należy przypisywać temperatury CWU do CO.
heat_into_water_kw to moc cieplna dostarczana do obiegu CO (kW), nie energia
elektryczna i nie kWh. Mode: HEAT, IDLE, DHW, DEFROST, UNKNOWN.
IDLE może mieć zerową moc cieplną, lecz moc elektryczna może być dodatnia.
Do kalibracji termicznej zaliczamy wyłącznie kompletne, przylegające
HEAT/IDLE; awarie/nieznane pomiary wyłączamy, a po przerwie w temperaturze
lub irradiancji wymagamy ponownego 24h rozbiegu. Zalecenie: 40 pełnych dni
grzewczych, minimum 7 dni treningu po rozbiegu oraz niezależny holdout
z co najmniej 96 kwadransami w blokach 6–24h. Przy zbyt małym zróżnicowaniu
danych, nieidentyfikowalnych parametrach lub zbyt dużych błędach — odmowa.
Wynik zawiera faktyczne długości bloków; nie zastępuje walidacji sezonowej.

## state.json

```json
{
  "start_utc": "2026-12-24T00:00:00Z",
  "room_c": 21.5,
  "water_c": 30.1,
  "mass_c": 21.4,
  "slow_irradiance_wm2": 0.0
}
```

Stan początkowy musi dotyczyć dokładnie pierwszego kwadransa, nie wcześniejszego
ani późniejszego. Masa cieplna i wygładzona irradiancja wymagają inicjalizacji
z historii; przykład pokazuje tylko format. Prognoza nie może zaczynać się
przed końcem walidacji kalibracji (ochrona przed przeciekiem informacji).

## forecast.csv

```csv
start,outdoor_c,wind_kmh,irradiance_wm2,heat_into_water_kw,mode,electric_override_kw
2026-12-24T00:00:00Z,2,12,0,2.4,HEAT,
2026-12-24T00:15:00Z,2,12,0,0,IDLE,
2026-12-24T00:30:00Z,2,12,0,0,DHW,1.3
2026-12-24T00:45:00Z,2,12,0,-0.5,DEFROST,
```

Prognoza warunkowa: zakłada realizację zadanego scenariusza termicznego;
nie jest harmonogramem komend. Kwadranse muszą być ciągłe, max 192.
W DHW nie dodajemy ciepła do obiegu CO; w DEFROST wymagana jest podana
jawnie niedodatnia moc cieplna. Jeśli energii elektrycznej tych trybów nie znamy,
pole elektryczne wyniku pozostanie null. Opcjonalny electric_override_kw oznacza
znany/założony z zewnątrz pobór w całym kwadransie, nie pomiar potwierdzony.
Model COP jest dopasowany do danych HEAT z wymaganym poprzednim HEAT;
jest empiryczny, nie jest mapą producenta. Prognoza poza zakresem treningowym
ma null (brak ekstrapolacji). Nie kalibrujemy aktywnego taktowania, rozruchu
ani częstotliwości sprężarki.

## Wyjście

model.json: schema_version, data_origin, parametry, stan COP/idle, daty końca
treningu/walidacji, metryki i bramka akceptacji (RMSE pomieszczenia <= 0.5°C,
RMSE wody <= 2°C, maksymalny błąd pomieszczenia <= 1.5°C; COP niezależnie,
MAE mocy <= 0.5 kW oraz >= 60% pokrycia domeny w holdout).
Wartości progów są decyzjami badawczymi dla MVP, nie gwarancją komfortu.

forecast.json: forecast_kind=CONDITIONAL_THERMAL_SHADOW_ONLY, actuation=false,
data_origin, horizon_h, status, znane i całkowite kWh elektryczne, energia CO
cieplna, liczba naruszeń granic komfortu, stany początkowy/końcowy,
steps[] z wartościami i źródłami per kwadrans. Jeżeli jakikolwiek kwadrans
elektryczny jest nieznany, pełna electric_kwh=null, known_electric_kwh
zawiera wyłącznie sumę znanych kwadransów. Brak podwójnego doliczenia CWU;
tryb i wartość elektryczna są raportowane per slot. Przyszły EMS-GPT Core
musi sam zweryfikować kompletność i pochodzenie, obsłużyć koszt alternatywny
PV i SOC oraz odrzucić każdą niepełną lub syntetyczną prognozę produkcyjną.
