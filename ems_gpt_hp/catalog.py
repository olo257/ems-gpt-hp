"""Model-specific nominal laboratory points; no OEM map extrapolation."""
from __future__ import annotations
from dataclasses import dataclass
from math import isfinite
from .physics import bounded

PANASONIC_SOURCE = "https://www.aircon.panasonic.eu/GB_en/model/kit-wc07k3e5-wh-sdc0309k3e5-wh-udz07ke5-kit-wc07k6e5-wh-sdc0309k6e5-wh-udz07ke5/"
PANASONIC_CATALOG = "https://cdn.aircon.panasonic.eu/uploads/CZ/Catalogues/Panasonic%20tepeln%C3%A1%20%C4%8Derpadla%20%28A2W%29%20velk%C3%BD%20katalog%20v%20angli%C4%8Dtin%C4%9B%202024-2025.pdf#page=52"

@dataclass(frozen=True)
class Performance:
    heat_kw: float
    cop: float

    def __post_init__(self):
        bounded("heat_kw", self.heat_kw, .1, 50)
        bounded("cop", self.cop, 1, 12)

    @property
    def electric_kw(self):
        return self.heat_kw/self.cop

@dataclass(frozen=True)
class Catalog:
    model: str
    indoor: str
    outdoor: str
    ambient_c: tuple
    supply_c: tuple
    grid: tuple
    source: str
    backup_heater_kw: float

    def __post_init__(self):
        for axis in (self.ambient_c, self.supply_c):
            if len(axis)<2 or any(not isfinite(x) for x in axis) or any(b<=a for a,b in zip(axis,axis[1:])):
                raise ValueError("catalog axes must be strictly increasing")
        if len(self.grid)!=len(self.ambient_c) or any(len(r)!=len(self.supply_c) for r in self.grid):
            raise ValueError("catalog grid shape mismatch")
        if not all(isinstance(p,Performance) for r in self.grid for p in r):
            raise ValueError("catalog grid requires Performance values")
        bounded("backup_heater_kw",self.backup_heater_kw,0,30)

    def nominal(self, ambient_c, supply_c):
        """Bilinear interpolation of capacity and electrical power, not COP;
        exact anchors reproduce both. Strict rectangular domain."""
        bounded("ambient_c",ambient_c,-50,60)
        bounded("supply_c",supply_c,0,90)
        if not (self.ambient_c[0]<=ambient_c<=self.ambient_c[-1]
                and self.supply_c[0]<=supply_c<=self.supply_c[-1]):
            return None
        def bracket(axis,value):
            for i,(a,b) in enumerate(zip(axis,axis[1:])):
                if a<=value<=b:
                    return i,(value-a)/(b-a)
            raise AssertionError("bracket")
        i,a=bracket(self.ambient_c,ambient_c)
        j,b=bracket(self.supply_c,supply_c)
        terms=[((1-a)*(1-b),self.grid[i][j]),(a*(1-b),self.grid[i+1][j]),
               ((1-a)*b,self.grid[i][j+1]),(a*b,self.grid[i+1][j+1])]
        q=sum(w*p.heat_kw for w,p in terms)
        e=sum(w*p.electric_kw for w,p in terms)
        return Performance(q,q/e)

    def reference(self, ambient_c, supply_c):
        """Nominal reference, or explicitly labelled low-lift physics prior.
        The 5 K approach temperatures are modelling assumptions, not OEM data.
        No nominal capacity is claimed below W35 or outside the OEM grid.
        """
        p=self.nominal(ambient_c,supply_c)
        if p is not None:
            return p.cop,p.heat_kw,"OEM_NOMINAL_INTERPOLATION"
        if self.supply_c[0]-10 <= supply_c < self.supply_c[0]:
            anchor=self.nominal(ambient_c,self.supply_c[0])
            if anchor is None:
                return None
            def carnot(water):
                hot=water+5+273.15
                cold=ambient_c-5+273.15
                return hot/(hot-cold)
            cop=anchor.cop*carnot(supply_c)/carnot(self.supply_c[0])
            if not 1<=cop<=10:
                return None
            return cop,None,"LOW_LIFT_PHYSICS_PRIOR_NOT_OEM"
        return None

PANASONIC_K7 = Catalog(
    model="KIT-WC07K3E5",indoor="WH-SDC0309K3E5",outdoor="WH-UDZ07KE5",
    ambient_c=(-7.,2.,7.),supply_c=(35.,55.),
    grid=((Performance(5.75,2.95),Performance(5.35,1.98)),
          (Performance(6.85,3.43),Performance(6.25,2.23)),
          (Performance(7.,4.86),Performance(7.,2.92))),
    source=PANASONIC_SOURCE,backup_heater_kw=3.)
CATALOGS={PANASONIC_K7.model:PANASONIC_K7}

def profile(model="KIT-WC07K3E5"):
    if model not in CATALOGS:
        raise ValueError("unsupported exact equipment profile")
    p=CATALOGS[model]
    return {"model":p.model,"indoor":p.indoor,"outdoor":p.outdoor,
            "backup_heater_kw":p.backup_heater_kw,"source":p.source,"catalog_document":PANASONIC_CATALOG,
            "source_kind":"OEM_NOMINAL_LAB_POINTS","actuation":False,
            "points":[{"ambient_c":a,"supply_c":w,"heat_kw":x.heat_kw,"cop":x.cop,"electric_kw":x.electric_kw}
            for a,row in zip(p.ambient_c,p.grid) for w,x in zip(p.supply_c,row)]}
