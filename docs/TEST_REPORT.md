# Raport testowy 0.1.0 — 24.12.2026

Środowisko lokalne: Linux x86_64, Python 3.12.16, NumPy 2.3.5.
**42/42 testy jednostkowe i integracyjne przeszły.** Testy obejmują bilans
wody, wychładzanie, pojemność cieplną, zgodność CSV/JSON, strefy czasowe UTC,
zmianę czasu, odrzucanie luk/duplikatów/niepoprawnych danych, brakujące
pomiary, rzeczywiste zero, kalibrację, walidację, COP poza domeną, DHW,
defrost, niepełną sumę energii, brak przecieku danych z przyszłości,
prognozę 48 godzin oraz brak interfejsu wykonawczego (statyczny test importów).

| Scenariusz syntetyczny | Trening (sloty) | Holdout (sloty) | RMSE pokoju °C | RMSE wody °C | MAE mocy HP kW |
|---|---:|---:|---:|---:|---:|
| Bazowy (30 dni dostępne przed prognozą) | 2207 | 576 | 0.000053 | 0.000426 | 0.000000 |
| 40 dni, pokój co 0,1°C, woda co 0,25°C, szum elektryczny 5% | 2975 | 768 | 0.0301 | 0.1222 | 0.0324 |

48-godzinna prognoza bazowa: 192 sloty, RMSE temperatury pokoju
0.000041°C, 8 slotów
elektrycznych poza domeną COP. Pełne zużycie elektryczne pozostaje null.
Porównanie tylko tych samych znanych slotów: prognoza 42.932120 kWh,
syntetyczny wzorzec 42.932106 kWh,
różnica 0.000014 kWh.
Nie jest to prognoza zużycia całego domu ani oszczędność na rachunku.

Bramki negatywne: za krótka lub brakująca historia, brak rozróżnienia
zysków cieplnych, błędna walidacja, niepełny horyzont wejściowy,
nieznana moc DHW/DEFROST, próba prognozy przed końcem kalibracji
– odrzucone lub jawnie oznaczone jako nieznane.

**Ograniczenia:** dane syntetyczne wygenerowano przy użyciu tego samego
rodzaju modelu matematycznego; bardzo małe błędy są optymistyczne.
Nie zbadano dokładnego modelu Panasonic, rzeczywistej historii HASS,
ekonomiki RCE/SOC, trwałego biegu, błędu poza sezonem ani ARM64.
Nie uruchomiono CI zdalnego. Nie dokonano żadnych zmian produkcyjnych.
