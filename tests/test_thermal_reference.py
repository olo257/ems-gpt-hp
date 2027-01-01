import math
import unittest
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
import numpy as np
from ems_gpt_hp.thermal_reference import REFERENCE_FROM, PARAMETERS, evaluate_reference, reference_metadata
from ems_gpt_hp.thermal_calibration import FireplaceSettings, REFERENCE_V2_CONTRACT, TWO_ZONE_CONTRACT
from ems_gpt_hp.thermal_worker import ThermalStore
from ems_gpt_hp.garage_worker import GarageWorker, GarageSettings, Q
from ems_gpt_hp.learning_app import Status
from ems_gpt_hp.weather_shadow import WeatherSettings
from ems_gpt_hp.shared_temperature import ESTIMATED_SOURCE
from test_learning_app import MAPPING

FP=FireplaceSettings(enabled=True)


def fixture(days=10):
    # Independent generator of the frozen hypothesis, with varying heat/weather.
    raw=[];climate={};rad={};prev=None;temp=np.array([22.,16.]);q=2.8
    for i in range(days*96):
        t=REFERENCE_FROM+i*Q
        o=1+3*math.sin(i/61)+2*math.cos(i/17)
        w=5+3*math.sin(i/19)+math.cos(i/7)
        s=max(0,400*math.sin((i%96-24)*math.pi/48))*(.8+.15*math.cos(i/103))
        h=2.8+1.6*math.sin(i/9)+.8*math.cos(i/61)
        e=math.exp(-.25/3);d=h+(q-h)*(1-e)*12;q=h+(q-h)*e
        ah=.15+.0015*w;ag=.045+.0005*w;k=.05
        a=np.array([[-(ah+k)/5.8,k/5.8],[k/3.5,-(ag+k)/3.5]])
        b=np.array([(ah*o+3*s/1000+.3+d*.9+3*FP.profile(t))/5.8,
                    (ag*o+.5*s/1000+.1+d*.1)/3.5])
        if prev is not None:
            aa,bb=prev
            temp=np.linalg.solve(np.eye(2)-.125*a,(np.eye(2)+.125*aa)@temp+.125*(bb+b))
        prev=a,b
        raw.append(dict(slot_start_utc=t,room=float(temp[0]),outdoor=o,wind=w,mode='HEAT',signed_water_proxy_kw=h))
        climate[t]={'temperature':float(temp[1]),'humidity':50.}
        rad[t]=(s,'a'*64)
    return raw,climate,rad,REFERENCE_FROM+days*96*Q


class ReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.raw,cls.climate,cls.rad,cls.end=fixture()
    def evaluate(self,raw=None,climate=None,rad=None,end=None,cutover=REFERENCE_FROM):
        return evaluate_reference(self.raw if raw is None else raw,self.climate if climate is None else climate,self.rad if rad is None else rad,
            end or self.end,40,cutover,fireplace=FP)
    def test_fixed_model_meets_thresholds_but_never_accepted(self):
        r=self.evaluate();self.assertEqual(r['status'],'REFERENCE_THRESHOLDS_MET',r)
        self.assertTrue(r['thresholds_met']);self.assertFalse(r['accepted']);self.assertFalse(r['actuation']);self.assertIsNone(r['parameters'])
        self.assertEqual(r['training_pairs'],0);self.assertEqual(r['reference_parameters'],dict(PARAMETERS));self.assertEqual(r['contract'],REFERENCE_V2_CONTRACT)
        for h in ('6','12','24'):
            for z in ('home','garage'):self.assertLess(r['validation'][h][z]['rmse_c'],.002)
    def test_no_training_period_leak_or_future_data(self):
        earlier=dict(self.raw[0],slot_start_utc=REFERENCE_FROM-Q,room=45.)
        later=dict(self.raw[0],slot_start_utc=self.end,room=45.)
        self.assertEqual(self.evaluate(),self.evaluate(raw=[earlier,*self.raw,later]))
        cutover=REFERENCE_FROM+8*Q
        r=self.evaluate(cutover=cutover);self.assertEqual(r['window_start_utc'],cutover.isoformat())
    def test_short_history_and_estimated_gaps(self):
        r=self.evaluate(end=REFERENCE_FROM+150*Q);self.assertEqual(r['status'],'INSUFFICIENT_REFERENCE_HISTORY');self.assertIn('6',r['validation']);self.assertFalse(r['thresholds_met'])
        raw=[dict(r,room_source=ESTIMATED_SOURCE) if i%20==0 else r for i,r in enumerate(self.raw)]
        r=self.evaluate(raw=raw);self.assertEqual(r['status'],'INSUFFICIENT_REFERENCE_HISTORY');self.assertEqual(r['validation']['6']['blocks'],0)
        self.assertEqual(self.evaluate(end=REFERENCE_FROM-Q)['history_quarters'],0)
    def test_garage_rejection_and_no_refit(self):
        climate={t:dict(v,temperature=v['temperature']+2*math.sin(i/4)) for i,(t,v) in enumerate(self.climate.items())}
        r=self.evaluate(climate=climate);self.assertEqual(r['status'],'REFERENCE_THRESHOLDS_NOT_MET');self.assertEqual(r['reference_parameters'],dict(PARAMETERS))
    def test_missing_power_resets_warmup_and_missing_radiation(self):
        raw=[dict(r,signed_water_proxy_kw=None) if i==200 else r for i,r in enumerate(self.raw)]
        a=self.evaluate();b=self.evaluate(raw=raw);self.assertGreaterEqual(a['evaluation_pairs']-b['evaluation_pairs'],48)
        a=self.evaluate(rad={});self.assertEqual(a['evaluation_pairs'],0);self.assertFalse(a['thresholds_met'])
    def test_reference_cannot_enter_accepted_store(self):
        connection=Mock();store=ThermalStore(connection)
        self.assertIsNone(store.latest('site',accepted=True,contract=REFERENCE_V2_CONTRACT));connection.assert_not_called()
        for changes in ({'accepted':True},{'parameters':dict(PARAMETERS)}):
            with self.assertRaises(ValueError):store.append_run('site',dict(self.evaluate(),**changes),self.end)
        connection.assert_not_called()
    def test_worker_reference_schedule_and_contract_isolated(self):
        settings=GarageSettings(True,'sensor.garage_temp','sensor.garage_rh',REFERENCE_FROM-Q)
        opts=SimpleNamespace(garage=settings,weather=WeatherSettings(enabled=True,latitude=52,longitude=21),fireplace=FP,history_days=40,
                             learning_interval_hours=6,entities=MAPPING,shared_temperature_from=None)
        store=Mock();store.latest.return_value=None;store.radiation.return_value={};store.minute_circuit.return_value={}
        history=Mock();history.quarters.return_value=[];status=Status();stop=Event();w=GarageWorker(opts,Mock(),Mock(),history,store,status,stop,clock=lambda:self.end)
        w.reference_tick(self.end,self.end,settings,{})
        report=store.append_run.call_args.args[1];self.assertEqual(report['contract'],REFERENCE_V2_CONTRACT)
        self.assertFalse(report['accepted']);self.assertNotEqual(report['contract'],TWO_ZONE_CONTRACT)
        w.reference_tick(self.end+Q,self.end+Q,settings,{})
        history.quarters.assert_called_once()
        status.update(garage_thermal={'state':'IDLE','latest':{'accepted':True}})
        store.radiation.side_effect=RuntimeError
        w.reference_tick(self.end+timedelta(hours=6),self.end+timedelta(hours=6),settings,{})
        self.assertEqual(status.get()['thermal_reference_v2']['state'],'UNAVAILABLE');self.assertTrue(status.get()['garage_thermal']['latest']['accepted'])
