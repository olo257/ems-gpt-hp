from datetime import datetime, timedelta, timezone
from unittest import TestCase
from ems_gpt_hp.causal_history import CausalHistory, Mapping, parse_mappings, mapping_at
from ems_gpt_hp.shared_temperature import SOURCE
from ems_gpt_hp.forecast_inputs import normalize
from ems_gpt_hp.weather_research import _context
from ems_gpt_hp.model_shadow import observations
from test_forecast_inputs import live, seed

SLOT=timedelta(minutes=15)
START=datetime(2026,12,29,22,tzinfo=timezone.utc)
ORIGIN=datetime(2026,12,31,13,tzinfo=timezone.utc)
SWITCH=datetime(2026,12,31,20,45,tzinfo=timezone.utc)
DECISION=ORIGIN+timedelta(minutes=4)
ROOM="sensor.room";OLD="sensor.panasonic";NEW="sensor.garden"

def mapped(a,b,stamp,out,source):
    return dict(effective_from_utc=a,effective_until_utc=b,recorded_at_utc=stamp,
                room_entity_id=ROOM,outdoor_entity_id=out,source=source,evidence="dated configuration fixture")

class CausalHistoryTests(TestCase):
    def setUp(self):
        self.mapping=parse_mappings([mapped(START,SWITCH,SWITCH+SLOT,OLD,"AUDITED_CONFIG_V1"),
                                    mapped(SWITCH,None,SWITCH,NEW,"CONFIG_OBSERVED_V1")])
        self.times=[ORIGIN-i*SLOT for i in range(96,0,-1)]
        self.live=[live(t) for t in self.times]
        self.canonical={OLD:{t:(-3.,t+SLOT,SOURCE) for t in self.times},
                        NEW:{t:(-4.,SWITCH,SOURCE) for t in self.times}}
    def view(self,live_rows=None,seed_rows=(),recovered=(),mappings=None):
        return CausalHistory(self.live if live_rows is None else live_rows,seed_rows,recovered,self.canonical,
                             self.mapping if mappings is None else mappings,START,(ROOM,NEW))
    def test_dec31_96_original_pairs_current_backfill_not_substituted(self):
        h=self.view()
        rows,meta=h.rows(DECISION)
        self.assertEqual(meta["outdoor_entity_id"],OLD)
        self.assertEqual(len(rows),96)
        self.assertTrue(all(normalize(r).quarter.outdoor_c==-3 for r in rows))
        obs={r.quarter.start:r for r in observations(rows)}
        self.assertIsNotNone(_context(obs,ORIGIN,DECISION))
        current,_=h.rows(SWITCH+SLOT,current=True)
        self.assertTrue(all(normalize(r).quarter.outdoor_c==-4 for r in current))
    def test_thermal_mapping_per_quarter_old_new_and_unknown(self):
        from ems_gpt_hp.causal_history import thermal_temperature_rows
        from ems_gpt_hp.shared_temperature import ESTIMATED_SOURCE
        previous=SWITCH-2*SLOT; gap=SWITCH-SLOT; new=SWITCH
        mappings=parse_mappings([mapped(START,SWITCH-SLOT/2,SWITCH+SLOT,OLD,"AUDITED_CONFIG_V1"),
                                 mapped(SWITCH,None,SWITCH,NEW,"CONFIG_OBSERVED_V1")])
        stamps=[previous,gap,new,new+SLOT]
        canonical={ROOM:{t:(21.,t+SLOT,SOURCE) for t in stamps},
                   OLD:{t:(-3.,t+SLOT,SOURCE) for t in stamps},
                   NEW:{t:(-8.,t+SLOT,SOURCE) for t in stamps}}
        canonical[NEW][new+SLOT]=(-9.,new+2*SLOT,ESTIMATED_SOURCE)
        result=thermal_temperature_rows([{"slot_start_utc":t} for t in stamps],mappings,canonical,START)
        self.assertEqual(result[previous]["outdoor"][0],-3.)
        self.assertNotIn(gap,result)
        self.assertEqual(result[new]["outdoor"][0],-8.)
        self.assertNotIn("outdoor",result[new+SLOT])
        self.assertEqual(result[previous]["outdoor"][3],OLD)

    def test_95_pairs_stays_ineligible(self):
        del self.canonical[OLD][self.times[0]]
        rows,_=self.view().rows(DECISION)
        obs={r.quarter.start:r for r in observations(rows)}
        self.assertEqual(sum(r.quarter.outdoor_c is not None for r in obs.values()),95)
        self.assertIsNone(_context(obs,ORIGIN,DECISION))
    def test_rank_after_filter_earlier_seed_survives_late_live(self):
        t=self.times[-1]
        late=live(t,updated_at_utc=DECISION+SLOT)
        orig=seed(t,electric=3.)
        h=self.view([late],[orig])
        row=h.rows(DECISION)[0][0]
        self.assertEqual(normalize(row).quarter.electric_kw,3.)
        self.assertIsNone(normalize(row).defrost_minutes)
        self.assertEqual(normalize(h.rows(DECISION+2*SLOT)[0][0]).quarter.electric_kw,2.)
    def test_late_temperature_not_backdated(self):
        t=self.times[-1];self.canonical[OLD][t]=(-3.,DECISION,SOURCE)
        rows,_=self.view().rows(DECISION)
        self.assertEqual(len(rows),95)
    def test_unknown_mapping_fails_closed(self):
        rows,meta=self.view(mappings=[]).rows(DECISION)
        self.assertIsNone(rows)
        self.assertEqual(meta["state"],"MISSING_HISTORIC_SOURCE_MAPPING")
    def test_mapping_gap_not_filled_by_current_configuration(self):
        rows,_=self.view(mappings=self.mapping[:1]).rows(SWITCH+SLOT)
        self.assertIsNone(rows)
    def test_runtime_timestamp_must_be_available(self):
        m=parse_mappings([mapped(SWITCH,None,SWITCH+timedelta(seconds=5),NEW,"CONFIG_OBSERVED_V1")])
        self.assertIsNone(mapping_at(m,SWITCH+timedelta(seconds=1)))
        self.assertEqual(mapping_at(m,SWITCH+timedelta(seconds=6)).outdoor,NEW)
    def test_overlapping_audited_intervals_rejected(self):
        with self.assertRaises(ValueError):
            parse_mappings([mapped(START,SWITCH+SLOT,SWITCH+SLOT,OLD,"AUDITED_CONFIG_V1"),
                            mapped(SWITCH,None,SWITCH,NEW,"CONFIG_OBSERVED_V1")])
