import json
import math
import threading
import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from ems_gpt_hp.thermal_radiation import parse, Satellite, ENDPOINT, MODEL
from ems_gpt_hp.thermal_calibration import evaluate, heat_input, step, FireplaceSettings, FIREPLACE_CONTRACT, CONTRACT, HOUSE_TAUS, HOUSE_ALGORITHM_REVISION
from ems_gpt_hp.thermal_worker import ThermalWorker
from ems_gpt_hp.learning_app import Status
from ems_gpt_hp.weather_shadow import WeatherSettings
from ems_gpt_hp.learning_data import as_quarters

START=datetime(2026,12,1,tzinfo=timezone.utc)
Q=timedelta(minutes=15)


def payload(times, values, units='W/m²', offset=0):
    return json.dumps({'utc_offset_seconds':offset,'hourly_units':{'time':'unixtime','shortwave_radiation':units},
                       'hourly':{'time':times,'shortwave_radiation':values}}).encode()


def series(days=20, *, fireplace_gain=0., variable=False, tau=2.):
    # Synthetic consistency exercise, not measurements from user installation.
    # Independently integrate effective storage and room midpoint equations.
    raw=[];rad={};forces=[];q=2.;room=22.;dt=.25
    for i in range(days*96):
        t=START+i*Q
        outdoor=1+3*math.sin(i/61)+2*math.cos(i/17)
        wind=5+3*math.sin(i/19)+math.cos(i/7)
        ghi=max(0,400*math.sin((i%96-24)*math.pi/48))*(.8+.15*math.cos(i/103))
        heat=2.8+1.6*math.sin(i/9)+.8*math.cos(i/61)
        if i%96 in range(20,25):heat=0
        mode='DHW' if heat==0 else 'HEAT'
        d=heat+(q-heat)*(1-math.exp(-dt/tau))*tau/dt;q=heat+(q-heat)*math.exp(-dt/tau)
        # Independent synthetic nominal fire: Warsaw winter (UTC+1).
        hour=((i%96)/4+1)%24
        elapsed=(hour-22)%24
        f=1. if 18<=hour<22 else (2/.25*(math.exp(-elapsed/2)-math.exp(-(elapsed+.25)/2)) if elapsed<6 else 0.)
        # Keep last-quarter tail across UTC midnight, including local 00:00.
        if variable and (i//96)%2==0:f*=.15
        forces.append((outdoor,wind,ghi/1000,d,f))
        if i:
            a,w,s,h,f0=forces[-2];b,v,z,j,f1=forces[-1]
            ua=.14+.0015*w;ub=.14+.0015*v;c=8/dt
            room=(room*(c-ua/2)+(ua*a+ub*b+2*(s+z)+h+j)/2+.35+fireplace_gain*(f0+f1)/2)/(c+ub/2)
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
    def test_full_half_hour_grid_and_same_training_cohort(self):
        for tau in HOUSE_TAUS:
            with self.subTest(tau=tau):
                raw,rad,end=series(tau=tau)
                r=evaluate(raw,rad,end,40)
                self.assertEqual(r['status'],'RESEARCH_ACCEPTED',r)
                self.assertEqual(r['parameters']['floor_delay_h'],tau)
                self.assertEqual(r['candidate_floor_delays_h'],list(HOUSE_TAUS))
                self.assertEqual(r['tested_floor_delays_h'],list(HOUSE_TAUS))
                self.assertEqual(r['algorithm_revision'],HOUSE_ALGORITHM_REVISION)
                ds=r['floor_delay_diagnostics']
                self.assertEqual([x['warmup_quarters'] for x in ds],list(range(8,97,8)))
                self.assertEqual({x['common_training_pairs'] for x in ds},{r['training_pairs']})
                self.assertEqual([x['floor_delay_h'] for x in ds if x['state']=='SELECTED_TRAINING_ONLY'],[tau])
                self.assertFalse(r['actuation'])
                self.assertEqual(r['thresholds'],dict(training_pairs=672,blocks_per_horizon=2,rmse_c=.5,max_abs_c=1.5,minimum_improvement_pct=10.))

    def test_constrained_refit_beats_naive_clipping_and_preserves_bounds(self):
        import numpy as np
        from ems_gpt_hp.thermal_calibration import _fit
        rng=np.random.default_rng(42)
        x=rng.normal(size=(800,6));x[:,2]+=.7*x[:,3]
        coeff=np.array([.02,.0001,-.15,.2,.125,.1])
        y=x@coeff
        clipped=coeff.copy();clipped[2]=0
        details={}
        err,p,_=_fit(list(zip(x,y)),.5,details=details)
        self.assertLess(err,np.mean((x@clipped-y)**2))
        self.assertAlmostEqual(p["solar_gain_kw_per_kwm2"],0.)
        self.assertGreaterEqual(p["fireplace_gain_kw"],0)
        self.assertGreaterEqual(p["room_capacity_kwh_k"],.5)
        self.assertLessEqual(p["room_capacity_kwh_k"],200.)
        self.assertEqual(details["fit_method"],"PHYSICAL_CONSTRAINED_LS")
        self.assertGreater(details["constrained_training_rmse_c_per_h"],details["unconstrained_training_rmse_c_per_h"])
        self.assertIn("solar_gain_kw_per_kwm2",details["active_bounds"])

    def test_measurement_diagnostics_never_uses_holdout(self):
        raw=[dict(r) for r in self.raw];cut=int(len(raw)*.8)
        before=evaluate(raw,self.rad,self.end,40)
        for r in raw[cut:]:r["room"]+=1
        after=evaluate(raw,self.rad,self.end,40)
        self.assertEqual(before["measurement_diagnostics"],after["measurement_diagnostics"])

    def test_missing_input_excludes_long_warmups_without_relaxing_threshold(self):
        raw=[dict(r) for r in self.raw]
        for i in range(0,int(len(raw)*.8),32):
            raw[i].update(mode='UNKNOWN',signed_water_proxy_kw=None)
        r=evaluate(raw,self.rad,self.end,40)
        ds=r['floor_delay_diagnostics']
        self.assertEqual(len(ds),12)
        self.assertGreaterEqual(ds[0]['training_pairs'],672)
        self.assertEqual(ds[-1]['training_pairs'],0)
        self.assertEqual(ds[-1]['state'],'INSUFFICIENT_VALID_HISTORY')
        self.assertNotIn(6.,r['tested_floor_delays_h'])
        self.assertTrue(all(x['training_pairs']>=672 for x in ds if x['floor_delay_h'] in r['tested_floor_delays_h']))
        self.assertTrue(all(a['training_pairs']>=b['training_pairs'] for a,b in zip(ds,ds[1:])))

    def test_rejected_candidates_publish_diagnostics_not_coefficients(self):
        r=evaluate(self.raw,{t:(0,'a'*64) for t in self.rad},self.end,40)
        self.assertEqual(r['status'],'UNIDENTIFIABLE_PARAMETERS')
        self.assertIsNone(r['parameters'])
        self.assertEqual(r['fit_diagnostics']['NO_FEATURE_VARIATION'],12)
        for d in r['floor_delay_diagnostics']:
            self.assertEqual(d['fit_diagnostics'],{'NO_FEATURE_VARIATION':1})
            self.assertNotIn('parameters',d)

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


class TestFireplace(unittest.TestCase):
    def setUp(self):self.fp=FireplaceSettings(enabled=True)

    def test_schedule_local_time_exact_quarter_decay(self):
        def t(hour):return START+timedelta(hours=hour)
        self.assertEqual(self.fp.profile(t(16.75)),0)
        self.assertEqual(self.fp.profile(t(17)),1)
        self.assertEqual(self.fp.profile(t(20.75)),1)
        self.assertAlmostEqual(self.fp.profile(t(21)),8*(1-math.exp(-.125)))
        self.assertGreater(self.fp.profile(t(24)),0)
        self.assertEqual(self.fp.profile(t(27)),0)
        # 18:00 Warsaw = 16:00 UTC in summer.
        summer=datetime(2026,7,1,tzinfo=timezone.utc)
        self.assertEqual(self.fp.profile(summer+timedelta(hours=16)),1)
        self.assertEqual(self.fp.profile(summer+timedelta(hours=15.75)),0)

    def test_tail_elapsed_across_dst(self):
        # DST fall-back: 22:00 on Oct 24 is 20:00 UTC; the following local
        # 02:00 occurs twice, but tail must continue to decay in real time.
        a=datetime(2026,10,25,0,tzinfo=timezone.utc)
        self.assertAlmostEqual(self.fp.profile(a+timedelta(hours=1))/self.fp.profile(a),math.exp(-.5))
        self.assertEqual(self.fp.profile(a+timedelta(hours=2)),0)

    def test_config_validations(self):
        from test_learning_app import options
        self.assertFalse(options().fireplace.enabled)
        self.assertTrue(options(thermal_fireplace_enabled=True).fireplace.enabled)
        for kwargs in ({"enabled":"yes"},{"start_local":"18:05"},{"end_local":"17:00"},{"tail_hours":True},{"tail_hours":5},{"start_local":"02:00"}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):FireplaceSettings(**kwargs)

    def test_synthetic_known_fire_gain_and_same_cohort_ablation(self):
        raw,rad,end=series(fireplace_gain=2.5)
        r=evaluate(raw,rad,end,40,fireplace=self.fp)
        self.assertEqual(r["status"],"RESEARCH_ACCEPTED",r)
        self.assertEqual(r["contract"],FIREPLACE_CONTRACT)
        self.assertFalse(r["fireplace"]["measured"])
        self.assertAlmostEqual(r["parameters"]["fireplace_gain_kw"],2.5,places=3)
        self.assertAlmostEqual(r["parameters"]["loss_kw_k"],.14,places=3)
        self.assertAlmostEqual(r["parameters"]["room_capacity_kwh_k"],8,places=2)
        for h in ("6","12","24"):self.assertLess(r["validation"][h]["rmse_c"],.001)
        comparison=r["fireplace_comparison"]
        if comparison["status"]=="SAME_COHORT_FIXED_FLOOR_DELAY":
            for h in ("6","12","24"):
                self.assertEqual(comparison["validation"][h]["blocks"],r["validation"][h]["blocks"])
                self.assertGreater(comparison["validation"][h]["rmse_c"],r["validation"][h]["rmse_c"])
        else:self.assertEqual(comparison["status"],"UNIDENTIFIABLE_BASELINE")

    def test_disabled_identical_and_scope_input_changes(self):
        raw,rad,end=series()
        a=evaluate(raw,rad,end,40)
        self.assertEqual(a,evaluate(raw,rad,end,40,fireplace=FireplaceSettings()))
        self.assertEqual(a["contract"],CONTRACT)
        b=evaluate(raw,rad,end,40,fireplace=self.fp)
        c=evaluate(raw,rad,end,40,fireplace=FireplaceSettings(enabled=True,tail_hours=3))
        self.assertNotEqual(b["input_sha256"],c["input_sha256"])
        self.assertNotEqual(a["input_sha256"],b["input_sha256"])

    def test_incomplete_history_no_invented_gain(self):
        raw,rad,_=series(fireplace_gain=2.5)
        r=evaluate(raw[:96],rad,START+96*Q,40,fireplace=self.fp)
        self.assertFalse(r["accepted"]);self.assertIsNone(r["parameters"])
        self.assertEqual(r["contract"],FIREPLACE_CONTRACT)
        self.assertIn("outside_fireplace_schedule_balance",r)

    def test_outside_profile_uses_complete_dark_three_hour_blocks(self):
        # 04:00–07:00 local, complete stable rows (outside the nominal tail).
        start=START+timedelta(hours=3)
        raw=[dict(slot_start_utc=start+i*Q,room=23.,outdoor=3.,wind=0.,
                  mode="HEAT",signed_water_proxy_kw=3.,dhw=0,cool=0) for i in range(12)]
        rad={r["slot_start_utc"]:(0.,"a"*64) for r in raw}
        r=evaluate(raw,rad,start+12*Q,40,fireplace=self.fp)
        b=r["outside_fireplace_schedule_balance"]
        self.assertEqual(b["blocks"],1);self.assertEqual(b["window_h"],3)
        self.assertAlmostEqual(b["apparent_w_per_k_median"],150.)
        raw[4]["room"]=None
        self.assertEqual(evaluate(raw,rad,start+12*Q,40,fireplace=self.fp)["outside_fireplace_schedule_balance"]["blocks"],0)
        # Identical temperatures and power during the fire do not qualify.
        raw[4]["room"]=23.
        for r in raw:r["slot_start_utc"]+=timedelta(hours=15)
        rad={r["slot_start_utc"]:(0.,"a"*64) for r in raw}
        self.assertEqual(evaluate(raw,rad,start+timedelta(hours=18),40,fireplace=self.fp)["outside_fireplace_schedule_balance"]["blocks"],0)

    def test_unmodelled_large_holdout_disturbance_is_rejected(self):
        raw,rad,end=series(fireplace_gain=2.5)
        for i in range(int(.8*len(raw)),len(raw)):raw[i]["room"]+=2*math.sin(i/6)
        r=evaluate(raw,rad,end,40,fireplace=self.fp)
        self.assertEqual(r["status"],"HOLDOUT_REJECTED",r)
        self.assertIsNone(r["parameters"])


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

    def test_distinct_schedule_scopes_and_contracts(self):
        scopes=[]
        for settings in (FireplaceSettings(),FireplaceSettings(enabled=True),FireplaceSettings(enabled=True,tail_hours=3)):
            opts=SimpleNamespace(thermal_calibration_enabled=True,weather=WeatherSettings(),history_days=40,learning_interval_hours=24,entities={"room":"sensor.room","outdoor":"sensor.outdoor"},shared_temperature_from=None,fireplace=settings)
            history=Mock();history.quarters.return_value=[]
            store=Mock();store.radiation.return_value={};store.latest.return_value=None;store.minute_circuit.return_value={}
            provider=Mock();provider.fetch.return_value={}
            status=Status();status.update(database="CONNECTED")
            ThermalWorker(opts,history,store,status,threading.Event(),provider=provider,clock=lambda:START).tick()
            store.append_run.assert_called_once()
            scope,report,_=store.append_run.call_args.args;scopes.append(scope)
            contract=FIREPLACE_CONTRACT if settings.enabled else CONTRACT
            self.assertEqual(report["contract"],contract)
            self.assertTrue(all(call.kwargs["contract"]==contract for call in store.latest.call_args_list))
            self.assertEqual(status.get()["thermal_calibration"]["state"],"IDLE")
        self.assertEqual(len(set(scopes)),3)

    def test_new_algorithm_revision_runs_once_even_if_recent_old_report(self):
        opts=SimpleNamespace(thermal_calibration_enabled=True,weather=WeatherSettings(),history_days=40,learning_interval_hours=24,entities={"room":"sensor.room","outdoor":"sensor.outdoor"},shared_temperature_from=None)
        at=START
        history=Mock();history.quarters.return_value=[]
        store=Mock();store.radiation.return_value={};store.minute_circuit.return_value={}
        latest={"finished_at_utc":START.isoformat(),"status":"UNIDENTIFIABLE_PARAMETERS","accepted":False}
        store.latest.side_effect=lambda *a,**kw: None if kw.get('accepted') else latest
        def append(scope,report,at):
            latest.update(report,finished_at_utc=at.isoformat())
        store.append_run.side_effect=append
        provider=Mock();provider.fetch.return_value={}
        status=Status();status.update(database='CONNECTED')
        w=ThermalWorker(opts,history,store,status,threading.Event(),provider=provider,clock=lambda:at)
        w.tick();store.append_run.assert_called_once()
        self.assertEqual(latest['algorithm_revision'],HOUSE_ALGORITHM_REVISION)
        at+=timedelta(minutes=15);w.tick();store.append_run.assert_called_once()

    def test_option_and_stale_status(self):
        from test_learning_app import options
        self.assertFalse(options().thermal_calibration_enabled)
        self.assertTrue(options(thermal_calibration_enabled=True).thermal_calibration_enabled)
        with self.assertRaises(ValueError):options(thermal_calibration_enabled="true")
        status=Status();status.update(thermal_calibration={"state":"IDLE","checked_at_utc":START.isoformat(),"latest":{"status":"RESEARCH_ACCEPTED"}})
        self.assertEqual(status.view(START+timedelta(minutes=31))["thermal_calibration"]["state"],"STALE")
        self.assertNotIn("latest",status.view(START+timedelta(minutes=31))["thermal_calibration"])


class TestRadiationGapRetry(unittest.TestCase):
    def test_bounded_retry_only_missing_older_slot(self):
        opts=SimpleNamespace(thermal_calibration_enabled=True,weather=WeatherSettings(),history_days=40,learning_interval_hours=24,entities={"room":"sensor.room","outdoor":"sensor.outdoor"},shared_temperature_from=None)
        at=START
        start=START-timedelta(days=40); end=START-timedelta(hours=3)
        missing=end-timedelta(hours=12)
        values={start+i*Q:(10,900,"a"*64) for i in range(int((end-start)/Q)) if start+i*Q!=missing}
        history=Mock();history.quarters.return_value=[]
        store=Mock();store.radiation.side_effect=lambda site,lo,hi,**kw:{t:v for t,v in values.items() if lo<=t<hi}
        store.latest.return_value={"finished_at_utc":START.isoformat(),"status":"RESEARCH_ACCEPTED","algorithm_revision":HOUSE_ALGORITHM_REVISION}
        store.append_radiation.side_effect=lambda site,rows,received:values.update(rows)
        provider=Mock();provider.fetch.side_effect=[{}, {missing:(20,900,"b"*64),end:(40,900,"c"*64)}]
        status=Status();status.update(database="CONNECTED")
        w=ThermalWorker(opts,history,store,status,threading.Event(),provider=provider,clock=lambda:at)
        w.tick()
        at+=timedelta(hours=1);w.tick()
        self.assertEqual(provider.fetch.call_count,2)
        self.assertEqual(store.append_radiation.call_args.args[1],{missing:(20,900,"b"*64)})
        self.assertEqual(status.get()["thermal_calibration"]["radiation_retry_result"],"RECOVERED 1 / 1")
        at+=timedelta(hours=1);w.tick();self.assertEqual(provider.fetch.call_count,2)
