import unittest
from datetime import datetime,timedelta,timezone
import numpy as np
from ems_gpt_hp.multizone import (ZoneSettings,zone_values,track,nnls,physical,features,evaluate_zones,SENSORS)
from ems_gpt_hp.thermal_calibration import MIN_TRAIN,MIN_BLOCKS,ROOM_RMSE_LIMIT,ROOM_MAX_LIMIT,MIN_IMPROVEMENT

class MultiZoneTests(unittest.TestCase):
    def test_geometry_and_distinct_sensors(self):
        z=ZoneSettings.load({})
        self.assertAlmostEqual(sum(v["volume_m3"] for v in z.metadata().values()),362.4)
        self.assertEqual(zone_values([24,26,18,23,22,23,16]),[25.,21.,23.,16.])
        self.assertIsNone(zone_values([24,None,18,23,22,23,16])[0])
        z=ZoneSettings.load({"thermal_zone_geometry_json":"[[50.4,3.6],[36.8,2.6],[31.6,2.6],[32.2,2.6]]",
                             "thermal_zone_room_areas_json":"[11.5,11.5,13.8]"})
        self.assertAlmostEqual(sum(v["volume_m3"] for v in z.metadata().values()),443.)
        self.assertAlmostEqual(zone_values([24,26,18,23,22,23,16],z.room_areas)[1],(18*11.5+23*11.5+22*13.8)/36.8)
        with self.assertRaises(ValueError):ZoneSettings.load({"thermal_multizone_enabled":True})
    def test_labels_are_optional_validated_and_not_geometry(self):
        plain=ZoneSettings.load({})
        labelled=ZoneSettings.load({"thermal_zone_labels_json":'{"room1":"Study","bath":"Small bathroom"}'})
        self.assertEqual(dict(labelled.labels),{"room1":"Study","bath":"Small bathroom"})
        self.assertEqual(plain.metadata(),labelled.metadata())
        for raw in ('[]','{"unknown":"Room"}','{"room1":""}','{"room1":12}'):
            with self.assertRaises(ValueError):ZoneSettings.load({"thermal_zone_labels_json":raw})
    def test_floor_delay_resets_and_retains_signed_energy(self):
        v=track([2.]*20+[None]+[-2.]*20,.5)
        self.assertEqual(v[10],2.)
        self.assertIsNone(v[21])
        self.assertEqual(v[-1],-2.)
    def test_nnls_and_symmetric_conservation(self):
        rng=np.random.default_rng(42);x=rng.normal(size=(500,5));target=np.array([.2,0.,.4,0.,2.])
        np.testing.assert_allclose(nnls(x,x@target),target,atol=1e-8)
        f=features(np.array([25,22,20,16]),0.,0.,0.,2.,0.,False)
        np.testing.assert_allclose(f[:,20:26].sum(axis=0),np.zeros(6))
    def test_physical_heat_shares(self):
        beta=np.zeros(26);beta[:20:5]=[.02,.02,.01,.01];beta[1:20:5]=.005
        p=physical(beta,ZoneSettings().geometry,1.,False)
        self.assertIsNotNone(p);self.assertAlmostEqual(sum(p["heat_shares"]),1)
        self.assertAlmostEqual(sum(p["capacity_kwh_per_k"]),1/.06)
    def test_incomplete_measurements_are_not_synthetic(self):
        t=datetime(2027,1,1,tzinfo=timezone.utc)
        ids=tuple("sensor."+k for k in SENSORS)
        raw=[dict(slot_start_utc=t,room=25.,outdoor=0.,wind=1.,mode="HEAT",signed_water_proxy_kw=2.)]
        r=evaluate_zones(raw,{t:(0.,"x")},t+timedelta(minutes=15),1,{}, {t:{e:22. for e in ids[:-1]}},ids,ZoneSettings())
        self.assertFalse(r["accepted"]);self.assertEqual(r["training_pairs"],0)
        self.assertEqual(r["daily_local"]["2027-01-01"]["direct_temperatures"],0)
        self.assertEqual(r["thresholds"],dict(training_pairs=MIN_TRAIN,blocks_per_horizon=MIN_BLOCKS,
                 rmse_c=ROOM_RMSE_LIMIT,max_abs_c=ROOM_MAX_LIMIT,minimum_improvement_pct=MIN_IMPROVEMENT*100))
    def test_synthetic_closed_loop_fit_and_holdout(self):
        # Independent exogenous drivers, known symmetric thermal exchange, no
        # fireplace. Synthetic only, never persisted to live database.
        t=datetime(2026,12,15,tzinfo=timezone.utc);n=1400
        ids=tuple("sensor."+k for k in SENSORS);settings=ZoneSettings()
        rng=np.random.default_rng(42)
        heat=(2.7+1.4*np.sin(np.arange(n)*.11)+rng.uniform(-.3,.3,n)).tolist()
        floor=track(heat,.5);geo=np.array([v[0] for v in settings.geometry]);weights=geo/geo.sum()
        beta=np.zeros(26);beta[:20:5]=[.015,.016,.009,.01]
        beta[1:20:5]=[.004,.003,.002,.003]
        beta[2:20:5]=[.03,.01,.004,.006]
        beta[3:20:5]=[.02,.015,.008,.004]
        beta[4:20:5]=[.0001,.00015,.00009,.0001]
        beta[20:26]=[.002,.001,.0008,.001,.0005,.001]
        z=np.array([22.,21.,22.,17.]);raw=[];rad={};meas={}
        for i in range(n):
            stamp=t+i*timedelta(minutes=15)
            o=4+3*np.sin(i*.027)+rng.uniform(-.2,.2)
            wind=4+2*np.sin(i*.019)+rng.uniform(-.2,.2)
            sun=500*max(0.,np.sin(i*.065))+rng.uniform(0,20)
            raw.append(dict(slot_start_utc=stamp,room=float(z[0]),outdoor=float(o),wind=float(wind),mode="HEAT",signed_water_proxy_kw=heat[i]))
            rad[stamp]=(float(sun),"s")
            meas[stamp]=dict(zip(ids,[float(z[0])]*2+[float(z[1])]*3+[float(z[2]),float(z[3])]))
            q=floor[i] if floor[i] is not None else heat[i]
            z=z+.25*(features(z,o,sun,wind,q,0.,False)@beta)/weights
        r=evaluate_zones(raw,rad,t+n*timedelta(minutes=15),15,{},meas,ids,settings)
        self.assertEqual(r["status"],"RESEARCH_ACCEPTED",r.get("validation"))
        self.assertTrue(r["accepted"])
        self.assertGreaterEqual(r["training_pairs"],MIN_TRAIN)
        self.assertAlmostEqual(sum(r["parameters"]["heat_shares"]),1.)
        self.assertIn("latest",r)
