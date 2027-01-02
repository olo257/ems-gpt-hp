"""Read-only, decision-time history for B/C/C+. Never changes stored evidence."""
from bisect import bisect_right
from dataclasses import dataclass
from datetime import timedelta
import re
from .learning_data import aware, quarter_at
from .forecast_inputs import normalize, LIVE_SOURCE
from .shared_temperature import overlay_quarters, validated
from .data import SLOT

MAPPING_TABLE="ems_gpt_core_temperature_source_history"
MAPPING_SOURCES={"CONFIG_OBSERVED_V1","AUDITED_CONFIG_V1"}

@dataclass(frozen=True)
class Mapping:
    start:object
    end:object
    recorded:object
    room:str
    outdoor:str
    source:str

    def metadata(self):
        return {"effective_from_utc":self.start.isoformat(),
                "effective_until_utc":self.end.isoformat() if self.end else None,
                "recorded_at_utc":self.recorded.isoformat(),"room_entity_id":self.room,
                "outdoor_entity_id":self.outdoor,"source":self.source}

def parse_mappings(rows):
    result=[]
    for r in rows:
        try:
            a=aware(r["effective_from_utc"]);b=aware(r["effective_until_utc"]) if r["effective_until_utc"] else None
            stamp=aware(r["recorded_at_utc"]);room=r["room_entity_id"];outdoor=r["outdoor_entity_id"];src=r["source"]
            if (src not in MAPPING_SOURCES or not isinstance(r["evidence"],str) or not r["evidence"].strip()
                or not all(isinstance(v,str) and re.fullmatch(r"sensor\.[a-z0-9_]+",v) for v in (room,outdoor))
                or room==outdoor or (b is not None and b<=a)
                or (src=="AUDITED_CONFIG_V1" and (b is None or stamp<a))
                or (src=="CONFIG_OBSERVED_V1" and (b is not None or stamp<a))):
                raise ValueError("invalid mapping")
            result.append(Mapping(a,b,stamp,room,outdoor,src))
        except (KeyError,TypeError,ValueError,AttributeError):
            # Invalid metadata must not allow a previous mapping to extend past it.
            raise ValueError("invalid source history")
    result.sort(key=lambda m:m.start)
    if len({m.start for m in result})!=len(result):raise ValueError("duplicate source history")
    for i,m in enumerate(result):
        if m.source=="AUDITED_CONFIG_V1":
            # Audited recovery is for the pre-registry interval only.
            if any(previous.source=="CONFIG_OBSERVED_V1" for previous in result[:i]):
                raise ValueError("audited interval after runtime registry")
            if i+1<len(result) and m.end>result[i+1].start:
                raise ValueError("overlapping bounded mappings")
    return result

def mapping_at(mappings,cutoff):
    """Choose one interval, never infer from a later temperature backfill."""
    cutoff=aware(cutoff)
    i=bisect_right([m.start for m in mappings],cutoff)-1
    if i<0:return None
    m=mappings[i]
    if m.end is not None and cutoff>=m.end:return None
    if m.source=="CONFIG_OBSERVED_V1" and m.recorded>cutoff:return None
    # Explicit bounded audited intervals may not overlap a different mapping.
    for older in mappings[:i]:
        if older.end is not None and older.end>cutoff:return None
    return m


def thermal_temperature_rows(rows,mappings,canonical,cutover):
    """Use the source active throughout each measured quarter, not today's sensor.
    A transition or undocumented interval is missing; no interpolation or as-of
    forecast rule is needed for retrospective observations.
    """
    from .shared_temperature import SOURCE
    result={}
    for row in rows:
        t=aware(row["slot_start_utc"])
        if t<cutover:continue
        m=mapping_at(mappings,t)
        last=mapping_at(mappings,t+SLOT-timedelta(microseconds=1))
        if m is None or m!=last:continue
        for role,eid in (("room",m.room),("outdoor",m.outdoor)):
            rec=canonical.get(eid,{}).get(t)
            if rec is not None and rec[2]==SOURCE and validated(rec[0],role) is not None:
                result.setdefault(t,{})[role]=(*rec,eid)
    return result

class CausalHistory:
    def __init__(self,live,seed,recovered,canonical,mappings,shared_from,current,*,mapping_status="AVAILABLE"):
        self.sources=(live,seed,recovered)
        self.canonical=canonical
        self.mappings=mappings
        self.shared_from=shared_from
        self.current=current
        self.mapping_status=mapping_status
        self.cache={}

    def _versions(self,ids):
        if ids in self.cache:return self.cache[ids]
        data={}
        if ids is not None:
            for role,eid in zip(("room","outdoor"),ids):
                for t,value in self.canonical.get(eid,{}).items():
                    if validated(value[0],role) is not None:
                        data.setdefault(t,{})[role]=value
        versions={}
        for priority,rows in zip((2,1,0),self.sources):
            if self.shared_from is not None:
                rows=overlay_quarters(rows,data,self.shared_from)
            for original in rows:
                row=dict(original,source=LIVE_SOURCE) if priority==2 else original
                n=normalize(row)
                rank=(int(n.paired),int(n.quarter.electric_kw is not None),
                      int(n.quarter.outdoor_c is not None),priority)
                versions.setdefault(n.quarter.start,[]).append((rank,n.available_at,row))
        for values in versions.values():values.sort(key=lambda v:v[0],reverse=True)
        self.cache[ids]=versions
        return versions

    def rows(self,cutoff,*,current=False):
        cutoff=aware(cutoff)
        m=mapping_at(self.mappings,cutoff) if self.shared_from is not None and cutoff>=self.shared_from else None
        if self.shared_from is not None and cutoff>=self.shared_from and not current and m is None:
            return None,{"state":"MISSING_HISTORIC_SOURCE_MAPPING","registry":self.mapping_status}
        ids=self.current if current else (m.room,m.outdoor) if m else None
        meta=m.metadata() if m else {"source":"LEGACY_LOCAL"}
        if current:
            matches=m is not None and (m.room,m.outdoor)==ids
            meta={**(m.metadata() if matches else {"source":"CURRENT_CONFIG"}),
                  "room_entity_id":ids[0],"outdoor_entity_id":ids[1],
                  "registry":self.mapping_status,"registry_matches":matches}
        variants=self._versions(ids)
        chosen=[]
        for t in sorted(variants):
            if t+SLOT>cutoff:continue
            for _,available,row in variants[t]:
                if available is not None and available<=cutoff:
                    chosen.append(row);break
        return chosen,meta

    def pending_latest(self,origin,cutoff):
        """Keep existing grace behavior; don't issue while best tail is pending."""
        values=self._versions(self.current).get(origin-SLOT,[])
        if not values:return False
        return (values[0][1] is not None and values[0][1]>cutoff
                and not any(v[1] is not None and v[1]<=cutoff and v[0][0] for v in values))
