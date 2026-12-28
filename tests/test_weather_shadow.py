"""Deterministic provider fixtures, no network/production data in tests."""
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, MagicMock
from urllib.parse import urlsplit, parse_qs
from ems_gpt_hp.weather_shadow import (WeatherSettings,Snapshot,OpenMeteo,Pending,WeatherWorker,
    FIELDS,UNITS,SLOTS,SLOT,ENDPOINT,MAX_BODY)
from ems_gpt_hp.learning_app import Status
from test_learning_app import options

START=datetime(2026,12,27,0,0,tzinfo=timezone.utc)
SETTINGS=WeatherSettings()


def payload(start=START,delta=0):
    start=start.replace(hour=0,minute=0,second=0,microsecond=0)
    n=96
    return {"latitude":52.2,"longitude":21.,"utc_offset_seconds":0,"generationtime_ms":.3,
            "hourly_units":dict(time="unixtime",**dict(zip(FIELDS,UNITS))),
            "hourly":dict(time=[int((start+timedelta(hours=i)).timestamp()) for i in range(n)],
                          temperature_2m=[i*.2+delta for i in range(n)],relative_humidity_2m=[80]*n,
                          shortwave_radiation=[i*4 for i in range(n)],wind_speed_10m=[2]*n)}


def raw(start=START,delta=0):
    return json.dumps(payload(start,delta),ensure_ascii=False).encode()


def snapshot(received=START,delta=0,settings=SETTINGS):
    return Snapshot.parse(settings,received-timedelta(seconds=1),received,raw(received,delta))


class Parse(unittest.TestCase):
    def test_default_and_options(self):
        self.assertEqual(options().weather,SETTINGS)
        self.assertEqual(options(weather_latitude=52.4,weather_interval_hours=6).weather.interval_hours,6)
        for args in ({"weather_latitude":100},{"weather_interval_hours":7},{"weather_shadow_enabled":"false"},{"weather_longitude":True}):
            with self.subTest(args=args),self.assertRaises(ValueError):options(**args)

    def test_time_and_identity(self):
        received=START+timedelta(minutes=1,seconds=2,microseconds=500)
        a=snapshot(received)
        self.assertEqual(a.start,START+SLOT)
        self.assertEqual(a.end,a.start+timedelta(hours=60))
        self.assertEqual(len(a.rows),240)
        self.assertEqual(a.raw_sha,sha256(a.raw).hexdigest())
        self.assertEqual(a.id,snapshot(received).id)
        self.assertNotEqual(a.id,snapshot(received+timedelta(seconds=1)).id)
        self.assertNotEqual(a.id,snapshot(received,delta=1).id)
        self.assertNotEqual(a.id,snapshot(received,settings=replace(SETTINGS,latitude=52.4)).id)
        self.assertAlmostEqual(a.rows[0][1],.05)
        self.assertEqual(a.rows[0][3],4)
        self.assertEqual(a.rows[3][3],8)

    def test_exact_hour_and_radiation_conservation(self):
        a=snapshot()
        self.assertEqual(a.start,START)
        self.assertEqual([r[3] for r in a.rows[:8]],[4]*4+[8]*4)
        self.assertEqual(sum(r[3]*.25 for r in a.rows[:4]),4)
        self.assertEqual(a.rows[0][1],0)
        self.assertEqual(a.rows[0][4],2)

    def test_late_day_horizon_and_dst(self):
        for timestamp in (START+timedelta(hours=23,minutes=59),datetime(2026,10,25,1,1,tzinfo=timezone.utc),datetime(2026,3,29,1,1,tzinfo=timezone.utc)):
            a=snapshot(timestamp)
            self.assertTrue(all(b[0]-x[0]==SLOT for x,b in zip(a.rows,a.rows[1:])))
            self.assertEqual(len(a.rows),SLOTS)

    def test_invalid_payloads(self):
        changes=[lambda p:p.update(utc_offset_seconds=3600),lambda p:p["hourly_units"].update(wind_speed_10m="km/h"),
                 lambda p:p["hourly"]["time"].__setitem__(1,p["hourly"]["time"][0]),
                 lambda p:p["hourly"]["time"].pop(),lambda p:p["hourly"]["temperature_2m"].__setitem__(1,None),
                 lambda p:p["hourly"]["relative_humidity_2m"].__setitem__(1,False),
                 lambda p:p["hourly"]["shortwave_radiation"].__setitem__(1,-1),
                 lambda p:p["hourly"]["wind_speed_10m"].__setitem__(1,float("nan")),
                 lambda p:[v.__delitem__(slice(48,None)) for v in p["hourly"].values()]]
        for change in changes:
            p=payload();change(p)
            with self.subTest(change=change), self.assertRaises((ValueError,TypeError)):
                Snapshot.parse(SETTINGS,START,START,json.dumps(p).encode())
        with self.assertRaises(ValueError):Snapshot.parse(SETTINGS,START,START-timedelta(seconds=1),raw())
        with self.assertRaises(ValueError):Snapshot.parse(SETTINGS,START.replace(tzinfo=None),START,raw())
        with self.assertRaises(ValueError):Snapshot.parse(SETTINGS,START,START,b"x"*(MAX_BODY+1))

    def test_provider_fixed_get_and_actual_receipt(self):
        reader=MagicMock();reply=reader.return_value.__enter__.return_value
        reply.geturl.return_value=ENDPOINT;reply.status=200;reply.read.return_value=raw()
        clock=Mock(side_effect=[START,START+timedelta(seconds=3)])
        p=OpenMeteo(clock,reader).fetch(SETTINGS)
        req=reader.call_args.args[0];query=parse_qs(urlsplit(req.full_url).query)
        self.assertEqual(req.get_method(),"GET")
        self.assertEqual(query["models"],["icon_eu"])
        self.assertEqual(query["timeformat"],["unixtime"])
        self.assertEqual(query["wind_speed_unit"],["ms"])
        self.assertEqual(query["forecast_days"],["4"])
        self.assertEqual(p.received,START+timedelta(seconds=3))
        self.assertEqual(reader.call_args.kwargs["timeout"],15)
        reply.read.assert_called_once_with(MAX_BODY+1)

    def test_provider_rejects_bad_response(self):
        for status,url in [(429,ENDPOINT),(200,"https://example.com/forecast")]:
            reader=MagicMock();reply=reader.return_value.__enter__.return_value
            reply.status=status;reply.geturl.return_value=url
            with self.assertRaises(ValueError):OpenMeteo(lambda:START,reader).fetch(SETTINGS)


class Worker(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.pending=Pending(Path(self.tmp.name)/"pending.json")
        self.status=Status();self.store=Mock();self.provider=Mock();self.t=START
        self.provider.fetch.side_effect=lambda settings:snapshot(self.t,settings=settings)
        self.saved={}
        def append(s):self.saved[s.id]=s;return True
        def summary(settings):
            rows=[p for p in self.saved.values() if p.settings.site_key==settings.site_key]
            return len(rows),({"received_at_utc":max(p.received for p in rows),"valid_to_utc":max(p.end for p in rows)} if rows else None)
        self.store.append.side_effect=append;self.store.summary.side_effect=summary
    def worker(self,settings=SETTINGS):
        return WeatherWorker(settings,self.store,self.status,threading.Event(),clock=lambda:self.t,provider=self.provider,pending=self.pending)
    def test_schedule_restart(self):
        w=self.worker();w.tick();w.tick()
        self.assertEqual(self.provider.fetch.call_count,1)
        self.assertEqual(self.status.get()["weather_shadow"]["snapshots"],1)
        self.assertIsNone(self.pending.read())
        self.t+=timedelta(hours=2);self.worker().tick()
        self.assertEqual(self.provider.fetch.call_count,1)
        self.t+=timedelta(hours=1);self.worker().tick()
        self.assertEqual(self.provider.fetch.call_count,2)
        self.assertEqual(len(self.saved),2)
    def test_provider_error_independent(self):
        self.provider.fetch.side_effect=TimeoutError("do not leak")
        w=self.worker();w.tick();w.tick()
        self.assertEqual(self.provider.fetch.call_count,1)
        s=self.status.get();self.assertEqual(s["weather_shadow"]["error_code"],"OPEN_METEO_ERROR")
        self.assertNotIn("do not leak",str(s));self.assertEqual(s["collector"],"WAITING")
        self.assertFalse(s["actuation"])
        self.t+=timedelta(minutes=15);w.tick();self.assertEqual(self.provider.fetch.call_count,2)
    def test_disabled_no_io(self):
        self.worker(replace(SETTINGS,enabled=False)).tick()
        self.store.summary.assert_not_called();self.provider.fetch.assert_not_called()
        self.assertEqual(self.status.get()["weather_shadow"]["state"],"DISABLED")
    def test_sql_failure_before_fetch(self):
        self.store.summary.side_effect=RuntimeError("db secret")
        self.worker().tick();self.provider.fetch.assert_not_called()
        self.assertEqual(self.status.get()["weather_shadow"]["error_code"],"MARIADB_ERROR")
    def test_failed_write_restart_preserves_real_receipt(self):
        save=self.store.append.side_effect
        self.store.append.side_effect=OSError("db")
        self.worker().tick();pending=self.pending.read()
        self.assertEqual(pending.received,START)
        self.assertEqual(pending.raw,raw())
        self.t+=timedelta(minutes=15);self.store.append.side_effect=save
        self.worker().tick()
        self.assertEqual(len(self.saved),1);self.assertEqual(self.saved[pending.id].received,START)
        self.assertEqual(self.provider.fetch.call_count,1);self.assertIsNone(self.pending.read())
    def test_pending_tamper_fails_closed(self):
        self.pending.write(snapshot());obj=json.loads(self.pending.path.read_text());obj["id"]="0"*64
        self.pending.path.write_text(json.dumps(obj));self.worker().tick()
        self.assertEqual(self.status.get()["weather_shadow"]["error_code"],"PENDING_FILE_ERROR")
        self.provider.fetch.assert_not_called();self.assertTrue(self.pending.path.exists())
    def test_stale_status(self):
        self.worker().tick()
        self.assertEqual(self.status.view(START+timedelta(hours=5))["weather_shadow"]["state"],"STALE")
