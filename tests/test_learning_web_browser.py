"""Desktop/mobile browser smoke with explicitly synthetic UI fixture data."""
import os
import unittest
from datetime import timedelta
from unittest.mock import Mock
from threading import Thread
from http.server import ThreadingHTTPServer
from test_learning_app import START,TZ,minutes
from ems_gpt_hp.learning_app import Status,make_handler
from ems_gpt_hp.performance_monitor import PerformanceMonitor
from ems_gpt_hp.learning_spool import FileSpool
import tempfile
from ems_gpt_hp.learning_data import aggregate_slot
from ems_gpt_hp.thermal_reference import reference_metadata

@unittest.skipUnless(os.environ.get("HP_BROWSER_TEST")=="1","CI Chromium required")
class BrowserSmoke(unittest.TestCase):
    def test_desktop_mobile_tabs_and_data(self):
        from playwright.sync_api import sync_playwright
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);spool=FileSpool(tmp.name)
        spool.append(START,minutes(n=1)[0])
        s=Status(spool);s.update(database="CONNECTED",collector="COLLECTING",timezone=TZ.key,
            continuity_status="GAPS",continuity_checked_utc=START.isoformat(),missed_minutes=2,
            recovery="GAPS_REMAIN",recovery_imported={"quarters":4,"hours":1},recovery_unrecoverable=1,
            continuity=dict(written_minutes=58,expected_minutes=60,missing_minutes=2,
                            invalid_co_minutes=1,latest_minute_utc=START.isoformat()),
            room_recovery="GAPS_REMAIN",room_recovery_imported={"quarters":8,"hours":3},
            room_recovery_unrecoverable=1,room_recovery_pending=0,
            thermal_calibration=dict(state="IDLE",source="OPEN_METEO_SATELLITE_NATIVE_V1",radiation_quarters=1000,expected_quarters=1100,
                checked_at_utc=START,fireplace=dict(source="ASSUMED_LOCAL_DAILY_SCHEDULE",measured=False,start_local="18:00",end_local="22:00",timezone="Europe/Warsaw",tail_time_constant_h=2,tail_cutoff_h=6),latest=dict(status="HOLDOUT_REJECTED",finished_at_utc=START,training_pairs=794,heat_input_quarters=1000,
                    minute_circuit_quarters=12,thresholds=dict(training_pairs=672),floor_delay_diagnostics=[dict(floor_delay_h=.5,warmup_quarters=8,training_pairs=794,common_training_pairs=794,state="SELECTED_TRAINING_ONLY",fit_diagnostics={}),dict(floor_delay_h=6.,warmup_quarters=96,training_pairs=620,common_training_pairs=0,state="INSUFFICIENT_VALID_HISTORY",fit_diagnostics={})],outside_fireplace_schedule_balance=dict(blocks=3,window_h=3,apparent_w_per_k_median=150),fireplace_comparison=dict(status="UNIDENTIFIABLE_BASELINE"),validation={"24":dict(blocks=2,rmse_c=.7,persistence_rmse_c=.73,max_abs_c=2.1,terminal_mae_c=.5)}),
                accepted=dict(finished_at_utc=START-timedelta(days=1),parameters=dict(loss_kw_k=.14,room_capacity_kwh_k=8.,floor_delay_h=2.,fireplace_gain_kw=2.5))),
            thermal_reference_v2={**reference_metadata(),"state":"IDLE","checked_at_utc":START,"preview":dict(state="AVAILABLE",checked_at_utc=START,first_slot_utc=START-timedelta(minutes=30),last_slot_utc=START-timedelta(minutes=15),duration_hours=.25,latest=dict(home_actual_c=22.3,home_model_c=22.1,home_delta_c=.2,garage_actual_c=16.5,garage_model_c=16.8,garage_delta_c=-.3,outdoor_c=1.5,flows=dict(home_loss_kw=3.1,garage_loss_kw=.8,exchange_kw=.265,home_co_kw=2.7,garage_co_kw=.3,circuit_kw=4.,floor_kw=3.,fireplace_kw=1.5,home_solar_kw=.2,garage_solar_kw=.03,home_internal_kw=.3,garage_internal_kw=.1)),points=[dict(slot_start_utc=START-timedelta(minutes=30),home_actual_c=22.2,home_model_c=22.2,garage_actual_c=16.6,garage_model_c=16.6),dict(slot_start_utc=START-timedelta(minutes=15),home_actual_c=22.3,home_model_c=22.1,home_delta_c=.2,garage_actual_c=16.5,garage_model_c=16.8,garage_delta_c=-.3)]),"latest":dict(status="INSUFFICIENT_REFERENCE_HISTORY",evaluation_pairs=180,finished_at_utc=START,window_start_utc=START-timedelta(days=2),window_end_utc=START,validation={"6":dict(blocks=3,home=dict(rmse_c=.2,persistence_rmse_c=.6,max_abs_c=.4),garage=dict(rmse_c=.3,persistence_rmse_c=.7,max_abs_c=.6))})},
            research="LEARNING", weather_shadow=dict(state="IDLE",provider="open-meteo",model="icon_eu",
              interval_hours=3,snapshots=7,latest=dict(received_at_utc=START,valid_to_utc=START+timedelta(hours=60)),
              next_attempt_utc=START+timedelta(hours=3)),
            core_replay_archive=dict(state="BACKLOG",archived=7,inputs_present=5,
                pending=4,oversized_pending=None,compressed_bytes=1048576,last_archived_utc=START),
            core_economic_replay=dict(state="OBJECTIVE_MATCH",core_version="0.41.8",slots=192,
                archived_objective_pln=8.50,reference_objective_pln=8.50,reference_equal_soc_objective_pln=8.50,
                gap_equal_soc_pln=0.,gap_policy_pln=0.,archived_terminal_soc_pct=40.,reference_terminal_soc_pct=40.,
                archived_breakdown={"market_net_pln":8.0},reference_equal_soc_breakdown={"market_net_pln":8.0},
                elapsed_ms=1200,checked_at_utc=START,actuation=False),
            core_settlement=dict(state="SCANNING",expected_slots=96,accepted_slots=88,missing_slots=8,
                observed_import_kwh=12.,observed_export_kwh=2.,observed_net_pln=8.40,
                planned_net_pln=8.0,net_delta_pln=.4,observed_hp_kwh=5.0,
                override_observations=2,unknown_observations=1,off_running_observations=0,
                checked_at_utc=START+timedelta(minutes=20),
                rejection_window_start_utc=START-timedelta(days=7)+timedelta(minutes=15),
                rejection_window_end_utc=START+timedelta(minutes=15),
                coverage_168h={"expected_slots":672,"archived_slots":89,"source_header_missing_slots":0,
                    "pending_slots":582,"rejected_slots":1,"rejection_reasons":{"UNSUPPORTED_CORE":1},
                    "unsupported_core_versions":{"0.41.99":1}},
                coverage_days=[{"local_day":"2026-01-01","expected_slots":90,"archived_slots":88,
                    "source_header_missing_slots":0,"pending_slots":1,"rejected_slots":1,
                    "rejection_reasons":{"UNSUPPORTED_CORE":1},"unsupported_core_versions":{"0.41.99":1}}],
                reasons={"MINUTE_COVERAGE":8},latest={"slot_start_utc":START,
                    "actual":{"first_soc_pct":50,"last_soc_pct":49},"plan":{"first_soc_pct":50,"last_soc_pct":50}}),
            core_settlement_analysis=dict(state="PARTIAL",checked_at_utc=START,window_start_utc=START-timedelta(days=7),
                window_end_utc=START,elapsed_ms=120,expected_slots=672,accepted_slots=88,coverage_pct=88*100/672,
                collector_checked_at_utc=START-timedelta(seconds=10),
                collector_coverage={"expected_slots":672,"archived_slots":88,"source_header_missing_slots":0,
                    "pending_slots":583,"rejected_slots":1,"rejection_reasons":{"UNSUPPORTED_CORE":1},
                    "unsupported_core_versions":{"0.41.99":1}},
                collector_coverage_days=[{"local_day":"2026-01-01","expected_slots":90,"archived_slots":88,
                    "source_header_missing_slots":0,"pending_slots":1,"rejected_slots":1,
                    "rejection_reasons":{"UNSUPPORTED_CORE":1},"unsupported_core_versions":{"0.41.99":1}}],
                observed_net_pln=8.4,planned_net_pln=8.0,net_delta_pln=.4,conditioning_actual_kwh=4.2,
                conditioning_forecast_kwh=4.0,dhw_actual_kwh=.8,import_delta_pln=.5,export_effect_pln=-.1,
                observed_import_kwh=12,planned_import_kwh=10,observed_export_kwh=2,planned_export_kwh=1,
                conditioning_error={"mae_kwh":.05,"bias_kwh":.02,"wape_pct":9.2},pv_actual_kwh=2.1,pv_forecast_kwh=2,
                pv_error={"mae_kwh":.06,"bias_kwh":.01},soc_end_mae_pct=1.5,soc_end_bias_pct=-.5,
                manual_slots=4,changed_effective_slots=1,
                groups={"auto_origin_only":{"accepted_slots":84,"net_delta_pln":.3},
                        "any_manual_origin":{"accepted_slots":4,"net_delta_pln":.1}},
                days=[{"local_day":"2026-01-01","partial_local_day":True,"accepted_slots":88,"expected_slots":90,
                       "observed_net_pln":8.4,"planned_net_pln":8.0,"net_delta_pln":.4,
                       "conditioning_actual_kwh":4.2,"conditioning_forecast_kwh":4.0}],
                ppd_processes={code:dict(manual_observations=4,effective_changes=1,
                    unknown_observations=1,off_running_observations=0) for code in
                    ("HP_HEAT_DHW","PV_EV","PV_CWU","SELL_PV","SELL_BAT","BATTERY_IMPORT")}),
            core_trace_audit=dict(state="SCANNING",checked=4,expected=7,
                outcomes={"CHECKS_PASSED":2,"VIOLATION":1,"INCOMPLETE_EVIDENCE":1},
                calls={"CHECKS_PASSED":6,"VIOLATION":2,"INCOMPLETE_EVIDENCE":1},
                publications={"LINKED_CHECKS_PASSED":1,"LINKED_VIOLATION":1,"LEGACY_UNBOUND":2},
                runtimes={"DECLARED_FINGERPRINT":2,"LEGACY_MISSING":2},flow_rows={"MATCH":1,"MISMATCH":1,"LEGACY_MISSING":2},
                latest=dict(state="CHECKED",archived_at_utc=START,checked_at_utc=START,
                    publication="LINKED_CHECKS_PASSED",flow_rows="MATCH",runtime="DECLARED_FINGERPRINT",
                    core_version="0.41.8",backend="cython_v2",optimizer_sequence=3,optimizer_stage="PRIMARY_BUY",
                    published_slots=192,source_sha256="a"*64,solver_sha256="b"*64,kernel_sha256="c"*64),checked_at_utc=START))
        store=Mock();sample=minutes(n=1)[0];sample.update(quality={"issues":{}})
        store.overview.return_value=dict(latest_sample=sample,latest_slot=aggregate_slot(minutes(),START),
          today=dict(known_co_electric_kwh=3.1,known_co_thermal_kwh=9.7,expected_slots=96,complete_slots=20),
          coverage_40d=dict(n=20,full_slots=20,linked_slots=20),core_calendar="LINKED",flag_bridged_quarters_40d=2,
          room_coverage=dict(start_utc=START-timedelta(days=1),end_utc=START,available_quarters=95,
            expected_quarters=96,live_quarters=87,recorder_quarters=8,missing_quarters=1,schema_available=True))
        store.hourly.return_value=[dict(hour_start_utc=START+timedelta(hours=i),co_electric_kwh=1.2+i*.03,
          co_thermal_kwh=4.2+i*.06,room_c=21,supply_c=32,outdoor_c=-3) for i in range(24)]
        store.forecast_view.return_value=dict(batch=None,steps=[])
        store.operation_rows.return_value=([],[],[])
        store.forecast_quarters.return_value=[]
        store.temperature_view.return_value=dict(contract="CORE_TEMPERATURE_VIEW_V1",status="LEGACY",
            recovery_status="NOT_APPLICABLE",expected_quarters=0,channels={},quarters=[])
        performance=PerformanceMonitor(wall=lambda:START.timestamp(),rss=lambda:42.5,system_ram=lambda:58.,private=lambda:32.5)
        performance.sample()
        performance.record_calculation("FORECAST_CO",2.144,"RESEARCH_COMPLETE")
        power=Mock();power.archive=None
        power.instant.return_value=dict(mode="HEAT",thermal_kw=4.,electric_kw=1.,efficiency=4.,house=dict(
            checked_at_utc=START,home_c=23.8,garage_c=18.56,outdoor_c=2.,wind_kmh=10.,circuit_kw=4.,
            circuit_source="MODE_SENSOR",losses=dict(home_loss_kw=3.597,garage_loss_kw=.828,exchange_kw=.262)))
        server=ThreadingHTTPServer(("127.0.0.1",0),make_handler(store,s,TZ,allowed_ip="127.0.0.1",clock=lambda:START,performance=performance,operation_power=power))
        t=Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            with sync_playwright() as p:
                launch={"args":["--no-sandbox"]}
                if os.environ.get("HP_CHROME"):launch["executable_path"]=os.environ["HP_CHROME"]
                browser=p.chromium.launch(**launch)
                for viewport in [{"width":1280,"height":920},{"width":390,"height":844}]:
                    page=browser.new_page(viewport=viewport)
                    errors=[]
                    page.on("pageerror",lambda e: errors.append(str(e)))
                    page.goto(f"http://127.0.0.1:{server.server_port}/")
                    page.wait_for_function("() => document.getElementById('db').textContent==='Połączona'")
                    page.wait_for_function("() => document.getElementById('room').textContent.includes('21')")
                    self.assertTrue(page.locator(".brand img").evaluate("img=>img.complete&&img.naturalWidth>0"))
                    self.assertIn("Odczyt:",page.locator("#dashboardRefreshStamp").inner_text())
                    self.assertGreater(page.locator("#executionCoDays tr").count(),0)
                    # Refresh all panels, even hidden, from a single changed source.
                    store.operation_rows.return_value=([dict(slot_start_utc=START-timedelta(minutes=30),
                        sample_count=15,expected_samples=15,co_electric_kwh=.25,co_thermal_kwh=.75)],[],[])
                    page.locator("[data-tab='operations']").click()
                    with page.expect_response(lambda r:"/api/dashboard?hours=" in r.url):
                        page.locator("#operationsRefresh").click()
                    page.wait_for_function("() => document.getElementById('executionCoDays').textContent.includes('0,250')")
                    self.assertIn("0,25",page.locator("#balanceRows").text_content())
                    store.operation_rows.return_value=([],[],[])

                    for tab in page.locator("[data-tab]").all():
                        tab.click()
                        self.assertTrue(page.locator("#"+tab.get_attribute("data-tab")).is_visible())
                        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.locator("[data-tab='collectors']").click()
                    self.assertGreater(page.locator("#collectorRows tr").count(),20)
                    self.assertIn("Zapis minutowy SQL",page.locator("#collectorRows").inner_text())
                    self.assertIn("Rozliczenia Core",page.locator("#collectorRows").inner_text())
                    self.assertIn("Wspólny odczyt:",page.locator("#collectorsStamp").inner_text())
                    self.assertIn("Rozliczenia ekonomiczne (LIVE + RECOVERED):",page.locator("#collectorCoverageComparison").inner_text())
                    self.assertIn("po odzysku badawczym:",page.locator("#collectorCoverageComparison").inner_text())
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.locator("[data-tab='performance']").click()
                    page.wait_for_function("() => document.getElementById('perfRam').textContent.includes('42,5')")
                    self.assertIn("32,5",page.locator("#perfPrivate").inner_text())
                    self.assertEqual(page.locator("#perfCollectorRows").count(),1)
                    page.locator("#perfEventCount").click()
                    self.assertTrue(page.locator("#perfEvents").evaluate("(e)=>e.open"))
                    page.locator("#perfEventCount").click()
                    self.assertIn("2,144",page.locator("#perfCalc").inner_text())
                    self.assertIn("Prognoza CO",page.locator("#perfCalcDetail").inner_text())
                    self.assertTrue(page.locator("#perfCpuChart").is_visible())
                    self.assertEqual(page.locator("#perfCpu").inner_text(),"—")
                    with page.expect_response(lambda r:"/api/performance?hours=48" in r.url):
                        page.locator("#perfRange").select_option("48")
                    page.wait_for_function("() => document.getElementById('perfCoverage').textContent.includes('720 s')")
                    self.assertTrue(page.locator("#perfRamChart").is_visible())
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.locator("[data-tab='model']").click()
                    self.assertFalse(page.locator("#houseReference").is_visible())
                    self.assertFalse(page.locator("#thermalResult").is_visible())
                    self.assertFalse(page.locator("#garageModelState").is_visible())
                    self.assertNotIn("Pilot domu",page.locator("#model").inner_text())
                    self.assertIn("Oczekiwanie na raport",page.locator("#physicalStatus").inner_text())
                    page.evaluate('zoneReport={state:"IDLE",complete_temperature_quarters:42,latest:{status:"INSUFFICIENT_VALID_HISTORY",training_pairs:0,accepted:false}};renderZones()')
                    self.assertIn("niezaakceptowana",page.locator("#physicalStatus").inner_text())
                    self.assertEqual(page.locator("#physicalPairs").inner_text(),"0 / 672")
                    self.assertEqual(page.locator("#physicalCoverage").inner_text(),"42")
                    page.locator("[data-tab='houseReference']").click()
                    self.assertEqual(page.locator("[data-tab='houseReference']").inner_text(),"Dom")
                    self.assertTrue(page.locator("#houseDiagram").is_visible())
                    self.assertEqual(page.locator("#houseDiagram").get_by_text("Podłoga",exact=True).count(),4)
                    self.assertNotIn("V2",page.locator("#houseReference").inner_text())
                    self.assertEqual(page.locator("#zoneActual0").text_content(),"—")
                    page.evaluate("""() => {
                      zoneReport={state:"IDLE",geometry:{day:{area_m2:36,volume_m3:144}},latest:{status:"RESEARCH_ACCEPTED",accepted:true,latest:{slot_utc:"2027-01-02T08:00:00Z",model_c:[22.1,22,23,17],loss_kw:[3.6,1,1,-.1],heat_kw:[2.7,1,.5,-.3]}}};
                      renderHouseLive({house:{checked_at_utc:"2027-01-02T08:05:00Z",circuit_kw:4,outdoor_c:2,outdoor_rh_pct:82.5,wind_kmh:0},zone_temperatures:{zones:[23.8,22,23,18.56],sensors:{salon:23.8}}});
                    }""")
                    self.assertIn("82,5 %",page.locator("#zoneOutdoorRh").text_content())
                    self.assertEqual(page.locator("#zoneWind").text_content(),"0,0 km/h")
                    self.assertIn("23,80",page.locator("#zoneActual0").text_content())
                    self.assertIn("18,56",page.locator("#zoneActual3").text_content())
                    self.assertIn("22,10",page.locator("#zonePred0").text_content())
                    self.assertIn("+3,60 kW",page.locator("#zoneLoss0").text_content())
                    self.assertEqual(page.locator("#zoneCoPath3").get_attribute("marker-start"),"url(#zoneArrow)")
                    page.evaluate("zoneReport={};renderHouseLive(null)")
                    self.assertEqual(page.locator("#zoneActual0").text_content(),"—")
                    self.assertEqual(page.locator("#zoneCo0").text_content(),"—")
                    self.assertEqual(page.locator("#zoneOutdoorRh").text_content(),"—")
                    self.assertEqual(page.locator("#zoneWind").text_content(),"—")
                    self.assertIsNone(page.locator("#zoneCoPath3").get_attribute("marker-start"))
                    self.assertTrue(page.locator("#fireTempChart").is_visible())
                    self.assertTrue(page.locator("#fireGapChart").is_visible())
                    for retired in ("legacyHousePreview", "legacyHouseParameters", "legacySingleCalibration", "legacyDualCalibration", "refHomeChart", "refGarageChart", "refDeltaChart", "thermalResult", "garageModelState"):
                        self.assertEqual(page.locator("#"+retired).count(),0,retired)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.locator("[data-tab='forecast']").click()
                    page.wait_for_function("() => document.querySelectorAll('#forecastStats tr').length >= 7")
                    self.assertTrue(page.locator("#forecastChart").is_visible())
                    self.assertEqual(page.locator("#forecast canvas").count(),1)
                    self.assertIn("Core",page.locator("#forecastStats").inner_text())
                    page.evaluate("""origin => {
                      const channels={co_thermal_kwh:Array(192).fill(.25),
                        dhw_electric_kwh:Array(192).fill(0),dhw_thermal_kwh:Array(192).fill(null)};
                      const steps=Array.from({length:192},(_,i)=>({start_utc:new Date(Date.parse(origin)+i*900000).toISOString()}));
                      renderShadowForecast({latest:{metadata:{origin_utc:origin,forecast_id:"energy-test"},
                        report:{issued_at_utc:origin,a_forecast_id:"energy-test",a_model_kind:"QUARTER_HOUR_CO_0.5.2",
                          status:"UNAVAILABLE",reason:"INSUFFICIENT_ARCHIVED_ISSUES",steps,
                          energy_forecast:{contract:"HP_ENERGY_PROFILE_V1",origin_utc:origin,channels}}}});
                    }""",START.isoformat())
                    energy=page.locator("#energyForecastRows tr")
                    self.assertEqual(energy.count(),3)
                    self.assertIn("24,000 kWh · 96/96",energy.nth(0).inner_text())
                    self.assertIn("0,000 kWh · 96/96",energy.nth(1).inner_text())
                    self.assertEqual(energy.nth(2).locator("td").nth(1).inner_text(),"—")
                    self.assertEqual(page.locator("#weatherCount").inner_text(),"7")
                    self.assertIn("Archiwum aktualne",page.locator("#weatherNotice").inner_text())
                    self.assertIn("open-meteo / icon_eu",page.locator("#weatherProvider").inner_text())
                    self.assertIn("uzupełnianie",page.locator("#coreReplayState").inner_text())
                    self.assertEqual(page.locator("#coreReplayArchived").inner_text(),"7")
                    self.assertEqual(page.locator("#coreReplayInputs").inner_text(),"5")
                    self.assertEqual(page.locator("#coreReplayPending").inner_text(),"4 / —")
                    self.assertIn("MiB",page.locator("#coreReplaySize").inner_text())
                    self.assertIn("Audyt w toku",page.locator("#coreAuditState").inner_text())
                    self.assertEqual(page.locator("#coreAuditChecked").inner_text(),"4 / 7")
                    self.assertEqual(page.locator("#coreAuditIssues").inner_text(),"1 / 1 / 0")
                    self.assertEqual(page.locator("#coreAuditCalls").inner_text(),"9")
                    self.assertEqual(page.locator("#coreAuditLinked").inner_text(),"1 / 1 / 0")
                    self.assertEqual(page.locator("#coreAuditLinkMissing").inner_text(),"2 / 0 / 0")
                    self.assertEqual(page.locator("#coreAuditRuntime").inner_text(),"2 / 4")
                    self.assertEqual(page.locator("#coreAuditRows").inner_text(),"1 / 1 / 2")
                    self.assertEqual(page.locator("#coreLatestRuntime").inner_text(),"0.41.8 / Cython V2")
                    self.assertIn("PRIMARY_BUY",page.locator("#coreLatestSelection").inner_text())
                    self.assertIn("Zgodne (7 pól)",page.locator("#coreLatestRows").inner_text())
                    self.assertIn("cccccccccccc",page.locator("#coreLatestKernel").inner_text())
                    self.assertIn("Cel kosztowy zgodny",page.locator("#economicReplayState").inner_text())
                    self.assertIn("0.41.8",page.locator("#economicReplayScope").inner_text())
                    self.assertIn("8",page.locator("#economicReplayObjectives").inner_text())
                    self.assertEqual(page.locator("#settlementCoverage").inner_text(),"88 / 96")
                    self.assertIn("8",page.locator("#settlementCosts").inner_text())
                    self.assertIn("MINUTE_COVERAGE",page.locator("#settlementReasons").inner_text())
                    page.locator("[data-tab='economics']").click()
                    self.assertIn("Raport częściowy",page.locator("#settlementAnalysisState").inner_text())
                    self.assertEqual(page.locator("#analysisCoverage").inner_text(),"88 / 672")
                    self.assertEqual(page.locator("#analysisSourceCoverage").inner_text(),"88 / 672")
                    self.assertIn("Okno raportu",page.locator("#analysisPeriod").inner_text())
                    report_window=page.locator("#analysisPeriod").inner_text().split(" · ")[0]
                    self.assertIn(report_window,page.locator("#analysisRejectionWindow").inner_text())
                    self.assertEqual(page.locator("#analysisCosts").inner_text(),"8,400 zł")
                    self.assertEqual(page.locator("#analysisPlannedCost").inner_text(),"8,000 zł")
                    self.assertEqual(page.locator("#analysisDelta").inner_text(),"0,400 zł")
                    self.assertEqual(page.locator("#analysisHP").inner_text(),"4,200 kWh")
                    self.assertEqual(page.locator("#analysisDays tr").count(),1)
                    self.assertIn("2026-01-01 *",page.locator("#analysisDays").inner_text())
                    self.assertEqual(page.locator("#analysisCoverageDays tr").count(),1)
                    self.assertIn("0.41.99: 1",page.locator("#analysisCoverageDays").inner_text())
                    self.assertEqual(page.locator("#analysisProcesses tr td:first-child").all_text_contents(),[
                        "Ładowanie baterii z sieci (BATTERY_IMPORT)",
                        "Sprzedaż energii z baterii (SELL_BAT)",
                        "Sprzedaż energii z PV (SELL_PV)",
                        "CWU z nadwyżki PV (PV_CWU)",
                        "Ładowanie EV z nadwyżki PV (PV_EV)",
                        "Pompa ciepła — CO i CWU (HP_HEAT_DHW)",
                    ])
                    self.assertIn("0,800",page.locator("#analysisDhw").inner_text())
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.locator("[data-tab='data']").click()
                    self.assertIn("Luki",page.locator("#continuityAlarm").inner_text())
                    self.assertEqual(page.locator("#continuityWritten").inner_text(),"58 / 60")
                    self.assertEqual(page.locator("#continuityMissing").inner_text(),"2")
                    self.assertEqual(page.locator("#continuityInvalid").inner_text(),"1")
                    self.assertEqual(page.locator("#recoveryQuarters").inner_text(),"4")
                    self.assertEqual(page.locator("#recoveryHours").inner_text(),"1")
                    self.assertEqual(page.locator("#bridgedQuarters").inner_text(),"2")
                    self.assertIn("Luki zapisu minutowego: 2 / 60",page.locator("#notice").inner_text())
                    self.assertEqual(page.locator("#roomCoverage").inner_text(),"95 / 96")
                    self.assertEqual(page.locator("#roomCoverageRecorder").inner_text(),"8")
                    self.assertEqual(page.locator("#roomRecoveryQuarters").inner_text(),"8")
                    self.assertEqual(page.locator("#roomRecoveryMissing").inner_text(),"1")
                    self.assertIn("Nie wszystkie kwadranse",page.locator("#roomCoverageAlarm").inner_text())
                    self.assertEqual(page.locator("#outboxPending").inner_text(),"1")
                    self.assertIn("kolejce do MariaDB: 1",page.locator("#notice").inner_text())
                    self.assertEqual(page.locator("#researchStatus").inner_text(),"Uczenie")
                    self.assertIn("Luki",page.locator("#notice").inner_text())
                    # The immutable raw count remains unchanged after native recovery.
                    s.update(gap_coverage=dict(status="COVERED",affected=1,missing=0,pending=0,recovered=1),
                             ha_read_retries=2,last_ha_read_fault=dict(code="HA_HTTP_503",minute_utc=START.isoformat(),attempt=2),
                             recent_recovery="IDLE",recent_recovery_pending=0,
                             channel_read_retries=2,last_channel_read_incident=dict(minute_utc=START.isoformat(),attempts=2,
                                 channels={"electric":{"entity_id":"sensor.test_long_heat_power_consumption","reason":"UNKNOWN","result":"RECOVERED"}}))
                    page.reload()
                    page.wait_for_function("() => document.getElementById('gapRecovered').textContent==='1'")
                    page.locator("[data-tab='data']").click()
                    self.assertIn("agregaty HP",page.locator("#continuityAlarm").inner_text())
                    self.assertEqual(page.locator("#continuityMissing").inner_text(),"2")
                    self.assertEqual(page.locator("#gapMissing").inner_text(),"0")
                    self.assertIn("Historyczna luka minutowa",page.locator("#notice").inner_text())
                    self.assertEqual(page.locator("#haReadRetries").inner_text(),"2")
                    self.assertIn("HA_HTTP_503",page.locator("#lastHaReadFault").inner_text())
                    self.assertEqual(page.locator("#channelReadRetries").inner_text(),"2")
                    self.assertIn("sensor.test_long_heat_power_consumption",page.locator("#lastChannelReadIncident").inner_text())
                    self.assertIn("Odzyskano w minucie",page.locator("#lastChannelReadIncident").inner_text())
                    self.assertEqual(page.locator("#recentRecoveryPending").inner_text(),"0")
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    s.update(gap_coverage=None,ha_read_retries=0,last_ha_read_fault=None,recent_recovery="WAITING",channel_read_retries=0,last_channel_read_incident=None)
                    page.locator("[data-tab]").first.click()
                    page.wait_for_function("() => document.querySelectorAll('#balanceRows tr').length === 9")
                    self.assertIn("Chłodzenie",page.locator("#balanceRows").inner_text())
                    self.assertIn("Wczoraj",page.locator("#balanceYesterday").inner_text())
                    page.screenshot(path=f"webui-{viewport['width']}.png",full_page=True)
                    self.assertFalse(errors,errors)
                    # A seven-hour held state remains valid for learning and
                    # is distinguished from a new physical Zigbee report.
                    store.overview.return_value["latest_sample"]={**sample,"room":21.5,"numeric_present":14,
                         "quality":{"issues":{},"room_report":{
                           "entity_id":"sensor.room","value_c":21.5,
                           "reported_at_utc":(START-timedelta(hours=7)).isoformat(),
                           "age_seconds":25200,"fresh_for_learning":True}}}
                    page.reload()
                    page.wait_for_function("() => document.getElementById('room').textContent.includes('21,5')")
                    self.assertIn("Stan utrzymany",page.locator("#roomStatus").inner_text())
                    self.assertIn("420 min temu",page.locator("#roomStatus").inner_text())
                    self.assertNotIn("nie do uczenia",page.locator("#roomStatus").inner_text())
                    self.assertFalse(page.locator("#roomStatus").evaluate("el=>el.classList.contains('stale')"))
                    # Even a multi-day unchanged current HA state remains valid.
                    store.overview.return_value["latest_sample"]={**sample,"room":21.5,"numeric_present":14,
                         "quality":{"issues":{},"room_report":{
                           "entity_id":"sensor.room","value_c":21.5,
                           "reported_at_utc":(START-timedelta(days=7)).isoformat(),
                           "age_seconds":604800,"fresh_for_learning":True,"max_age_seconds":None}}}
                    page.reload()
                    page.wait_for_function("() => document.getElementById('room').textContent.includes('21,5')")
                    self.assertIn("Stan utrzymany",page.locator("#roomStatus").inner_text())
                    self.assertIn("10080 min temu",page.locator("#roomStatus").inner_text())
                    self.assertFalse(page.locator("#roomStatus").evaluate("el=>el.classList.contains('stale')"))
                    self.assertNotIn("nie do uczenia",page.locator("#roomStatus").inner_text())
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertFalse(errors,errors)
                    # Canonical panel uses its own explicit due slot and source.
                    slot=(START-timedelta(minutes=15)).isoformat()
                    old=(START-timedelta(hours=1)).isoformat()
                    def reading(value,at):
                        return dict(value_c=value,slot_start_utc=at,recorded_at_utc=START.isoformat(),late=False)
                    store.temperature_view.return_value=dict(contract="CORE_TEMPERATURE_VIEW_V1",status="GAPS",
                        recovery_status="GAPS_REMAIN",source="HA_RECORDER_TIME_WEIGHTED_V1",expected_quarters=4,
                        expected_slot_start_utc=slot,channels={
                          "room":dict(latest=reading(21.3,slot),available=4,expected=4,missing=0,late=0),
                          "outdoor":dict(latest=reading(2.5,old),available=1,expected=4,missing=3,late=0)},
                        quarters=[dict(slot_start_utc=slot,room=reading(21.3,slot),outdoor=None)])
                    page.reload()
                    page.wait_for_function("() => document.getElementById('stRoomValue').textContent.includes('21,30')")
                    self.assertFalse(page.locator("#sharedTemperaturePanel").is_visible())
                    page.locator("[data-tab=\'temperatures\']").click()
                    self.assertTrue(page.locator("#sharedTemperaturePanel").is_visible())
                    self.assertIn("różnych kwadransów",page.locator("#stStatus").inner_text())
                    self.assertIn("opóźniony",page.locator("#stOutdoorSlot").inner_text())
                    self.assertIn("Brak",page.locator("#stRows").inner_text())
                    self.assertFalse(page.locator("#legacyRoomCard").is_visible())
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    store.temperature_view.return_value=dict(contract="CORE_TEMPERATURE_VIEW_V1",status="UNAVAILABLE",
                        recovery_status="UNKNOWN",expected_quarters=4,channels={},quarters=[])
                    page.reload()
                    page.wait_for_function("() => document.getElementById('stStatus').textContent.includes('Brak dostępu')")
                    self.assertEqual(page.locator("#stRoomValue").inner_text(),"—")
                    self.assertEqual(page.locator("#stOutdoorValue").inner_text(),"—")
                    store.temperature_view.return_value=dict(contract="CORE_TEMPERATURE_VIEW_V1",status="LEGACY",
                        recovery_status="NOT_APPLICABLE",expected_quarters=0,channels={},quarters=[])
                    store.overview.return_value["latest_sample"]=sample
                    s.update(database="WRITE_ERROR",writer="RETRYING",writer_error_code="SQL_WRITE_FAILED",
                             writer_fault_kind="SQL_LOCK_WAIT",writer_fault_status="TRANSIENT",
                             writer_failure_since_utc=START.isoformat(),writer_failure_seconds=82)
                    page.reload()
                    page.wait_for_function("() => document.getElementById('db').textContent==='Błąd zapisu SQL'")
                    self.assertIn("kolejce do MariaDB: 1",page.locator("#notice").inner_text())
                    self.assertIn("SQL_WRITE_FAILED",page.locator("#notice").inner_text())
                    page.locator("[data-tab='data']").click()
                    self.assertEqual(page.locator("#outboxPending").inner_text(),"1")
                    self.assertEqual(page.locator("#writerFaultKind").inner_text(),"Oczekiwanie na blokadę SQL")
                    self.assertEqual(page.locator("#writerFaultStatus").inner_text(),"Przejściowy — ponawianie")
                    self.assertEqual(page.locator("#writerFailureAge").inner_text(),"82 s")
                    self.assertFalse(errors,errors)
                    s.update(database="CONNECTED",writer="IDLE",writer_error_code=None,
                             writer_fault_kind=None,writer_fault_status=None,
                             writer_failure_since_utc=None,writer_failure_seconds=0)
                    page.close()
                browser.close()
        finally:server.shutdown();server.server_close();t.join()

