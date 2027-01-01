"""Diagnostic-only bounded checkpoint; SQL remains authoritative for accepted rows."""
from pathlib import Path
import json
import re
from .learning_spool import _atomic_json
from .learning_data import aware, quarter_at

PATH = "/data/hp-settlement-checkpoint-v1.json"
MAX_SLOTS = 672
MAX_BYTES = 160_000
TOKEN = re.compile(r"[A-Za-z0-9_+.-]{1,64}")

def token(value):
    if not isinstance(value,str) or not TOKEN.fullmatch(value):
        raise ValueError("invalid diagnostic token")
    return value

def stamp(value):
    t=aware(value)
    if t!=quarter_at(t):raise ValueError("invalid quarter")
    return t

class SettlementCheckpoint:
    def __init__(self,path=PATH):
        self.path=Path(path)
        self.previous=None

    def load(self):
        if not self.path.exists():return None,{}
        if self.path.stat().st_size>MAX_BYTES:raise ValueError("oversized checkpoint")
        d=json.loads(self.path.read_text())
        if d["version"]!=1 or not isinstance(d["rejections"],list) or len(d["rejections"])>MAX_SLOTS:
            raise ValueError("invalid checkpoint")
        slots={}
        for t,reason,detail in d["rejections"]:
            key=stamp(t)
            if key in slots:raise ValueError("duplicate quarter")
            if isinstance(detail,list):
                if len(detail)>8:raise ValueError("invalid detail")
                detail=tuple(token(v) for v in detail)
            elif detail is not None:detail=token(detail)
            slots[key]=(token(reason),detail)
        cursor=stamp(d["cursor"]) if d["cursor"] is not None else None
        self.previous=d
        return cursor,slots

    def save(self,cursor,slots):
        if len(slots)>MAX_SLOTS:raise ValueError("oversized diagnostic window")
        d=dict(version=1,cursor=cursor.isoformat() if cursor else None,
               rejections=[[t.isoformat(),token(r),list(detail) if isinstance(detail,tuple) else detail]
                           for t,(r,detail) in sorted(slots.items())])
        if d==self.previous:return
        _atomic_json(self.path,d)
        self.previous=d
