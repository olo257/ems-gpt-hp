import json
import math
import threading
import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from ems_gpt_hp.thermal_radiation import parse, Satellite, ENDPOINT, MODEL
from ems_gpt_hp.thermal_calibration import evaluate, heat_input, step
from ems_gpt_hp.thermal_worker import ThermalWorker
from ems_gpt_hp.learning_app import Status
from ems_gpt_hp.weather_shadow import WeatherSettings
from ems_gpt_hp.learning_data import as_quarters

START=datetime(2026,12,1,tzinfo=timezone.utc)
Q=timedelta(minutes=15)


def payload(times, values, units='W/m²', offset=0):
    return json.dumps({'utc_offset_seconds':offset,'hourly_units':{'time':'unixtime','shortwave_radiation':units},
                       'hourly':{'time':times,'shortwave_radiation':values}}).encode()


def series(days=20):
    # Synthetic consistency exercise, not measurements from user installation.
    # Independently integrate effective storage and room midpoint equations.
    raw=[];rad={};forces=[];q=2.;room=22.;dt=.25;tau=2.
    for i in range(days*96):
        t=START+i*Q
        outdoor=1+3*math.sin(i/61)+2*math.cos(i/17)
        wind=5+3*math.sin(i/19)+math.cos(i/7)
        ghi=max(0,400*math.sin((i%96-24)*math.pi/48))*(.8+.15*math.cos(i/103))
        heat=2.8+1.6*math.sin(i/9)+.8*math.cos(i/61)
        if i%96 in range(20,25):heat=0
        mode='DHW' if heat==0 else 'HEAT'
        d=heat+(q-heat)*(1-math.exp(-dt/tau))*tau/dt;q=heat+(q-heat)*math.exp(-dt/tau)
        forces.append((outdoor,wind,ghi/1000,d))
        if i:
            a,w,s,h=forces[-2];b,v,z,j=forces[-1]
            ua=.14+.0015*w;ub=.14+.0015*v;c=8/dt
            room=(room*(c-ua/2)+(ua*a+ub*b+2*(s+z)+h+j)/2+.35)/(c+ub/2)
        raw.append(dict(slot_start_utc=t,room=room,outdoor=outdoor,wind=wind,mode=mode,
                        signed_water_proxy_kw=heat if mode=='HEAT' else None,dhw=0,cool=0,source='SYNTHETIC'))
        rad[t]=(ghi,'a'*64)
    return raw,rad,START+days*96*Q


class TestRadiation(unittest.TestCase):
    def test_native_15_backward_mean_and_real_zero(self):
        t=int(START.timestamp());raw=payload([t,t+900,t+1800],[999,0,180]);r=parse(raw,START,START+2*Q)
        self.assertEqual(r[START],(0.,900,sha256(raw).hexdigest()));self.assertEqual(r[START+Q][0],180)
    def test_native_10_overlap_preserves_energy(self):
        t=int(START.timestamp());r=parse(payload([t,t+600,t+1200,t+1800],[999,30,90,150]),START,START+2*Q)
        self.assertAlmostEqual(r[START][0],50);self.assertAlmostEqual(r[START+Q][0],130)
        self.assertAlmostEqual(sum(v[0]*.25 for v in r.values()),(30+90+150)/6)
    def test_null_not_zero_or_partial(self):
        t=int(START.timestamp());self.assertEqual(parse(payload([t,t+600,t+1200,t+1800],[1,30,None,150]),START,START+2*Q),{})
    def test_last_source_interval_crosses_cutoff(self):
        t=int(START.timestamp());self.assertEqual(parse(payload([t,t+1800],[1,30]),START,START+Q),{})
    def test_wrong_units_offset_times_and_value(self):
        t=int(START.timestamp())
        for raw in (payload([t,t+900],[0,2],'kW/m²'),payload([t,t+900],[0,2],offset=3600),payload([t,t+600,t+1800],[0,2,3]),payload([t,t+900],[0,-1]),payload([t,t+900],[0,True])):
            with self.subTest(raw=raw),self.assertRaises(ValueError):parse(raw,START,START+2*Q)
    def test_provider_fixed_endpoint_native_past_no_forecast(self):
        t=int(START.timestamp());response=Mock(status=200);response.geturl.return_value=ENDPOINT;response.read.return_value=payload([t,t+900],[1,2]);ctx=Mock();ctx.__enter__=Mock(return_value=response);ctx.__exit__=Mock(return_value=False);opener=Mock(return_value=ctx)
        r=Satellite(opener).fetch(WeatherSettings(),START,START+Q,40)
        self.assertEqual(r[START][0],2);url=opener.call_args.args[0].full_url
        for x in ('models='+MODEL,'temporal_resolution=native','past_days=40','timeformat=unixtime'):self.assertIn(x,url)
        response.geturl.return_value='https://invalid.test/'
        with self.assertRaises(ValueError):Satellite(opener).fetch(WeatherSettings(),START,START+Q,40)


class TestThermalModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.raw,cls.rad,cls.end=series()
    def test_synthetic_known_parameters_independent_horizons(self):
        r=evaluate(self.raw,self.rad,self.end,40)
        self.assertEqual(r['status'],'RESEARCH_ACCEPTED',r)
        p=r['parameters'];self.assertAlmostEqual(p['loss_kw_k'],.14,places=3);self.assertAlmostEqual(p['room_capacity_kwh_k'],8,places=2);self.assertEqual(p['floor_delay_h'],2)
        for h in ('6','12','24'):
            self.assertGreaterEqual(r['validation'][h]['blocks'],2);self.assertLess(r['validation'][h]['rmse_c'],.001)
        self.assertFalse(r['actuation'])
    def test_missing_radiation_remains_missing(self):
        r=evaluate(self.raw,{},self.end,40);self.assertEqual(r['status'],'MISSING_RADIATION');self.assertIsNone(r['parameters'])
    def test_no_holdout_tuning_and_reject_bad_room(self):
        raw=[dict(r) for r in self.raw];cut=int(len(raw)*.8)
        for i in range(cut,len(raw)):raw[i]['room']+=2*math.sin(i/6)
        r=evaluate(raw,self.rad,self.end,40);self.assertEqual(r['status'],'HOLDOUT_REJECTED',r);self.assertIsNone(r['parameters']);self.assertFalse(r['accepted'])
        self.assertNotEqual(r['input_sha256'],evaluate(self.raw,self.rad,self.end,40)['input_sha256'])
    def test_short_actual_history_not_calendar_span(self):
        r=evaluate(self.raw[:96],self.rad,START+96*Q,40);self.assertEqual(r['status'],'INSUFFICIENT_HISTORY')
    def test_missing_temperature_breaks_holdout(self):
        raw=[dict(r) for r in self.raw];cut=int(len(raw)*.8)
        for i in range(cut,len(raw),20):raw[i]['room']=None
        r=evaluate(raw,self.rad,self.end,40);self.assertEqual(r['status'],'INSUFFICIENT_HOLDOUT');self.assertIsNone(r['parameters'])
    def test_no_solar_excitation(self):
        r=evaluate(self.raw,{t:(0,'a'*64) for t in self.rad},self.end,40)
        self.assertEqual(r['status'],'UNIDENTIFIABLE_PARAMETERS')
    def test_signed_circuit_and_known_dhw_not_unknown(self):
        for mode,heat,dhw,cool,want in [('HEAT',2,0,0,2),('DEFROST',-1,0,0,-1),('DEFROST',None,0,0,None),('DHW',None,1,0,0),('MIXED',1,0,0,1),('MIXED',1,.2,0,None),('UNKNOWN',None,0,0,None),('COOL',-1,0,1,None)]:
            q=as_quarters([dict(slot_start_utc=START,mode=mode,signed_water_proxy_kw=heat,dhw=dhw,cool=cool)],START+Q,1)[0]
            self.assertEqual(heat_input(q),want)
    def test_minute_mixed_override_is_counted_not_invented(self):
        raw=[dict(r) for r in self.raw];old=raw[300]['signed_water_proxy_kw'];raw[300].update(mode='MIXED',signed_water_proxy_kw=None)
        r=evaluate(raw,self.rad,self.end,40,{raw[300]['slot_start_utc']:old})
        self.assertEqual(r['minute_circuit_quarters'],1);self.assertEqual(r['status'],'RESEARCH_ACCEPTED',r)


class TestWorker(unittest.TestCase):
    def test_disabled_no_io(self):
        opts=SimpleNamespace(thermal_calibration_enabled=False);status=Status();m=Mock();worker=ThermalWorker(opts,m,m,status,threading.Event(),provider=m,clock=lambda:START)
        worker.tick();self.assertEqual(status.get()['thermal_calibration']['state'],'DISABLED');self.assertFalse(m.mock_calls)
    def test_provider_failure_uses_durable_archive_and_records_attempt(self):
        opts=SimpleNamespace(thermal_calibration_enabled=True,weather=WeatherSettings(),history_days=40,learning_interval_hours=24,entities={"room":"sensor.room","outdoor":"sensor.outdoor"},shared_temperature_from=None)
        history=Mock();history.quarters.return_value=[];store=Mock();store.radiation.return_value={};store.latest.return_value=None;store.minute_circuit.return_value={};provider=Mock();provider.fetch.side_effect=TimeoutError
        status=Status();status.update(database='CONNECTED');w=ThermalWorker(opts,history,store,status,threading.Event(),provider=provider,clock=lambda:START)
        w.tick();store.append_radiation.assert_not_called();store.append_run.assert_called_once();self.assertEqual(status.get()['thermal_calibration']['archive_error'],'RADIATION_PROVIDER_UNAVAILABLE')
    def test_schema_error_isolated(self):
        opts=SimpleNamespace(thermal_calibration_enabled=True,weather=WeatherSettings(),history_days=40,learning_interval_hours=24,entities={"room":"sensor.room","outdoor":"sensor.outdoor"},shared_temperature_from=None)
        history=Mock();store=Mock();store.radiation.side_effect=RuntimeError;provider=Mock();status=Status();status.update(database='CONNECTED');w=ThermalWorker(opts,history,store,status,threading.Event(),provider=provider,clock=lambda:START)
        w.tick();self.assertEqual(status.get()['thermal_calibration']['state'],'UNAVAILABLE');self.assertEqual(status.get()['database'],'CONNECTED');provider.fetch.assert_not_called()

    def test_option_and_stale_status(self):
        from test_learning_app import options
        self.assertFalse(options().thermal_calibration_enabled)
        self.assertTrue(options(thermal_calibration_enabled=True).thermal_calibration_enabled)
        with self.assertRaises(ValueError):options(thermal_calibration_enabled="true")
        status=Status();status.update(thermal_calibration={"state":"IDLE","checked_at_utc":START.isoformat(),"latest":{"status":"RESEARCH_ACCEPTED"}})
        self.assertEqual(status.view(START+timedelta(minutes=31))["thermal_calibration"]["state"],"STALE")
        self.assertNotIn("latest",status.view(START+timedelta(minutes=31))["thermal_calibration"])
