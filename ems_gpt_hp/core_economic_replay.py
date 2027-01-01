"""Independent, bounded economic replay of the exact selected validated Core call.

Read-only. This is the archived forecast objective, not actual PPD/settlement.
No import of Core or its optimizer; NumPy reduces an independently enumerated
incoming-state transition graph. Preserve the recorded terminal SOC comparison.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import math
import time

import numpy as np

from .core_replay_archive import _grid, _strict_json, _inspect_payload
from .core_publication_evidence import linked_entry, runtime_status
from .core_published_rows import verify_rows
from .core_trace_audit import audit_call, number, boolean
from .weather_shadow import now, utc, read_utc

CONTRACT = "CORE_SELECTED_ECONOMIC_REPLAY_V1"
SUPPORTED = {"0.41.8", "0.41.19", "0.41.20"}  # separately tested optimizer contracts; future releases fail closed
EPS = 1e-9
COST_TOL = 1e-5
MAX_TRANSITIONS = 110_000_000
MAX_CELLS = 100_000
MAX_SECONDS = 12.0
INTERVAL = 60
PARAMETERS = frozenset("""
rows initial_soc_pct capacity_kwh reserve_pct eta_c eta_d degradation min_margin
max_power_kw slot_minutes sale_floor_pct terminal_soc_pct soc_step_pct max_soc_pct
minimum_soc_targets hard_target_indices target_due_indices required_soc_pcts
battery_sales_enabled allow_terminal_shortfall max_grid_import_kw grid_charge_caps
minimum_grid_charge_kwh allow_buy_target_shortfall economic_target_selection
forbid_reserve_grid_load preserve_buy_alternatives full_volume_soc_caps
""".split())


class ReplayUnavailable(ValueError):
    """Bounded reason, never raw trace contents."""


def ceil_unit(value, step):
    return math.ceil(value / step - EPS)


def floor_unit(value, step):
    return math.floor(value / step + EPS)


def _vector(p, key, n, optional=True):
    v = p[key]
    if v is None and optional:
        return None
    if not isinstance(v, list) or len(v) != n:
        raise ReplayUnavailable("MISSING_VECTOR")
    return [number(x, 0, 100) for x in v]


def _indices(p, key, n):
    v = p[key]
    if v is None:
        return None
    if not isinstance(v, list) or any(type(i) is not int or not 0 <= i < n for i in v) or len(set(v)) != len(v):
        raise ReplayUnavailable("INVALID_TARGET_INDICES")
    return set(v)


@dataclass(frozen=True)
class Slot:
    pv: float
    load: float
    buy_price: float
    sell_price: float
    buy: bool
    sale: bool
    feed: bool


class Reference:
    def __init__(self, p):
        if not isinstance(p, dict) or set(p) != PARAMETERS:
            raise ReplayUnavailable("UNSUPPORTED_PARAMETER_SET")
        _grid(p["rows"])
        self.slots = []
        for r in p["rows"]:
            self.slots.append(Slot(number(r.get("forecast_pv_total_kwh"), 0, 1000),
                number(r.get("forecast_load_kwh"), 0, 1000) + number(r.get("forecast_heat_pump_load_kwh"), 0, 1000),
                number(r.get("price_buy_pln_kwh"), -1000, 1000), number(r.get("price_sell_pln_kwh"), -1000, 1000),
                boolean(r.get("buy_window")) and not boolean(r.get("sale_window")),
                boolean(r.get("sale_window")), boolean(r["economic_grid_feed"]) if "economic_grid_feed" in r else False))
        n = len(self.slots)
        self.capacity = number(p["capacity_kwh"], .01, 1000)
        self.step = number(p["soc_step_pct"], .05, 100)
        self.reserve = number(p["reserve_pct"], 0, 100)
        self.max_soc = number(p["max_soc_pct"], self.reserve, 100)
        self.first = ceil_unit(self.reserve, self.step)
        self.last = floor_unit(self.max_soc, self.step)
        if self.first > self.last:
            raise ReplayUnavailable("INFEASIBLE_SOC_GRID")
        self.start = min(self.last, floor_unit(number(p["initial_soc_pct"], 0, 100), self.step))
        self.terminal = max(self.first, min(self.last, ceil_unit(number(p["terminal_soc_pct"], 0, 100), self.step)))
        self.u = self.capacity*self.step/100
        self.ec = number(p["eta_c"], .01, 1)
        self.ed = number(p["eta_d"], .01, 1)
        if number(p["slot_minutes"], 15, 15) != 15:
            raise ReplayUnavailable("UNSUPPORTED_SLOT")
        self.power = number(p["max_power_kw"], .01, 1000)/4
        self.grid = number(p["max_grid_import_kw"], 0, 1000)/4
        self.up = min(self.last, math.floor(self.power*self.ec/self.u+EPS))
        self.down = min(self.last, math.floor(self.power/self.ed/self.u+EPS))
        # Uncapped discharge limit matters when deciding physical residual load.
        self.physical_down = math.floor(self.power/self.ed/self.u+EPS)
        self.charge_limit_internal = self.power*self.ec
        self.deg = number(p["degradation"], -1000, 1000)
        self.margin = number(p["min_margin"], -1000, 1000)
        self.min_buy = number(p["minimum_grid_charge_kwh"], 0, 1000)
        self.floors = _vector(p, "sale_floor_pct", n, False)
        self.targets = _vector(p, "minimum_soc_targets", n)
        self.required = _vector(p, "required_soc_pcts", n)
        self.caps = _vector(p, "grid_charge_caps", n)
        self.volume_caps = _vector(p, "full_volume_soc_caps", n)
        self.hard = _indices(p, "hard_target_indices", n) or set()
        self.due = _indices(p, "target_due_indices", n)
        if self.due is None:
            self.due = {i for i,s in enumerate(self.slots) if s.buy and (i+1==n or not self.slots[i+1].buy)}
        for k in ("battery_sales_enabled", "allow_terminal_shortfall", "allow_buy_target_shortfall",
                  "economic_target_selection", "forbid_reserve_grid_load", "preserve_buy_alternatives"):
            setattr(self, k, boolean(p[k]))
        self.full_volume = not self.economic_target_selection or self.volume_caps is not None
        self.delta = np.arange(-self.down, self.up+1, dtype=np.int32)[None, :]
        if n*(self.last+1)*self.delta.size > MAX_TRANSITIONS:
            raise ReplayUnavailable("WORK_BUDGET")
        self.tile = max(1, MAX_CELLS//self.delta.size)

    def relations(self, i, start, end):
        """Independent physical/economic transition relation for arrays or scalars."""
        s = self.slots[i]
        surplus, deficit = max(0., s.pv-s.load), max(0., s.load-s.pv)
        delta = (end-start)*self.u
        ac_charge, ac_discharge = np.maximum(delta, 0)/self.ec, np.maximum(-delta, 0)*self.ed
        pc = np.minimum(surplus, ac_charge)
        gc = np.maximum(0., ac_charge-pc)
        bl = np.minimum(deficit, ac_discharge)
        bs = np.maximum(0., ac_discharge-bl)
        gl = np.maximum(0., deficit-bl)
        pe = np.maximum(0., surplus-pc) if s.sell_price>0 else np.zeros_like(delta)
        cu = np.maximum(0., surplus-pc-pe)
        floor = max(self.reserve, self.floors[i])
        target = self.max_soc if self.targets is None else max(self.reserve,min(self.max_soc,self.targets[i]))
        target_unit = ceil_unit(target,self.step)
        cap = target if self.caps is None else min(target,max(self.reserve,min(self.max_soc,self.caps[i])))
        cap_unit = ceil_unit(cap,self.step)
        volume_unit = cap_unit if self.volume_caps is None else ceil_unit(self.volume_caps[i],self.step)
        required = self.reserve if self.required is None else min(self.max_soc,self.required[i])
        min_state = np.minimum(start,self.first)
        valid = ((start>=0)&(start<=self.last)&(end>=min_state)&(end<=self.last)
                 &(end-start<=self.up)&(start-end<=self.down))
        if self.required is not None:
            valid &= end>=ceil_unit(required,self.step)
        if s.feed:
            valid &= end>=start
        purchase, sale = gc>EPS, bs>EPS
        valid &= (~purchase)|s.buy
        valid &= (~sale)|(self.battery_sales_enabled and s.sale and s.sell_price>0)
        if self.economic_target_selection or self.preserve_buy_alternatives:
            valid &= (~purchase)|(gc>self.min_buy)
        if self.targets is not None or self.caps is not None:
            valid &= (~purchase)|(end<=np.maximum(start,cap_unit))
        if self.full_volume:
            full_up = math.floor(min(self.charge_limit_internal,
                (surplus+max(0.,self.grid-deficit))*self.ec)/self.u+EPS)
            full_next = np.minimum(np.minimum(self.last,start+full_up),np.maximum(start,volume_unit))
            valid &= (~purchase)|(end==full_next)
        valid &= (~sale)|((start*self.u-bs/self.ed>=self.capacity*floor/100-EPS)
                          &(end*self.step>=max(floor,required)-EPS))
        tol = self.u*self.ed+EPS
        physical = ((gl>tol)&(((start>=self.first)&(end==self.first)&(start>=end))
                    |((start<self.first)&(end==start))
                    |((start>end)&(start-end>=self.physical_down))))
        buying = s.buy & (gc>max(EPS,self.min_buy))
        valid &= (gl<=tol)|physical|buying|s.feed
        if self.forbid_reserve_grid_load:
            residual = max(0.,deficit-self.physical_down*self.u*self.ed)
            valid &= buying|s.feed|(gl<=residual+tol)
        valid &= gl+gc<=self.grid+EPS
        if self.targets is not None and i in self.hard and i not in self.due:
            valid &= end>=target_unit
        if self.targets is not None or self.economic_target_selection:
            pv_up = math.floor(min(self.charge_limit_internal,surplus*self.ec)/self.u+EPS)
            valid &= (pe<=EPS)|(end>=np.minimum(self.last,start+pv_up))
        cash = (gc+gl)*s.buy_price-(bs+pe)*s.sell_price
        wear = (bl+bs)*self.deg
        margin = bs*self.margin
        return valid, cash+wear+margin, (gc,gl,bs,pe,pc,bl,cu,cash,wear,margin)

    def _frontier_policy(self, i, frontier):
        s=self.slots[i]
        eligible=np.flatnonzero(np.isfinite(frontier))
        if eligible.size==0:
            raise ReplayUnavailable("REFERENCE_INFEASIBLE")
        if s.buy and not self.economic_target_selection and not self.preserve_buy_alternatives:
            future_load=False
            for later in self.slots[i+1:]:
                if not later.buy: break
                if later.load>EPS: future_load=True; break
            if not future_load:
                frontier[:eligible[-1]]=np.inf
        if self.targets is not None and i in self.due:
            target=ceil_unit(max(self.reserve,min(self.max_soc,self.targets[i])),self.step)
            eligible=np.flatnonzero(np.isfinite(frontier))
            if np.any(eligible>=target):
                frontier[:target]=np.inf
            elif (self.allow_buy_target_shortfall and not self.battery_sales_enabled
                  and self.required is not None and eligible[-1]>=ceil_unit(min(self.max_soc,self.required[i]),self.step)):
                frontier[:eligible[-1]]=np.inf
            else:
                raise ReplayUnavailable("REFERENCE_BUY_TARGET_UNREACHABLE")

    def solve(self, flows, *, deadline=None, clock=time.monotonic):
        n=len(self.slots)
        if not isinstance(flows,list) or len(flows)!=n:
            raise ReplayUnavailable("MISSING_FLOWS")
        deadline=clock()+MAX_SECONDS if deadline is None else deadline
        current=np.full(self.last+1,np.inf);current[self.start]=0.
        previous=self.start
        archived_cost=0.
        archived_parts=np.zeros(10)
        actual_terminal=None
        predecessors=[]
        for i,flow in enumerate(flows):
            a=number(flow.get("soc_start_pct"),0,100);b=number(flow.get("soc_end_pct"),0,100)
            actual_terminal=round(b/self.step)
            if (abs(a-previous*self.step)>1e-6 or abs(b-actual_terminal*self.step)>1e-6
                    or not 0<=actual_terminal<=self.last):
                raise ReplayUnavailable("ARCHIVED_SOC_OFF_GRID")
            ok,cost,components=self.relations(i,previous,actual_terminal)
            if not bool(ok):
                raise ReplayUnavailable("ARCHIVED_TRANSITION_REJECTED")
            for key,component in zip(("grid_charge_kwh","grid_load_kwh","battery_sell_kwh","pv_export_kwh",
                                        "pv_to_bat_kwh","battery_to_load_kwh","pv_curtail_kwh"),components):
                if abs(number(flow.get(key),0,10000)-float(component))>1e-5:
                    raise ReplayUnavailable("ARCHIVED_FLOW_DISAGREES")
            archived_cost+=float(cost)
            archived_parts+=np.asarray(components,dtype=float)
            best=np.full_like(current,np.inf)
            parent=np.full(self.last+1,-1,dtype=np.int32)
            for lo in range(0,self.last+1,self.tile):
                if clock()>=deadline:
                    raise ReplayUnavailable("TIME_BUDGET")
                hi=min(self.last+1,lo+self.tile)
                ends=np.arange(lo,hi,dtype=np.int32)[:,None]
                starts=ends-self.delta
                valid,price,_=self.relations(i,starts,ends)
                safe=np.clip(starts,0,self.last)
                candidates=np.where(valid,current[safe]+price,np.inf)
                choice=np.argmin(candidates,axis=1)
                best[lo:hi]=np.min(candidates,axis=1)
                parent[lo:hi]=safe[np.arange(hi-lo),choice]
            self._frontier_policy(i,best)
            if not math.isfinite(best[actual_terminal]):
                raise ReplayUnavailable("ARCHIVED_FRONTIER_REJECTED")
            predecessors.append(parent)
            previous=actual_terminal
            current=best
        eligible=np.flatnonzero(np.isfinite(current)&(np.arange(self.last+1)>=self.terminal))
        if eligible.size==0:
            if not self.allow_terminal_shortfall:
                raise ReplayUnavailable("REFERENCE_TERMINAL_UNREACHABLE")
            eligible=np.array([np.flatnonzero(np.isfinite(current))[-1]])
        if actual_terminal not in eligible:
            raise ReplayUnavailable("ARCHIVED_TERMINAL_REJECTED")
        optimum=min(eligible,key=lambda j:(current[j],-j))
        names=("grid_charge_kwh","grid_load_kwh","battery_export_kwh","pv_export_kwh",
               "pv_charge_kwh","battery_load_kwh","pv_curtail_kwh","market_net_pln","degradation_pln","margin_penalty_pln")
        def summarize(totals):
            return {k:round(float(v),6) for k,v in zip(names,totals)}
        def breakdown(end):
            # Cost of an independently reconstructed candidate, not an actual meter bill.
            totals=np.zeros(10)
            for i in range(n-1,-1,-1):
                start=int(predecessors[i][end])
                valid,_,parts=self.relations(i,start,end)
                if start<0 or not bool(valid):
                    raise ReplayUnavailable("REFERENCE_PATH_INVALID")
                totals+=np.asarray(parts,dtype=float)
                end=start
            if end!=self.start:
                raise ReplayUnavailable("REFERENCE_PATH_INVALID")
            return summarize(totals)
        return dict(archived_objective_pln=round(archived_cost,6),
                    reference_objective_pln=round(float(current[optimum]),6),
                    reference_equal_soc_objective_pln=round(float(current[actual_terminal]),6),
                    archived_terminal_soc_pct=round(float(actual_terminal*self.step),6),
                    reference_terminal_soc_pct=round(float(optimum*self.step),6),
                    gap_equal_soc_pln=round(archived_cost-float(current[actual_terminal]),6),
                    gap_policy_pln=round(archived_cost-float(current[optimum]),6),
                    archived_breakdown=summarize(archived_parts),
                    reference_equal_soc_breakdown=breakdown(actual_terminal),
                    reference_breakdown=breakdown(optimum))


def replay_trace(raw, attempt, run, *, deadline=None, clock=time.monotonic):
    result=dict(contract=CONTRACT, research_only=True, actuation=False,
                scope="SELECTED_FORECAST_OPTIMIZER", settlement="NOT_VALIDATED", ppd="NOT_VALIDATED")
    try:
        try:p=_strict_json(raw)
        except (ValueError, UnicodeError, RecursionError):raise ReplayUnavailable("INCOMPLETE_TRACE") from None
        inspection=_inspect_payload(p,attempt,run)
        if inspection["trace_quality"]!="INPUT_EVIDENCE_PRESENT":
            raise ReplayUnavailable("INCOMPLETE_TRACE")
        if runtime_status(p)!="DECLARED_FINGERPRINT" or p["runtime_provenance"]["app_version"] not in SUPPORTED:
            raise ReplayUnavailable("UNSUPPORTED_RUNTIME")
        from .core_replay_archive import _stage
        corrected=_stage(p["stages"],"HP_ENERGY_INPUT")["rows"]
        stamps=_grid(corrected)
        link,selected=linked_entry(p,len(stamps))
        if link!="LINKED" or verify_rows(p,selected,stamps)[0]!="MATCH":
            raise ReplayUnavailable("UNVERIFIED_PUBLICATION")
        entry=p["stages"][selected]
        if audit_call(entry,corrected,stamps)[0]!="CHECKS_PASSED":
            raise ReplayUnavailable("SELECTED_AUDIT_FAILED")
        ref=Reference(entry["optimizer_inputs"])
        metrics=ref.solve(entry["optimizer_result"]["flows"],deadline=deadline,clock=clock)
        if abs(metrics["archived_objective_pln"]-number(entry["optimizer_result"]["objective_pln"],-1e8,1e8))>COST_TOL:
            raise ReplayUnavailable("ARCHIVED_OBJECTIVE_DISAGREES")
        delta=metrics["gap_equal_soc_pln"]
        policy_delta=metrics["gap_policy_pln"]
        state=("REFERENCE_HIGHER_OBJECTIVE" if delta < -COST_TOL or policy_delta < -COST_TOL else
               "REFERENCE_LOWER_OBJECTIVE" if delta>COST_TOL or policy_delta>COST_TOL else "OBJECTIVE_MATCH")
        return dict(result,state=state,reason=None,slots=len(stamps),core_version=p["runtime_provenance"]["app_version"],
                    optimizer_sha256=p["publication_evidence"]["optimizer_sha256"],**metrics)
    except ReplayUnavailable as exc:
        return dict(result,state="UNAVAILABLE",reason=str(exc))
    except (ValueError,TypeError,KeyError,IndexError,OverflowError,RecursionError,FloatingPointError):
        return dict(result,state="UNAVAILABLE",reason="INVALID_INPUT_EVIDENCE")


class EconomicReplayWorker:
    """Observe only a new immutable archive; no SQL writes or actuator calls."""
    def __init__(self,enabled,store,status,stop,*,clock=now,monotonic=time.monotonic):
        self.enabled,self.store,self.status,self.stop=enabled,store,status,stop
        self.clock,self.monotonic=clock,monotonic
        self.key=self.next=None
        self.publish(dict(state="WAITING" if enabled else "DISABLED"))
    def publish(self,report):
        self.status.update(core_economic_replay=dict(contract=CONTRACT,research_only=True,actuation=False,
                          settlement="NOT_VALIDATED",ppd="NOT_VALIDATED",**{k:v for k,v in report.items()
                          if k not in {"contract","research_only","actuation","settlement","ppd"}}))
    def tick(self):
        t=utc(self.clock())
        if not self.enabled or self.stop.is_set() or self.next is not None and t<self.next:
            return
        self.next=t+timedelta(seconds=INTERVAL)
        try:
            candidate=self.store.audit_latest()
            if candidate is None:
                self.publish(dict(state="EMPTY"));return
            key,attempt,run=candidate
            if key==self.key:return
            start=self.monotonic()
            self.publish(dict(state="RUNNING",archived_at_utc=read_utc(key[0])))
            raw=self.store.read_verified(attempt)
            report=(replay_trace(raw,attempt,run,deadline=start+MAX_SECONDS,clock=self.monotonic)
                    if raw is not None else dict(state="UNAVAILABLE",reason="ARCHIVE_INTEGRITY"))
            self.publish(dict(report,checked_at_utc=utc(self.clock()),archived_at_utc=read_utc(key[0]),
                              elapsed_ms=round((self.monotonic()-start)*1000,1)))
            self.key=key
        except Exception:
            self.publish(dict(state="RETRYING",reason="ARCHIVE_READ_FAILED"))
    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(15 if self.enabled else 60)

