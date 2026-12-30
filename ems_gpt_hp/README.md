# EMS-GPT HP

Niezależna aplikacja badawcza pompy ciepła Panasonic Aquarea K.
Zbiera pomiary, zapisuje je do wspólnej bazy EMS-GPT i uczy modele
bez sterowania pompą. WebUI dostępne przez Home Assistant Ingress.

Przed uruchomieniem ręcznie przygotuj schemat i użytkownika MariaDB
zgodnie z dokumentacją. Tryb uczenia jest jedynym trybem aplikacji.

### CWU and cooling archive (0.5.17)
DBA applies `sql/operation_power.sql` and grants SELECT, INSERT on the new table to the existing HP account. The independent worker retries recent quarters and rotates through 7 days of 15-minute Recorder statistics and 30–90 days of hourly statistics (configured history_days). Each channel has an immutable UTC key; absent means remain missing, never zero. WebUI uses the hourly archive and reports local-day coverage. No existing database table is modified.
