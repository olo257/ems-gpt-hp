import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from urllib.error import HTTPError
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo
from ems_gpt_hp.performance_monitor import PerformanceMonitor
from ems_gpt_hp.learning_app import Status, make_handler, ResearchWorker


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.wall, self.mono, self.cpu = 1000000., 0., 0.
        self.sys, self.rss, self.ram = (1000, 500), 42., 58.
        self.monitor = PerformanceMonitor(wall=lambda:self.wall, monotonic=lambda:self.mono,
            cpu=lambda:self.cpu, rss=lambda:self.rss, system_cpu=lambda:self.sys,
            system_ram=lambda:self.ram, private=lambda:31., trim=lambda:True)

    def advance(self, seconds=5, cpu=2.5):
        self.wall += seconds
        self.mono += seconds
        self.cpu += cpu
        self.sys = (self.sys[0]+100, self.sys[1]+75)

    def test_real_deltas_and_missing(self):
        m=self.monitor
        m.sample()
        self.assertIsNone(m.snapshot()["latest"]["cpu_pct"])
        self.assertIsNone(m.snapshot()["latest"]["system_cpu_pct"])
        self.advance(cpu=7.5);m.sample()
        latest=m.snapshot()["latest"]
        self.assertEqual(latest["cpu_pct"],150.)
        self.assertEqual(latest["system_cpu_pct"],25.)
        self.assertEqual(latest["rss_mib"],42.)
        self.assertEqual(latest["system_ram_pct"],58.)
        self.advance();self.rss=self.ram=self.sys=None;m.sample()
        latest=m.snapshot()["latest"]
        for key in ("rss_mib","system_ram_pct","system_cpu_pct"):
            self.assertIsNone(latest[key])

    def test_history_max_peaks_and_range(self):
        m=self.monitor;m.sample()
        self.advance(cpu=6);m.sample()
        self.advance(cpu=0);m.sample()
        self.advance(cpu=0);m.sample()
        d=m.snapshot()
        self.assertEqual(d["sample_count"],4)
        self.assertEqual(d["bucket_seconds"],15)
        self.assertEqual(max(p["cpu_pct"] for p in d["points"] if p["cpu_pct"] is not None),120.)
        self.advance(seconds=3700);m.sample()
        self.assertEqual(m.snapshot(1)["sample_count"],1)
        self.assertEqual(m.snapshot(6)["sample_count"],5)
        self.advance(seconds=48*3600+5);m.sample()
        self.assertEqual(m.snapshot(48)["sample_count"],1)
        self.assertLessEqual(len(m.snapshot(48)["points"]),240)
        with self.assertRaises(ValueError):m.snapshot(2)

    def test_calculation_measures_success_failure_and_initial(self):
        m=self.monitor
        self.assertIsNone(m.snapshot()["last_calculation"])
        def calc():
            self.advance(seconds=2.125)
            return {"status":"RESEARCH_COMPLETE"}
        self.assertEqual(m.calculate("FORECAST_CO",calc),{"status":"RESEARCH_COMPLETE"})
        run=m.snapshot()["last_calculation"]
        self.assertEqual(run["duration_s"],2.125)
        self.assertEqual(run["kind"],"FORECAST_CO")
        self.assertEqual(run["status"],"RESEARCH_COMPLETE")
        with self.assertRaises(RuntimeError):m.calculate("LEARNING",Mock(side_effect=RuntimeError))
        self.assertEqual(m.snapshot()["last_calculation"]["status"],"ERROR")

    def test_task_rss_before_after_and_peak(self):
        m=self.monitor
        def work():
            self.rss=95.;self.advance();m.sample()
            self.rss=53.;self.advance(seconds=1)
            return "ok"
        self.assertEqual(m.run_task("TRACE_AUDIT",work),"ok")
        r=m.snapshot()["research_memory"]
        self.assertIsNone(r["active"])
        self.assertEqual(r["tasks"]["TRACE_AUDIT"]["rss_before_mib"],42.)
        self.assertEqual(r["tasks"]["TRACE_AUDIT"]["rss_after_mib"],53.)
        self.assertEqual(r["tasks"]["TRACE_AUDIT"]["rss_sampled_peak_mib"],95.)
        self.assertEqual(r["tasks"]["TRACE_AUDIT"]["rss_delta_mib"],11.)
        m.run_task("TRACE_AUDIT",lambda:None)
        self.assertEqual(m.snapshot()["research_memory"]["tasks"]["TRACE_AUDIT"]["runs"],1)

    def test_serial_fifo_and_stop(self):
        import time
        m=PerformanceMonitor(rss=lambda:40.)
        left=threading.Event();release=threading.Event();order=[]
        def one():
            order.append(1);left.set();release.wait(3)
        threads=[threading.Thread(target=m.run_task,args=("ONE",one))]
        threads[0].start();self.assertTrue(left.wait(2))
        stop=threading.Event()
        for kind,n in (("TWO",2),("THREE",3)):
            t=threading.Thread(target=m.run_task,args=(kind,lambda n=n:order.append(n),stop if n==2 else None))
            threads.append(t);t.start()
            for _ in range(100):
                if kind in m.snapshot()["research_memory"]["waiting"]:break
                time.sleep(.005)
            self.assertIn(kind,m.snapshot()["research_memory"]["waiting"])
        self.assertEqual(order,[1]);stop.set();release.set()
        for t in threads:t.join(3);self.assertFalse(t.is_alive())
        self.assertEqual(order,[1,3]);self.assertEqual(m.snapshot()["research_memory"]["waiting"],[])
        with self.assertRaises(RuntimeError):m.run_task("ERROR",Mock(side_effect=RuntimeError))
        self.assertEqual(m.run_task("NEXT",lambda:3),3)
        self.assertIsNone(m.snapshot()["research_memory"]["active"])

    def test_private_sampling_and_bounded_history(self):
        m=self.monitor
        calls=[]
        m.private=lambda: calls.append(self.wall) or 31.
        m.sample()
        for i in range(5):self.advance();m.sample()
        self.assertEqual(len(calls),1)
        self.advance();m.sample()
        self.assertEqual(len(calls),2)
        self.assertEqual(m.snapshot()["research_memory"]["private_mib"],31.)
        for i in range(m.MAX_EVENTS+20):
            def work():self.advance(1)
            m.observe("TELEMETRY",work)
        r=m.snapshot()["research_memory"]
        self.assertEqual(len(r["events"]),m.MAX_EVENTS)
        self.assertEqual(r["collectors"]["TELEMETRY"]["runs"],m.MAX_EVENTS+20)
        self.advance(3601)
        self.assertEqual(m.snapshot()["research_memory"]["events"],[])

    def test_trim_requires_idle_growth_and_cooldown(self):
        m=self.monitor;m.sample()
        calls=[]
        def trim():
            calls.append(self.wall)
            self.rss=65.
            return True
        m.trim=trim
        m.maybe_trim();self.assertEqual(calls,[])
        def work():
            self.rss=120.
            self.advance(1)
            m.maybe_trim()
            self.assertEqual(len(calls),0)
        m.run_task("TRACE_ARCHIVE",work)
        m.observe("SQL_WRITER",m.maybe_trim)
        self.assertEqual(len(calls),0)
        m.maybe_trim()
        self.assertEqual(len(calls),1)
        r=m.snapshot()["research_memory"]
        self.assertEqual(r["allocator_trim"]["rss_delta_mib"],-55.)
        self.assertEqual(r["events"][-1]["scope"],"MAINTENANCE")
        def growth():self.rss=140.;self.advance(1)
        m.run_task("TRACE_ARCHIVE",growth);m.maybe_trim()
        self.assertEqual(len(calls),1)
        self.advance(300);m.maybe_trim()
        self.assertEqual(len(calls),2)

    def test_trim_failure_does_not_block_research_or_collectors(self):
        m=self.monitor;m.sample()
        def growth():self.rss=130.;self.advance(1)
        m.run_task("SETTLEMENT",growth)
        m.trim=Mock(side_effect=RuntimeError)
        m.maybe_trim()
        self.assertEqual(m.snapshot()["research_memory"]["allocator_trim"]["status"],"ERROR")
        self.assertEqual(m.run_task("NEXT",lambda:5),5)
        self.assertEqual(m.observe("SQL_WRITER",lambda:6),6)

    def test_collector_does_not_wait_on_research(self):
        m=self.monitor
        left=threading.Event();release=threading.Event()
        def research():
            left.set();release.wait(3)
        t=threading.Thread(target=m.run_task,args=("TRACE_AUDIT",research))
        t.start()
        try:
            self.assertTrue(left.wait(2))
            def collector():
                self.advance(1)
                return "written"
            self.assertEqual(m.observe("SQL_WRITER",collector),"written")
            r=m.snapshot()["research_memory"]
            self.assertEqual(r["active"]["kind"],"TRACE_AUDIT")
            self.assertEqual(r["collectors"]["SQL_WRITER"]["runs"],1)
        finally:
            release.set();t.join(3)

    def test_api_independent_of_sql_and_range_validation(self):
        m=self.monitor;m.sample();store=Mock()
        server=ThreadingHTTPServer(("127.0.0.1",0),make_handler(store,Status(),ZoneInfo("UTC"),allowed_ip="127.0.0.1",performance=m))
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        base=f"http://127.0.0.1:{server.server_port}/api/performance"
        for hours in (1,6,24,48):
            with urlopen(base+f"?hours={hours}") as response:
                d=json.load(response)
            self.assertEqual(d["range_hours"],hours)
            self.assertEqual(d["latest"]["rss_mib"],42.)
        for query in ("hours=2","hours=1&hours=6","hours=","foo=1"):
            with self.assertRaises(HTTPError) as err:urlopen(base+"?"+query)
            self.assertEqual(err.exception.code,400)
        self.assertEqual(store.mock_calls,[])

    def test_research_wrapper_is_optional_and_transparent(self):
        worker=ResearchWorker(Mock(),Mock(),Status(),threading.Event(),performance=self.monitor)
        result=({"status":"RESEARCH_ACCEPTED"},[])
        self.assertIs(worker.calculate("LEARNING",lambda:result),result)
        self.assertEqual(self.monitor.snapshot()["last_calculation"]["kind"],"LEARNING")
