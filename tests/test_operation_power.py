from datetime import datetime, timedelta, timezone
from unittest import TestCase
from zoneinfo import ZoneInfo
from ems_gpt_hp.operation_power import CHANNELS, hourly_rows, daily_rows, numeric

T=datetime(2026,12,29,0,tzinfo=timezone.utc)
H=timedelta(hours=1)

def rec(t,v):
    return {"start":t.isoformat(),"end":(t+H).isoformat(),"mean":v}

class OperationPowerTests(TestCase):
    def test_energy_and_pairing(self):
        data={eid:[rec(T,v),rec(T+H,v)] for eid,v in zip(CHANNELS.values(),[1,3,0,0])}
        rows=hourly_rows(data,T,T+2*H)
        d=daily_rows(rows,ZoneInfo("Europe/Warsaw"))[0]
        self.assertEqual(d["dhw_electric_kwh"],2)
        self.assertEqual(d["dhw_thermal_kwh"],6)
        self.assertEqual(d["cop"],3)
        self.assertIsNone(d["eer"])
        self.assertTrue(d["partial"])
    def test_missing_not_zero_or_cop(self):
        rows=hourly_rows({CHANNELS["dhw_electric_kwh"]:[rec(T,1)]},T,T+2*H)
        self.assertIsNone(rows[1]["dhw_electric_kwh"])
        d=daily_rows(rows,timezone.utc)[0]
        self.assertEqual(d["dhw_electric_kwh_hours"],1)
        self.assertIsNone(d["dhw_thermal_kwh"])
        self.assertIsNone(d["cop"])
    def test_invalid_and_duplicate(self):
        for v in (None,True,float("nan"),-1,"unavailable"):
            self.assertIsNone(numeric(v))
        self.assertEqual(numeric("0"),0)
        with self.assertRaises(ValueError):
            hourly_rows({CHANNELS["dhw_electric_kwh"]:[rec(T,1),rec(T,1)]},T,T+H)
    def test_local_dst_day(self):
        t=datetime(2026,10,24,22,tzinfo=timezone.utc)
        d=daily_rows(hourly_rows({},t,t+25*H),ZoneInfo("Europe/Warsaw"))[0]
        self.assertFalse(d["partial"])
        self.assertEqual(d["expected_hours"],25)

    def test_read_only_request_cache_and_explicit_units(self):
        from ems_gpt_hp.operation_power import OperationPower, STATS
        calls=[]
        def request(token,url,body):
            calls.append((url,body))
            return {"service_response":{"statistics":{}}}
        def state(token,mapping,**kwargs):
            return [{"entity_id":eid,"state":"0","attributes":{"unit_of_measurement":"kW"}}
                    for eid in CHANNELS.values()]
        report=OperationPower("test",{},request=request,state_reader=state)
        at=T+timedelta(minutes=20)
        a=report.report(at,24,timezone.utc)
        b=report.report(at+timedelta(seconds=30),24,timezone.utc)
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0][0],STATS)
        self.assertEqual(calls[0][1]["units"],{"power":"kW"})
        self.assertEqual(len(a["rows"]),24)
        self.assertEqual(a["current"]["dhw_thermal_kwh"],0)
        self.assertEqual(a["rows"],b["rows"])

    def test_quarter_requires_three_native_means_independently(self):
        from ems_gpt_hp.operation_power import archive_rows
        five=timedelta(minutes=5)
        def five_rec(t,v):return {"start":t.isoformat(),"end":(t+five).isoformat(),"mean":v}
        e,t=list(CHANNELS.values())[:2]
        data={e:[five_rec(T+i*five,3) for i in range(3)],t:[five_rec(T,9),five_rec(T+five,9)]}
        rows=archive_rows(data,T,T+3*five,15)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][:4],(e,15,T,.75))
    def test_archive_insert_no_overwrite(self):
        from ems_gpt_hp.operation_power import OperationArchive, SOURCES
        from unittest.mock import MagicMock
        connection=MagicMock()
        cur=connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cur.rowcount=1
        e,t=list(CHANNELS.values())[:2]
        a=OperationArchive(connection)
        n=a.store([(e,60,T,0,SOURCES[60]),(t,60,T,3,SOURCES[60])],{(e,T):1},T+H)
        self.assertEqual(n,1)
        q,params=cur.execute.call_args.args
        self.assertTrue(q.startswith("INSERT INTO"))
        self.assertNotIn("UPDATE",q)
        self.assertEqual(params[0],t)
