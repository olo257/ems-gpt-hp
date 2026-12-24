# EMS-GPT HP 0.2.0 — wersja badawcza

Niezależny moduł badawczy EMS-GPT: model cieplny budynku i pasywna prognoza
pompy ciepła. Projekt **offline, shadow-only**. Nie instaluje integracji, nie
komunikuje się z Home Assistant, HeishaMon, MQTT ani z EMS-GPT Core i nie ma
żadnych funkcji wykonawczych. Nie jest sterownikiem i nie optymalizuje harmonogramu.

## Zakres

- model powietrza w budynku, wolnej masy cieplnej oraz wody/podłogówki;
- straty ciepła zależne od pogody, zyski słoneczne i wewnętrzne;
- kalibracja ze źródłowych danych CSV, rozdział chronologiczny 80/20;
- predykcja warunkowa na maks. 192 kwadranse (48 h) dla zadanego scenariusza
  mocy cieplnej oraz pogody;
- empiryczny COP w zakresie zaobserwowanych danych, bez ekstrapolacji;
- osobne traktowanie CO, CWU, bezczynności i odszraniania;
- sprawdzanie komfortu (raport, nie wymuszenie), bilans energii, jawna jakość;
- brak kalibracji albo brak wiarygodnych danych = odmowa lub wartość null,
  nie zero; częściowy wynik elektryczny nie udaje całkowitego zużycia.

Nie ustaliliśmy jeszcze dokładnego modelu Panasonic. Nadal nie wykorzystujemy
mapy konkretnego urządzenia ani cenników, nie przewidujemy samodzielnie momentu
defrostu, nie sterujemy CWU, nie dobieramy mocy sprężarki lub temperatury
zasilania. Dane CWU/DEFROST muszą pochodzić z jawnego scenariusza; gdy nie ma
znanej mocy elektrycznej, wynik jest częściowy. Nie ma połączenia z EMS-GPT Core,
zatem jego prognozy i PPD pozostają nietknięte.

## Pochodzenie

HeishaOpt 2026.12.0b46, commit
[39644b5ad4981fef8b20ff3b1fdd0168cc65725f](https://github.com/Heronimonimo/HeishaOpt/commit/39644b5ad4981fef8b20ff3b1fdd0168cc65725f).
Wykorzystano podejście modelu termicznego i relacje fizyczne, nie cały kod
integracji. Zachowano oryginalną licencję MIT oraz atrybucję w NOTICE.
Charakterystyki OEM i mapy binarne nie są kopiowane. Nowe elementy: interfejs
offline, kalibracja, walidacja, obliczanie prognozy, walidatory i testy.

## Instalacja wyłącznie w środowisku testowym

Python >= 3.11, NumPy >= 1.26 i < 3. Nie instalować w produkcyjnym HASS.
W repozytorium lub w rozpakowanym katalogu źródłowym:

    python3 -m venv .venv
    source .venv/bin/activate
    python -m pip install .
    python -m ems_gpt_hp --version
    python -m unittest discover -s tests -v
    python -m ems_gpt_hp demo --output demo_result.json

Demo generuje wyłącznie deterministyczne **dane syntetyczne**, nie dane użytkownika.
Otrzymuje się model, metryki walidacyjne oraz 48 godzin prognozy warunkowej.
Dane demonstracyjne pochodzą z podobnego modelu, więc błędy są optymistyczne.

## Dane użytkownika (offline, bez API)

    python -m ems_gpt_hp fit --history history.csv --output model.json
    python -m ems_gpt_hp forecast --model model.json --state state.json --inputs forecast.csv --output forecast.json

Przy błędzie program kończy się kodem 2 i nie nadpisuje poprzedniego wyniku.
Pełna specyfikacja formatów i zasad w [docs/INTERFACE.md](docs/INTERFACE.md).
Każdy wynik pochodzący z własnego CSV ma pochodzenie USER_CSV_UNVERIFIED;
nie jest automatycznie uznawany za wiarygodny pomiar rzeczywisty.

## Kolejne etapy

1. Potwierdzenie symbolu jednostki zewnętrznej i jakości historii HA; eksport odczytowy.
2. Walk-forward na realnych danych, osobne zdarzenia DHW i defrost oraz ocena
   błędu prognoz kWh vs obecny historyczny model EMS-GPT.
3. Porównanie całej ekonomiki RCE + PV + bateria 15 kWh / 5 kW i komfortu;
   natywny benchmark ARM64.
4. Dopiero po osobnej akceptacji: propozycja kontraktu z EMS-GPT Core.
   Ten projekt nie zawiera adaptera wykonawczego.

## Licencja

MIT. Patrz LICENSE i NOTICE.

## Nowość 0.2.0 — prognoza godzinowa CO i backtest

Moduł niezależny od modelu fizycznego 0.1.0. Trenuje na historii
godzinowej i prognozuje **wyłącznie energię elektryczną CO**, na 48 godzin.
Nie przewiduje CWU ani chłodzenia, nie rozdziela energii na wymyślone kwadranse,
nie dobiera temperatur zasilania i nie wpływa na plan Core.

    python -m ems_gpt_hp hourly-backtest --history hourly.csv --output backtest.json
    python -m ems_gpt_hp hourly-issue --history hourly.csv --origin 2026-12-24T06:00:00Z --output shadow.json

CSV: start (początek godziny z offsetem UTC), electric_kw (średnia moc CO),
outdoor_c (średnia temperatura), opcjonalnie heat_kw, inlet_c, outlet_c,
dhw_kw, cool_kw. Puste pole = brak, nie zero. Wartość średnia kW w godzinie
ma liczbowo tę samą wartość co energia kWh w tej godzinie. Ten format
nie zastępuje źródłowych kwadransów wymaganych przez kalibrację termiczną.

Szczegóły metody, ograniczeń i wyników: [raport 0.2.0](docs/RESEARCH_0.2.0.md).
CI sprawdza 3 wersje Pythona oraz wydajność syntetyczną na natywnych x86_64
i aarch64. Dane rzeczywiste nie są przesyłane do CI.
