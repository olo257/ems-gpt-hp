import math
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from threading import Event
from unittest.mock import Mock
import numpy as np
from ems_gpt_hp.garage_thermal import evaluate_two_zone, step_two
from ems_gpt_hp.garage_worker import GarageSettings, GarageReader, GarageWorker, means, Q, next_garage_check
from ems_gpt_hp.thermal_calibration import FireplaceSettings, TWO_ZONE_CONTRACT
from ems_gpt_hp.learning_app import Status
from ems_gpt_hp.weather_shadow import WeatherSettings
from test_learning_app import MAPPING

START=datetime(2026,12,1,tzinfo=timezone.utc)
FP=FireplaceSettings(enabled=True)
PARAMS={"home_capacity_kwh_k":8.,"garage_capacity_kwh_k":3.,
        "home_loss_kw_k":.14,"garage_loss_kw_k":.12,"exchange_kw_k":.08,
        "garage_heat_fraction":.15,"floor_delay_h":2.,
        "home_wind_kw_k_per_kmh":.0015,"garage_wind_kw_k_per_kmh":.002,
        "home_solar_kw_per_kwm2":2.,"garage_solar_kw_per_kwm2":.6,
        "home_internal_gain_kw":.35,"garage_internal_gain_kw":.15,"fireplace_gain_kw":2.5}


def fixture(days=18,garage_fraction=.15):
    """Independent synthetic trapezoid update with known coupled balance."""
    raw=[];climate={};rad={};prev=None;temp=np.array([22.,16.]);q=2.
    for i in range(days*96):
        t=START+i*Q
        outdoor=1+3*math.sin(i/61)+2*math.cos(i/17)
        wind=5+3*math.sin(i/19)+math.cos(i/7)
        sun=max(0,400*math.sin((i%96-24)*math.pi/48))*(.8+.15*math.cos(i/103))
        heat=2.8+1.6*math.sin(i/9)+.8*math.cos(i/61)
        if i%96 in range(20,25):heat=0
        exp=math.exp(-.25/2);d=heat+(q-heat)*(1-exp)*8;q=heat+(q-heat)*exp
        ah=.14+.0015*wind;ag=.12+.002*wind;k=.08
        aa=np.array([[-(ah+k)/8,k/8],[k/3,-(ag+k)/3]])
        ba=np.array([(ah*outdoor+2*sun/1000+.35+d*(1-garage_fraction)+2.5*FP.profile(t))/8,
                      (ag*outdoor+.6*sun/1000+.15+d*garage_fraction)/3])
        if prev is not None:
            old_a,old_b=prev
            temp=np.linalg.solve(np.eye(2)-.125*aa,(np.eye(2)+.125*old_a)@temp+.125*(old_b+ba))
        prev=aa,ba
        raw.append(dict(slot_start_utc=t,room=float(temp[0]),outdoor=outdoor,wind=wind,mode="DHW" if heat==0 else "HEAT",signed_water_proxy_kw=heat if heat else None,dhw=0.,cool=0.,source="SYNTHETIC"))
        climate[t]={"temperature":float(temp[1]),"humidity":50+10*math.sin(i/17)}
        rad[t]=(sun,"a"*64)
    return raw,climate,rad,START+days*96*Q


class TwoZone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.raw,cls.climate,cls.rad,cls.end=fixture()
    def evaluate(self,raw=None,climate=None,cutover=START,rad=None,end=None):
        return evaluate_two_zone(self.raw if raw is None else raw,self.climate if climate is None else climate,self.rad if rad is None else rad,end or self.end,40,cutover,fireplace=FP)
    def test_synthetic_parameters_and_both_horizons(self):
        r=self.evaluate();self.assertEqual(r["status"],"RESEARCH_ACCEPTED",r)
        for k,v in PARAMS.items():self.assertAlmostEqual(r["parameters"][k],v,places=3,msg=k)
        for h in ("6","12","24"):
            for z in ("home","garage"):self.assertLess(r["validation"][h][z]["rmse_c"],.001)
        self.assertFalse(r["actuation"]);self.assertEqual(r["contract"],TWO_ZONE_CONTRACT)
    def test_zero_garage_direct_heat_is_identifiable(self):
        raw,g,rad,end=fixture(garage_fraction=0)
        r=self.evaluate(raw,g,rad=rad,end=end);self.assertEqual(r["status"],"RESEARCH_ACCEPTED",r)
        self.assertAlmostEqual(r["parameters"]["garage_heat_fraction"],0,places=6)
    def test_cutover_excludes_prior_location_and_hash(self):
        cut=START+12*Q
        a=self.evaluate(cutover=cut)
        changed={t:dict(v,temperature=44.) if t<cut else v for t,v in self.climate.items()}
        self.assertEqual(a,self.evaluate(climate=changed,cutover=cut))
        self.assertEqual(a["window_start_utc"],cut.isoformat())
    def test_humidity_is_archived_not_required_for_heat(self):
        a=self.evaluate(climate={t:{"temperature":v["temperature"]} for t,v in self.climate.items()})
        self.assertEqual(a["status"],"RESEARCH_ACCEPTED");self.assertEqual(a["garage_humidity_quarters"],0)
    def test_missing_and_corrupted_holdout_rejected(self):
        cut=int(len(self.raw)*.8)
        bad={t:dict(v,temperature=v["temperature"]+2*math.sin(i/5)) if i>=cut else v for i,(t,v) in enumerate(self.climate.items())}
        a=self.evaluate(climate=bad);self.assertEqual(a["status"],"HOLDOUT_REJECTED",a);self.assertIsNone(a["parameters"])
        missing={t:v for i,(t,v) in enumerate(self.climate.items()) if i<cut or i%20!=0}
        a=self.evaluate(climate=missing);self.assertEqual(a["status"],"INSUFFICIENT_HOLDOUT",a)
    def test_short_history_no_fit(self):
        a=self.evaluate(end=START+6*Q);self.assertFalse(a["accepted"]);self.assertIsNone(a["parameters"])
    def test_unidentifiable_constant_garage(self):
        a=self.evaluate(climate={t:dict(v,temperature=18.) for t,v in self.climate.items()})
        self.assertFalse(a["accepted"]);self.assertIsNone(a["parameters"])
    def test_exchange_conserves_combined_energy(self):
        p={**PARAMS,"home_loss_kw_k":0.,"garage_loss_kw_k":0.,"home_wind_kw_k_per_kmh":0.,"garage_wind_kw_k_per_kmh":0.,"home_internal_gain_kw":0.,"garage_internal_gain_kw":0.}
        init=np.array([22.,16.]);after=step_two(init,(0,0,0,0),(0,0,0,0),p)
        self.assertAlmostEqual(np.dot([8,3],after),np.dot([8,3],init));self.assertLess(after[0],22.);self.assertGreater(after[1],16.)


class GarageArchive(unittest.TestCase):
    def setUp(self):self.settings=GarageSettings(True,"sensor.garage_temp","sensor.garage_rh",START)
    def payload(self):
        return {"service_response":{"statistics":{eid:[{"start":(START+i*timedelta(minutes=5)).isoformat(),"end":(START+(i+1)*timedelta(minutes=5)).isoformat(),"mean":(15+i if k=="temperature" else 45+i)} for i in range(3)] for k,eid in self.settings.entities.items()}}}
    def test_complete_native_means_independent_missing(self):
        p=self.payload();rows=means(p,self.settings,START,START+Q,set(self.settings.entities))
        self.assertEqual(rows,[(START,"temperature",16.),(START,"humidity",46.)])
        p["service_response"]["statistics"][self.settings.humidity_entity][1]["mean"]=None
        self.assertEqual(means(p,self.settings,START,START+Q,set(self.settings.entities)),[(START,"temperature",16.)])
    def test_invalid_grid_and_duplicates_rejected(self):
        p=self.payload();p["service_response"]["statistics"][self.settings.temperature_entity].append(p["service_response"]["statistics"][self.settings.temperature_entity][0])
        with self.assertRaises(ValueError):means(p,self.settings,START,START+Q,{"temperature"})
    def test_scope_and_explicit_cutover(self):
        with self.assertRaises(ValueError):GarageSettings(True,"sensor.one","sensor.two",START+timedelta(minutes=1))
        with self.assertRaises(ValueError):GarageSettings(True,"sensor.one","sensor.one",START)
        with self.assertRaises(ValueError):GarageSettings(True,"sensor.one","sensor.two",START.replace(tzinfo=None))
        self.assertNotEqual(self.settings.scope,GarageSettings(True,self.settings.temperature_entity,self.settings.humidity_entity,START+Q).scope)
    def test_reader_never_requests_pre_move_or_wrong_unit(self):
        payload=self.payload();del payload["service_response"]["statistics"][self.settings.humidity_entity]
        req=Mock(return_value=payload);reader=GarageReader("token",MAPPING,self.settings,request=req,state_reader=Mock(return_value=[{"entity_id":self.settings.temperature_entity,"attributes":{"unit_of_measurement":"°C"}},{"entity_id":self.settings.humidity_entity,"attributes":{"unit_of_measurement":"°C"}}]))
        self.assertEqual(reader.units(),{"temperature"})
        with self.assertRaises(ValueError):reader.read(START-Q,START+Q,{"temperature"})
        req.assert_not_called();self.assertEqual(reader.read(START,START+Q,{"temperature"}),[(START,"temperature",16.)])
    def test_worker_archives_after_activation_only_and_isolated(self):
        opts=SimpleNamespace(garage=self.settings,history_days=40,thermal_calibration_enabled=False)
        archive=Mock();archive.read.side_effect=[{}, {START:{"temperature":16.,"humidity":46.}}]
        reader=Mock();reader.units.return_value={"temperature","humidity"};reader.read.return_value=[(START,"temperature",16.)]
        status=Status();status.update(database="CONNECTED")
        w=GarageWorker(opts,archive,reader,Mock(),Mock(),status,Event(),clock=lambda:START+Q+timedelta(minutes=5))
        w.tick();reader.read.assert_called_once_with(START,START+Q,{"temperature","humidity"})
        self.assertEqual(status.get()["garage_thermal"]["temperature_quarters"],1)
        self.assertFalse(status.get()["garage_thermal"]["actuation"])
        archive.read.side_effect=RuntimeError
        w.tick();self.assertEqual(status.get()["garage_thermal"]["state"],"UNAVAILABLE")
        self.assertEqual(status.get()["database"],"CONNECTED")
    def test_disabled_no_io(self):
        opts=SimpleNamespace(garage=GarageSettings());m=Mock();status=Status()
        GarageWorker(opts,m,m,m,m,status,Event()).tick();self.assertFalse(m.mock_calls)


class GarageCadence(unittest.TestCase):
    def test_phase_not_restart_time_or_day_boundary(self):
        for offset,expected in ((0,310),(300,310),(309,310),(310,1210),(899,1210),(900,1210)):
            self.assertEqual(next_garage_check(START+timedelta(seconds=offset)),START+timedelta(seconds=expected))
        self.assertEqual(next_garage_check(START-timedelta(seconds=1)),START+timedelta(seconds=310))

    def test_loop_uses_deadline_and_accounts_for_runtime(self):
        stop=Mock();stop.is_set.side_effect=[False,True]
        w=GarageWorker(None,None,None,None,None,None,stop,
                       clock=Mock(side_effect=[START+timedelta(minutes=4),START+timedelta(minutes=4,seconds=20)]))
        w.tick=Mock();w.loop()
        w.tick.assert_called_once();stop.wait.assert_called_once_with(50)

    def test_check_crossing_deadline_catches_up_not_full_quarter_later(self):
        stop=Mock();stop.is_set.side_effect=[False,True]
        w=GarageWorker(None,None,None,None,None,None,stop,
                       clock=Mock(side_effect=[START+timedelta(minutes=4),START+timedelta(minutes=5,seconds=20)]))
        w.tick=Mock();w.loop();stop.wait.assert_called_once_with(0)

    def test_stable_rh_native_bins_are_valid_no_interpolation(self):
        settings=GarageSettings(True,"sensor.garage_temp","sensor.garage_rh",START)
        payload={"service_response":{"statistics":{settings.humidity_entity:[
            {"start":(START+i*timedelta(minutes=5)).isoformat(),"end":(START+(i+1)*timedelta(minutes=5)).isoformat(),"mean":45}
            for i in range(3)]}}}
        self.assertEqual(means(payload,settings,START,START+Q,{"humidity"}),[(START,"humidity",45.)])
        payload["service_response"]["statistics"][settings.humidity_entity][1]["mean"]=None
        self.assertEqual(means(payload,settings,START,START+Q,{"humidity"}),[])
