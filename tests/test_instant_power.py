from datetime import datetime,timedelta,timezone
from unittest import TestCase
from ems_gpt_hp.operation_power import instant_power, house_observation, OperationPower, CHANNELS, TOTAL_ELECTRIC, CO_ELECTRIC, LIQUID
from ems_gpt_hp.telemetry import UNITS

T=datetime(2026,12,30,14,tzinfo=timezone.utc)
MAPPING={k:"sensor.test_"+k for k in ("freq","heat","electric","flow","inlet","outlet","defrosting_state","threeway_valve_state","twoway_valve_state","internal_heater_state","external_heater_state","force_heater_state")}
MAPPING["electric"]=CO_ELECTRIC

def row(eid,value,unit=None,at=T):
    return dict(entity_id=eid,state=str(value),attributes={"unit_of_measurement":unit},last_reported=at.isoformat())

def fixture(mode="HEAT"):
    vals={"freq":25,"heat":3,"electric":.5,"flow":15,"inlet":30,"outlet":33,"defrosting_state":"off",
          "threeway_valve_state":"Tank" if mode=="DHW" else "Room",
          "twoway_valve_state":"Cooling" if mode=="COOL" else "Heating",
          "internal_heater_state":"off","external_heater_state":"off","force_heater_state":"off"}
    if mode=="DEFROST":vals.update(defrosting_state="on",threeway_valve_state="Tank",electric=0,heat=0,inlet=36,outlet=32)
    rows=[row(MAPPING[k],v,UNITS.get(k)) for k,v in vals.items()]
    rows += [row(eid,v,"kW") for eid,v in zip(CHANNELS.values(),[.8,2.4,.6,1.8])]
    rows += [row(TOTAL_ELECTRIC,1.2,"kW"),row(LIQUID,"Water")]
    return rows

class InstantPowerTests(TestCase):
    def test_exactly_one_mode_and_own_channels(self):
        for mode,ee,thermal,kind in [("HEAT",.5,3,"COP"),("DHW",.8,2.4,"COP"),("COOL",.6,1.8,"EER")]:
            with self.subTest(mode=mode):
                r=instant_power(fixture(mode),MAPPING,T)
                self.assertEqual((r["mode"],r["electric_kw"],r["thermal_kw"],r["efficiency_kind"]),(mode,ee,thermal,kind))
                self.assertAlmostEqual(r["efficiency"],thermal/ee)

    def test_defrost_priority_and_heat_source(self):
        rows=fixture("DEFROST")
        r=instant_power(rows,MAPPING,T)
        self.assertEqual(r["mode"],"DEFROST")
        self.assertEqual(r["electric_kw"],1.2)
        self.assertEqual(r["defrost_heat_source"],"CWU")
        self.assertEqual(r["defrost_electric_channels"],["CWU","COOL"])
        self.assertLess(r["thermal_kw"],0)
        self.assertIsNone(r["efficiency"])
        next(x for x in rows if x["entity_id"]==MAPPING["threeway_valve_state"])["state"]="Room"
        self.assertEqual(instant_power(rows,MAPPING,T)["defrost_heat_source"],"CO")
        next(x for x in rows if x["entity_id"]==MAPPING["threeway_valve_state"])["state"]="unknown"
        self.assertIsNone(instant_power(rows,MAPPING,T)["defrost_heat_source"])

    def test_defrost_total_fallback_and_missing(self):
        rows=[r for r in fixture("DEFROST") if r["entity_id"]!=TOTAL_ELECTRIC]
        r=instant_power(rows,MAPPING,T)
        self.assertAlmostEqual(r["electric_kw"],1.4)
        self.assertEqual(r["electric_source"],"CHANNEL_SUM")
        rows=[r for r in rows if r["entity_id"]!=CHANNELS["cool_electric_kwh"]]
        self.assertIsNone(instant_power(rows,MAPPING,T)["electric_kw"])

    def test_stale_unknown_and_stale_channel(self):
        rows=fixture()
        self.assertEqual(instant_power(rows,MAPPING,T+timedelta(seconds=91))["mode"],"UNKNOWN")
        next(x for x in rows if x["entity_id"]==CO_ELECTRIC)["last_reported"]=(T-timedelta(seconds=91)).isoformat()
        r=instant_power(rows,MAPPING,T)
        self.assertEqual(r["mode"],"HEAT")
        self.assertIsNone(r["electric_kw"])
        self.assertIsNone(r["efficiency"])

    def test_idle_without_fabricated_efficiency(self):
        rows=fixture()
        for e in (MAPPING["freq"],CO_ELECTRIC,TOTAL_ELECTRIC):
            next(r for r in rows if r["entity_id"]==e)["state"]="0"
        r=instant_power(rows,MAPPING,T)
        self.assertEqual(r["mode"],"IDLE");self.assertEqual(r["electric_kw"],0)
        self.assertIsNone(r["efficiency"])

    def test_cached_snapshot_no_stale_success_on_error(self):
        calls=[]
        def reader(token,mapping,**kwargs):
            calls.append(kwargs)
            if len(calls)>1:raise RuntimeError("offline")
            return fixture("DHW")
        power=OperationPower("test",MAPPING,request=lambda *a:None,state_reader=reader)
        self.assertEqual(power.instant(T)["mode"],"DHW")
        self.assertEqual(power.instant(T+timedelta(seconds=10))["mode"],"DHW")
        self.assertEqual(len(calls),1)
        self.assertEqual(power.instant(T+timedelta(seconds=20))["mode"],"UNKNOWN")
        self.assertIsNone(power.instant(T+timedelta(seconds=21))["electric_kw"])

    def test_house_valid_constant_temperature_and_missing_wind(self):
        mapping={**MAPPING,'room':'sensor.room','outdoor':'sensor.outdoor','wind':'sensor.wind'}
        garage='sensor.garage';rows=fixture()
        rows += [row(mapping['room'],24,'°C',T-timedelta(days=5)),row(garage,18,'°C',T-timedelta(days=5)),
                 row(mapping['outdoor'],2,'°C'),row(mapping['wind'],10,'km/h')]
        r=house_observation(rows,mapping,garage,instant_power(rows,mapping,T),T)
        self.assertEqual((r['home_c'],r['garage_c'],r['circuit_kw']),(24,18,3))
        self.assertAlmostEqual(r['losses']['home_loss_kw'],3.63)
        rows[-1]['state']='unavailable';rows[-3]['state']='unknown'
        r=house_observation(rows,mapping,garage,instant_power(rows,mapping,T),T)
        self.assertIsNone(r['garage_c']);self.assertIsNone(r['losses']['home_loss_kw']);self.assertIsNone(r['losses']['exchange_kw'])

    def test_outdoor_humidity_wind_valid_zero_missing_and_invalid(self):
        mapping={**MAPPING,"rh":"sensor.outdoor_rh","wind":"sensor.wind"}
        for humidity,unit,wind,wind_unit,expected in [
            (80,"%",10,"km/h",(80,10)),(0,"%",0,"km/h",(0,0)),
            (100,"%",5,"km/h",(100,5)),(101,"%",-1,"km/h",(None,None)),
            ("unavailable","%",10,"m/s",(None,None)),(80,"°C","unknown","km/h",(None,None))]:
            rows=fixture()+[row(mapping["rh"],humidity,unit,T-timedelta(days=5)),
                            row(mapping["wind"],wind,wind_unit)]
            r=house_observation(rows,mapping,"sensor.garage",instant_power(rows,mapping,T),T)
            self.assertEqual((r["outdoor_rh_pct"],r["wind_kmh"]),expected)
        r=house_observation([],mapping,"sensor.garage",instant_power([],mapping,T),T)
        self.assertIsNone(r["outdoor_rh_pct"]);self.assertIsNone(r["wind_kmh"])

    def test_house_room_circuit_separation(self):
        for mode,expected in [('HEAT',3),('DHW',0),('COOL',-1.8),('DEFROST',0)]:
            rows=fixture(mode);r=house_observation(rows,MAPPING,'sensor.garage',instant_power(rows,MAPPING,T),T)
            self.assertEqual(r['circuit_kw'],expected)
        rows=fixture('DEFROST');next(x for x in rows if x['entity_id']==MAPPING['threeway_valve_state'])['state']='Room'
        self.assertLess(house_observation(rows,MAPPING,'sensor.garage',instant_power(rows,MAPPING,T),T)['circuit_kw'],0)
        self.assertIsNone(house_observation([],MAPPING,'sensor.garage',instant_power([],MAPPING,T),T)['circuit_kw'])

    def test_house_native_snapshot_reuses_read_and_clears_on_failure(self):
        mapping={**MAPPING,'room':'sensor.room'};calls=[]
        def reader(token,mapping,**kwargs):
            calls.append(kwargs)
            if len(calls)>1:raise RuntimeError('offline')
            return fixture()+[row('sensor.room',24,'°C'),row('sensor.garage',18,'°C')]
        power=OperationPower('test',mapping,request=lambda *a:None,state_reader=reader,garage_temperature_entity='sensor.garage')
        self.assertEqual(power.instant(T)['house']['garage_c'],18.)
        self.assertEqual(power.instant(T+timedelta(seconds=10))['house']['home_c'],24.)
        self.assertEqual(len(calls),1);self.assertIn('sensor.garage',calls[0]['extra_entities'])
        self.assertNotIn('house',power.instant(T+timedelta(seconds=20)))
