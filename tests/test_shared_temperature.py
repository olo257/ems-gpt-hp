import json
from datetime import timedelta
from unittest import TestCase
from unittest.mock import Mock
from ems_gpt_hp.learning_data import decode_snapshot, aggregate_slot
from ems_gpt_hp.shared_temperature import CHANNELS, SOURCE, BRIDGED_SOURCE, activation, overlay_quarters, overlay_hours
from ems_gpt_hp.forecast_inputs import normalize, select_rows
from ems_gpt_hp.learning_store import Store, reliable_live, reliable_history
from ems_gpt_hp.history_seed import LIVE_SOURCE
from ems_gpt_hp.recorder_recovery import recover_rows
from test_learning_app import START, states, MAPPING, minutes, options
from test_recorder_recovery import fixture, TARGET, NOW

class SharedTemperatureTests(TestCase):
    def test_minute_deferral_is_not_missing(self):
        r=decode_snapshot(states(START),MAPPING,START,skip=CHANNELS)
        self.assertIsNone(r["room"]);self.assertIsNone(r["outdoor"])
        self.assertEqual(r["numeric_present"],12)
        q=json.loads(r["quality_json"])
        self.assertEqual(q["numeric_expected"],12)
        self.assertEqual(q["issues"],{})
        self.assertEqual(set(q["deferred_channels"]),CHANNELS)
        self.assertEqual(r["electric"],1.2)
    def test_quarter_technical_coverage_and_real_gaps(self):
        rows=[decode_snapshot(states(START+timedelta(minutes=i)),MAPPING,START+timedelta(minutes=i),skip=CHANNELS) for i in range(15)]
        missing=aggregate_slot(rows,START,shared=True)
        self.assertEqual(missing["quality_status"],"COMPLETE_SNAPSHOT")
        self.assertIsNone(missing["room"])
        self.assertTrue(reliable_live(missing,"slot_start_utc",START))
        q=aggregate_slot(rows,START,shared=True,temperatures={"room":22,"outdoor":-2})
        self.assertEqual((q["room"],q["outdoor"]),(22,-2))
        self.assertAlmostEqual(q["co_electric_kwh"],.3)
        partial=aggregate_slot(rows[:14],START,shared=True,temperatures={"room":22,"outdoor":-2})
        self.assertIsNone(partial["co_electric_kwh"])
        self.assertEqual(partial["quality_status"],"PARTIAL")
    def test_overlay_scope_and_causality(self):
        published=START+timedelta(minutes=25)
        slot=dict(aggregate_slot(minutes(),START),source=LIVE_SOURCE,updated_at_utc=START+timedelta(minutes=15))
        old=dict(slot,slot_start_utc=START-timedelta(minutes=15))
        canonical={START:{"room":(22,published),"outdoor":(-2,published)}}
        a,b=overlay_quarters([old,slot],canonical,START)
        self.assertEqual(a["room"],old["room"]);self.assertEqual(b["room"],22);self.assertEqual(b["outdoor"],-2)
        self.assertEqual(b["outdoor_source"],SOURCE)
        self.assertEqual(normalize(b).available_at,published+timedelta(minutes=1))
        self.assertEqual(b["co_electric_kwh"],slot["co_electric_kwh"])
        self.assertEqual(slot["room"],21)
        lost=overlay_quarters([slot],{},START)[0]
        self.assertIsNone(lost["room"]);self.assertIsNone(lost["outdoor"])
    def test_technical_recovery_without_local_temperature(self):
        d,e=fixture(12)
        for key in ["room","outdoor"]:
            del d["five"][key];del d["hour"][key]
        q,h=recover_rows(d,e,START,TARGET,NOW,shared=True)
        self.assertEqual((len(q),len(h)),(4,1))
        self.assertTrue(reliable_history(q[0],"slot_start_utc",START))
        self.assertIsNone(q[0]["outdoor"]);self.assertIsNone(h[0]["room_c"])
        self.assertEqual(recover_rows(d,e,START,TARGET,NOW),([],[]))
    def test_hourly_requires_all_four_and_does_not_replace_energy(self):
        row={"hour_start_utc":START,"co_electric_kwh":1.2,"room_c":99,"outdoor_c":99}
        data={START+timedelta(minutes=15*i):{"room":(20+i,START+timedelta(hours=2)),
                 "outdoor":(-2,START+timedelta(hours=2))} for i in range(4)}
        result=overlay_hours([row],data,START)[0]
        self.assertEqual(result["room_c"],21.5)
        self.assertEqual(result["co_electric_kwh"],1.2)
        del data[START]["room"]
        self.assertIsNone(overlay_hours([row],data,START)[0]["room_c"])
    def test_missing_permission_clear_status_no_technical_block(self):
        store=Store(options().database,MAPPING["room"],START,MAPPING["outdoor"])
        cur=Mock();cur.execute.side_effect=Exception(1142,"denied")
        self.assertEqual(store._shared_rows(cur,START,START+timedelta(hours=1)),{})
        self.assertEqual(store.temperature_status,"UNAVAILABLE")
        cur.execute.side_effect=Exception(2013,"lost connection")
        with self.assertRaises(Exception):store._shared_rows(cur,START,START+timedelta(hours=1))
    def test_sql_read_restricts_sources_and_entities(self):
        store=Store(options().database,MAPPING["room"],START,MAPPING["outdoor"])
        cur=Mock()
        cur.fetchall.return_value=[{"entity_id":MAPPING["room"],"slot_start_utc":START,
            "temperature_c":22.0,"source":BRIDGED_SOURCE,"recorded_at_utc":START+timedelta(minutes=17)},
            {"entity_id":"sensor.other","slot_start_utc":START,"temperature_c":22.0,"source":BRIDGED_SOURCE,"recorded_at_utc":START+timedelta(minutes=17)},
            {"entity_id":MAPPING["outdoor"],"slot_start_utc":START,"temperature_c":-2.0,"source":SOURCE,"recorded_at_utc":START}]
        result=store._shared_rows(cur,START,START+timedelta(hours=1))
        self.assertEqual(set(result[START]),{"room"})
        self.assertEqual(result[START]["room"][2],BRIDGED_SOURCE)
        self.assertIn(BRIDGED_SOURCE,cur.execute.call_args.args[1])
        self.assertIn(SOURCE,cur.execute.call_args.args[1])
        self.assertTrue(cur.execute.call_args.args[0].startswith("SELECT"))
    def test_config_compatible_default_and_cutover_validation(self):
        self.assertIsNone(options().shared_temperature_from)
        self.assertEqual(options(shared_temperature_from_utc=START.isoformat()).shared_temperature_from,START)
        with self.assertRaises(ValueError):activation("2026-01-01T00:15:00Z")
