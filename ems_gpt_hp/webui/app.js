"use strict";
const $=id=>document.getElementById(id);
const fmt=(v,n=1,unit="")=>typeof v==="number"&&Number.isFinite(v)?v.toLocaleString("pl-PL",{minimumFractionDigits:n,maximumFractionDigits:n})+(unit?" "+unit:""):"—";
const put=(id,v)=>{const el=$(id);if(el)el.textContent=v??"—"};
let uiTimezone="Europe/Warsaw";
const date=v=>v?new Date(v).toLocaleString("pl-PL",{timeZone:uiTimezone,month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}):"—";
let hours=48,history=[],operationHistory=[],forecast=[],shadowForecast=[],previewRows=[],coreForecast=[],coreReference=[],actualForecast=[],coreIsCo=false,referenceIsCo=false,referenceSame=false,coreExpected=null,referenceExpected=null,connected=false,generation=0;
const labels={SHARED_CORE:"Odzysk zarządzany przez Core",AVAILABLE:"Dostępna",LEGACY:"Tryb dotychczasowy",WAITING_SCHEMA:"Oczekiwanie na schemat",WAITING_DB_PASSWORD:"Wprowadź hasło SQL",CONNECTED:"Połączona",COLLECTING:"Zbieranie danych",PAUSED:"Wstrzymano",WAITING:"Oczekiwanie",MISSING:"Brak próbki",RESEARCH_ACCEPTED:"Zaliczone badawczo",RESEARCH_COMPLETE:"Badanie zakończone",INSUFFICIENT_HISTORY:"Za krótka historia",INSUFFICIENT_VALID_HISTORY:"Za mało poprawnych pomiarów",RESEARCH_PARTIAL:"Niepełna prognoza",NOT_CALIBRATED_NO_IRRADIANCE:"Brak danych W/m²",CALENDAR_SLOT_MISSING:"Brak kwadransu w kalendarzu",LINKED:"Powiązany",DISABLED:"Wyłączony",CALENDAR_UNAVAILABLE:"Brak dostępu",NOT_CHECKED:"Jeszcze nie sprawdzono",HEAT:"CO",DHW:"CWU",DEFROST:"Odszranianie",IDLE:"Postój",MIXED:"Mieszany",AUX:"Grzałka",UNKNOWN:"Nieznany",SCHEMA_OR_CONNECTION_ERROR:"Brak schematu lub połączenia",LEARNING_OR_SQL_ERROR:"Błąd SQL/uczenia",NO_VALID_NUMERIC:"Brak poprawnych liczb",READ_OR_SQL_ERROR:"Błąd odczytu lub zapisu",NOT_CALIBRATED:"Nie skalibrowano",UNAVAILABLE:"Niedostępny",REJECTED:"Odrzucony"};
Object.assign(labels,{RECOVERY_SCHEMA_REQUIRED:"Wymagany schemat odzysku SQL",READ_ERROR:"Błąd odczytu",WRITE_ERROR:"Błąd zapisu SQL",MISSED_DEADLINE:"Pominięta minuta",ROLLUP:"Agregacja",WAITING_ROLLUP:"Oczekiwanie na zamknięcie kwadransa",WAITING_SHARED_CONTEXT:"Oczekiwanie na dane Core",LEARNING:"Uczenie",FORECASTING:"Prognozowanie",ERROR:"Błąd",STARTING:"Rozruch",OUTAGE:"Przerwa w zapisie",GAPS:"Luki lub brak mocy CO",OK:"Zapis ciągły",MONITOR_STALE:"Brak świeżej kontroli SQL",READ_UNAVAILABLE:"Brak dostępu do odczytu bazy",SPOOL_ERROR:"Błąd kolejki lokalnej",PENDING:"Oczekujące zapisy",EMPTY:"Pusta",FULL:"Pełna",FLUSHING:"Zapisywanie kolejki",RETRYING:"Ponawianie SQL",SCANNING:"Sprawdzanie luk",GAPS_REMAIN:"Pozostały luki"});
Object.assign(labels,{HA_RETRYING:"Ponawianie odczytu HA",HA_TIMEOUT:"Przekroczony czas odpowiedzi HA",HA_CONNECTION:"Niedostępne połączenie HA",HA_INVALID_RESPONSE:"Nieprawidłowa odpowiedź HA",HA_READ_ERROR:"Inny błąd odczytu HA"});
const label=v=>labels[v]||v||"—";
async function get(path){const r=await fetch("./api/"+path,{cache:"no-store",credentials:"same-origin"});if(!r.ok)throw Error("HTTP "+r.status);return r.json()}
function plot(id,rows,series,timeKey,unit="",scale="zero"){
  const c=$(id);if(!c||!c.clientWidth)return;const ctx=c.getContext("2d"),style=getComputedStyle(document.documentElement);
  const w=c.clientWidth,h=c.clientHeight,dpr=Math.min(window.devicePixelRatio||1,2);
  c.width=w*dpr;c.height=h*dpr;ctx.scale(dpr,dpr);ctx.clearRect(0,0,w,h);
  const nums=rows.flatMap(r=>series.map(s=>r[s.key])).filter(x=>typeof x==="number"&&Number.isFinite(x));
  const color=style.getPropertyValue("--muted").trim(),line=style.getPropertyValue("--line").trim();
  ctx.font="11px system-ui";ctx.fillStyle=color;
  if(!nums.length){ctx.textAlign="center";ctx.fillText("Brak wystarczających danych",w/2,h/2);return}
  let lo=Math.min(0,...nums),hi=Math.max(...nums);
  if(scale==="temperature"){lo=Math.floor((Math.min(...nums)-.2)*2)/2;hi=Math.ceil((Math.max(...nums)+.2)*2)/2;}
  if(scale==="symmetric"){hi=Math.max(.5,Math.ceil(Math.max(...nums.map(Math.abs))*2)/2);lo=-hi;}
  if(hi===lo)hi=lo+1;
  const left=unit.includes("kWh")?55:42,right=14,top=unit?28:12,bottom=28,ww=w-left-right,hh=h-top-bottom;
  if(unit){ctx.textAlign="left";ctx.fillText(unit,left,12)}
  const x=i=>left+ww*i/Math.max(1,rows.length-1),y=v=>top+hh*(hi-v)/(hi-lo);
  for(let i=0;i<=4;i++){const value=lo+(hi-lo)*i/4,k=y(value);ctx.strokeStyle=line;ctx.beginPath();ctx.moveTo(left,k);ctx.lineTo(w-right,k);ctx.stroke();ctx.fillStyle=color;ctx.textAlign="right";ctx.fillText(value.toLocaleString("pl-PL",{maximumFractionDigits:unit.includes("kWh")?3:1}),left-6,k+4)}
  const ticks=Math.min(rows.length,w<420?2:5);for(let i=0;i<ticks;i++){const k=Math.round(i*(rows.length-1)/Math.max(1,ticks-1));ctx.fillStyle=color;ctx.textAlign=i===0?"left":i===ticks-1?"right":"center";ctx.fillText(date(rows[k][timeKey]),x(k),h-7)}
  for(const s of series){ctx.strokeStyle=style.getPropertyValue(s.color).trim();ctx.lineWidth=2;if(ctx.setLineDash)ctx.setLineDash(s.dash||[]);ctx.beginPath();let drawing=false;
    rows.forEach((r,i)=>{const value=r[s.key];if(typeof value!=="number"||!Number.isFinite(value)){drawing=false;return}if(!drawing){ctx.moveTo(x(i),y(value));drawing=true}else ctx.lineTo(x(i),y(value))});ctx.stroke();if(ctx.setLineDash)ctx.setLineDash([]);
    ctx.fillStyle=style.getPropertyValue(s.color).trim();
    rows.forEach((r,i)=>{const v=r[s.key];if(Number.isFinite(v)&&!Number.isFinite(rows[i-1]?.[s.key])&&!Number.isFinite(rows[i+1]?.[s.key])){ctx.beginPath();ctx.arc(x(i),y(v),2,0,Math.PI*2);ctx.fill()}});
  }
}
function temperatureHistory(rows){
  if(!rows.length)return [];
  const hours=new Map(rows.filter(r=>Number.isFinite(Date.parse(r.hour_start_utc))).map(r=>[Date.parse(r.hour_start_utc),r]));
  if(!hours.size)return [];
  const start=Math.min(...hours.keys()),end=Math.max(...hours.keys()),padded=[];
  if(end-start>720*3600000)return rows;
  for(let t=start;t<=end;t+=3600000)padded.push(hours.get(t)||{hour_start_utc:new Date(t).toISOString()});
  return padded;
}
const ENERGY_SERIES=[
  {key:"co_thermal_kwh",color:"--co",thermal:true},
  {key:"co_electric_kwh",color:"--co",thermal:false},
  {key:"dhw_thermal_kwh",color:"--dhw",thermal:true},
  {key:"dhw_electric_kwh",color:"--dhw",thermal:false},
  {key:"cool_thermal_kwh",color:"--cool",thermal:true},
  {key:"cool_electric_kwh",color:"--cool",thermal:false}
];
function operationChartRows(co,operation){
  const grid=new Map();
  for(const [rows,keys] of [[co,["co_thermal_kwh","co_electric_kwh","defrost_sample_minutes"]],
    [operation,["dhw_thermal_kwh","dhw_electric_kwh","cool_thermal_kwh","cool_electric_kwh"]]]){
    for(const row of rows){
      const t=Date.parse(row.hour_start_utc);
      if(!Number.isFinite(t)||t%3600000!==0)continue;
      const merged=grid.get(t)||{hour_start_utc:new Date(t).toISOString()};
      for(const key of keys)if(Number.isFinite(row[key]))merged[key]=row[key];
      grid.set(t,merged);
    }
  }
  return temperatureHistory([...grid.values()].sort((a,b)=>Date.parse(a.hour_start_utc)-Date.parse(b.hour_start_utc)));
}
function drawOperationChart(rows){
  const c=$("energyChart");if(!c||!c.clientWidth)return;
  const w=c.clientWidth,h=c.clientHeight,dpr=Math.min(window.devicePixelRatio||1,2);
  c.width=w*dpr;c.height=h*dpr;
  const ctx=c.getContext("2d"),style=getComputedStyle(document.documentElement);
  const color=k=>style.getPropertyValue(k).trim();
  ctx.scale(dpr,dpr);ctx.clearRect(0,0,w,h);ctx.font="11px system-ui";ctx.fillStyle=color("--muted");
  const values=rows.flatMap(r=>ENERGY_SERIES.map(s=>r[s.key])).filter(Number.isFinite);
  const defrost=rows.some(r=>Number.isFinite(r.defrost_sample_minutes)&&r.defrost_sample_minutes>=0&&r.defrost_sample_minutes<=60);
  if(!values.length&&!defrost){ctx.textAlign="center";ctx.fillText("Brak wystarczających danych",w/2,h/2);return}
  const left=44,right=43,top=30,bottom=29,ww=w-left-right,hh=h-top-bottom;
  if(ww<=0||hh<=0)return;
  const step=ww/Math.max(1,rows.length),x=i=>left+step*(i+.5);
  const hi=Math.max(1,...values),y=v=>top+hh*(1-v/hi),ym=v=>top+hh*(1-v/60);
  ctx.textAlign="left";ctx.fillText("kWh",left,14);
  ctx.textAlign="right";ctx.fillText("min",w-right,14);
  for(let i=0;i<=4;i++){
    const v=hi*i/4,k=y(v);ctx.strokeStyle=color("--line");ctx.beginPath();ctx.moveTo(left,k);ctx.lineTo(w-right,k);ctx.stroke();
    ctx.fillStyle=color("--muted");ctx.textAlign="right";ctx.fillText(v.toLocaleString("pl-PL",{maximumFractionDigits:2}),left-5,k+4);
    ctx.textAlign="left";ctx.fillText(String(i*15),w-right+5,k+4);
  }
  // Defrost uses a fixed independent 0–60 minute axis. Missing is not zero.
  ctx.fillStyle=color("--defrost");ctx.globalAlpha=.38;
  rows.forEach((r,i)=>{
    const v=r.defrost_sample_minutes;
    if(Number.isFinite(v)&&v>0&&v<=60){const bw=Math.min(32,step*.86);ctx.fillRect(x(i)-bw/2,ym(v),bw,hh*v/60)}
  });ctx.globalAlpha=1;
  for(const s of ENERGY_SERIES){
    ctx.strokeStyle=color(s.color);ctx.fillStyle=color(s.color);ctx.lineWidth=s.thermal?2:1.6;ctx.setLineDash(s.thermal?[]:[5,3]);
    ctx.beginPath();let drawing=false;
    rows.forEach((r,i)=>{const v=r[s.key];if(!Number.isFinite(v)){drawing=false;return}
      if(drawing)ctx.lineTo(x(i),y(v));else{ctx.moveTo(x(i),y(v));drawing=true}});
    ctx.stroke();ctx.setLineDash([]);
    rows.forEach((r,i)=>{const v=r[s.key];if(Number.isFinite(v)&&!Number.isFinite(rows[i-1]?.[s.key])&&!Number.isFinite(rows[i+1]?.[s.key])){
      ctx.beginPath();ctx.arc(x(i),y(v),2,0,Math.PI*2);ctx.fill()}});
  }
  const ticks=Math.min(rows.length,w<420?2:5);
  for(let i=0;i<ticks;i++){const k=Math.round(i*(rows.length-1)/Math.max(1,ticks-1));ctx.fillStyle=color("--muted");ctx.textAlign=i===0?"left":i===ticks-1?"right":"center";ctx.fillText(date(rows[k].hour_start_utc),i===0?left:i===ticks-1?w-right:x(k),h-7)}
}
let latestAId=null,shadowAId=null,latestACutoff=null,shadowCutoff=null;
const A_MODEL_KIND="QUARTER_HOUR_CO_0.5.2";
const A_SERIES=[{key:"candidate_kwh",color:"--teal",name:"A"},{key:"core_proxy_kwh",color:"--amber",name:"Proxy Core"},{key:"persistence_kwh",color:"--blue",name:"Średnia 24 h"}];
const SHADOW_SERIES=[{key:"a_kwh",color:"--teal",name:"A"},{key:"weather_kwh",color:"--blue",name:"B"},{key:"weather_defrost_kwh",color:"--amber",name:"C"},{key:"c_plus_kwh",color:"--defrost",name:"C+"}];
const QUARTER_MS=900000;
function forecastGrid(origin,rows,timeKey,series){
  const start=Date.parse(origin);
  if(!Number.isFinite(start)||start%QUARTER_MS!==0||!Array.isArray(rows))return [];
  const byTime=new Map();
  for(const row of rows){
    const t=Date.parse(row[timeKey]);
    if(!Number.isFinite(t)||t<start||t>=start+192*QUARTER_MS||(t-start)%QUARTER_MS!==0)continue;
    if(byTime.has(t)){byTime.set(t,{});continue}
    const valid={};
    for(const {key} of series)if(Number.isFinite(row[key])&&row[key]>=0)valid[key]=row[key];
    byTime.set(t,valid);
  }
  return Array.from({length:192},(_,i)=>{const t=start+i*QUARTER_MS;return {[timeKey]:new Date(t).toISOString(),...byTime.get(t)}});
}
function forecastCoverage(rows,series){
  return rows.length?series.map(({key,name})=>name+" "+rows.filter(r=>Number.isFinite(r[key])).length+"/192").join(" · "):"—";
}
function forecastReason(v){
  const reasons={MISSING_OR_STALE_WEATHER:"Brak aktualnej zarchiwizowanej pogody",MISSING_CAUSAL_24H_CONTEXT:"Brak kompletnych danych 24 h dostępnych przed decyzją",INSUFFICIENT_14D_HISTORY:"Za krótka historia (14 dni)",INSUFFICIENT_ARCHIVED_ISSUES:"Za mało archiwalnych partii pogody i prognoz",INSUFFICIENT_WEATHER_TRAINING:"Za mało danych do uczenia modelu pogodowego",RESEARCH_FORECAST:"Prognoza badawcza dostępna",MODULATION_RESEARCH_FAILED:"Błąd badania modulacji",INSUFFICIENT_RECENT_MODULATION_OR_DEFROST:"Za mało ostatnich danych modulacji lub odszraniania",INSUFFICIENT_MATCHED_ISSUE_DAYS:"Za mało dni ze wspólnymi partiami",INSUFFICIENT_MATCHED_TRAINING:"Za mało wspólnych danych do uczenia",INSUFFICIENT_MATCHED_FIT:"Brak dopasowania na wspólnej próbie",PARTIAL_SUPPORTED_WEATHER:"Prognoza tylko dla części warunków pogodowych",NO_SUPPORTED_WEATHER_BINS:"Brak danych uczących dla prognozowanych warunków pogodowych"};
  return reasons[v]||label(v);
}
function renderForecastBatch(f,failed=false){
  const batch=f?.batch,known=batch?.model_kind===A_MODEL_KIND;
  latestAId=known?batch.forecast_id:null;latestACutoff=known?Date.parse(batch.issued_at_utc)+QUARTER_MS:null;
  forecast=known?forecastGrid(batch.issued_at_utc,f.steps,"slot_start_utc",A_SERIES):[];
  put("forecastStatus",failed?"Odczyt niedostępny":batch?known?(batch.status==="RESEARCH_COMPLETE"?"Pełna prognoza":label(batch.status)):"Starszy lub inny model":"Brak partii");
  put("forecastEmpty",failed?"Odczyt archiwum niedostępny.":batch&&!known?"Partia innego modelu — nie prezentujemy jej jako A.":forecast.some(r=>Number.isFinite(r.candidate_kwh))?"":"Brak zapisanej prognozy A; serie odniesienia mogą być dostępne.");
  put("forecastIssued",batch?"Początek prognozy: "+date(batch.issued_at_utc)+" · "+(known?"Model historyczny (A)":batch.model_kind||"Nieznany model")+" · "+fmt(batch.training_examples,0)+" przykładów uczenia"+(batch.source==="PAST_MEASUREMENTS_WITH_HA_RECORDER"?" · pomiary z historią Recorder":batch.source==="PAST_MEASUREMENTS_ONLY"?" · wyłącznie historia pomiarów":""):"—");
  put("forecastCoverage",forecastCoverage(forecast,A_SERIES));
}
function renderShadowForecast(r){
  const data=r?.latest,meta=data?.metadata,report=data?.report;
  const valid=meta&&report&&report.a_forecast_id===meta.forecast_id&&report.a_model_kind===A_MODEL_KIND&&Date.parse(report.issued_at_utc)===Date.parse(meta.origin_utc);
  shadowAId=valid?meta.forecast_id:null;shadowCutoff=valid?Date.parse(meta.finished_at_utc):null;
  shadowForecast=valid?forecastGrid(meta.origin_utc,report.steps,"start_utc",SHADOW_SERIES):[];
  put("shadowForecastStatus",valid?"Początek: "+date(meta.origin_utc)+" · decyzja: "+date(meta.decision_at_utc)+" · zapis: "+date(meta.finished_at_utc)+" · "+forecastReason(report.reason||report.status):data?"Partia starsza lub niespójna — pominięta":r?"Brak zarchiwizowanej partii":"Archiwum porównawcze niedostępne lub wyłączone");
  put("shadowForecastCoverage",forecastCoverage(shadowForecast,SHADOW_SERIES));
}
const COMPARE_SERIES=[
  {key:"candidate_kwh",name:"A · najnowsza",color:"--teal"},
  {key:"a_kwh",name:"A · wspólna partia",color:"--teal",dash:[3,3]},
  {key:"weather_kwh",name:"B · pogoda",color:"--blue"},
  {key:"weather_defrost_kwh",name:"C · odszranianie",color:"--amber"},
  {key:"c_plus_kwh",name:"C+ · modulacja",color:"--defrost"},
  {key:"core_kwh",name:"Core · aktualny plan",color:"--core-forecast"},
  {key:"reference_kwh",name:"Core · plan przed A",color:"--core-forecast",dash:[7,3]},
  {key:"core_proxy_kwh",name:"Proxy Core",color:"--proxy-forecast",dash:[5,3]},
  {key:"persistence_kwh",name:"Średnia 24 h",color:"--persistence-forecast",dash:[3,3]},
  {key:"preview_kwh",name:"Średnia 7 dni",color:"--preview-forecast",dash:[7,3]},
  {key:"actual_kwh",name:"Pomiar CO",color:"--actual-forecast"}
];
function comparisonGrid(groups){
  const grid=new Map();
  for(const [rs,timeKey,keys] of groups){
    for(const row of rs){
      const t=Date.parse(row[timeKey]);
      if(!Number.isFinite(t)||t%QUARTER_MS!==0)continue;
      const item=grid.get(t)||{slot_start_utc:new Date(t).toISOString()};
      for(const key of keys)if(Number.isFinite(row[key])&&row[key]>=0)item[key]=row[key];
      grid.set(t,item);
    }
  }
  if(!grid.size)return [];
  const first=Math.min(...grid.keys()),last=Math.max(...grid.keys());
  // Guard against unexpectedly stale batches; avoid unbounded canvas allocation.
  const start=Math.max(first,last-7*96*QUARTER_MS);
  return Array.from({length:1+(last-start)/QUARTER_MS},(_,i)=>{const t=start+i*QUARTER_MS;return grid.get(t)||{slot_start_utc:new Date(t).toISOString()}});
}
function statsFor(rows,key,allowError=true,cutoff=-Infinity){
  const known=rows.filter(r=>Number.isFinite(r[key]));
  const paired=allowError?known.filter(r=>Number.isFinite(r.actual_kwh)&&Date.parse(r.slot_start_utc)>=cutoff):[];
  const sum=(rs,fn)=>rs.reduce((a,r)=>a+fn(r),0);
  const actual=sum(paired,r=>r.actual_kwh),abs=sum(paired,r=>Math.abs(r[key]-r.actual_kwh));
  return {count:known.length,total:known.length?sum(known,r=>r[key]):null,pairs:paired.length,
    mae:paired.length?abs/paired.length:null,bias:paired.length?sum(paired,r=>r[key]-r.actual_kwh)/paired.length:null,
    wape:paired.length&&actual>0?100*abs/actual:null};
}
function tableRows(id,items){
  const body=$(id);if(!body)return;body.replaceChildren();
  for(const item of items){const tr=document.createElement("tr");for(const value of item){const td=document.createElement("td");td.textContent=value??"—";tr.append(td)}body.append(tr)}
}
function drawComparison(){
  const same=latestAId&&latestAId===shadowAId;
  const fkeys=A_SERIES.map(s=>s.key);
  const groups=[[forecast,"slot_start_utc",fkeys],[shadowForecast,"start_utc",SHADOW_SERIES.filter(s=>!same||s.key!=="a_kwh").map(s=>s.key)],
    [coreForecast,"slot_start_utc",["core_kwh"]],[coreReference,"slot_start_utc",["reference_kwh"]],[previewRows.map(r=>({...r,preview_kwh:r.candidate_kwh})),"slot_start_utc",["preview_kwh"]]];
  const base=comparisonGrid(groups);
  const lower=Date.parse(base[0]?.slot_start_utc),upper=Date.parse(base.at(-1)?.slot_start_utc);
  groups.push([actualForecast.filter(r=>{const t=Date.parse(r.slot_start_utc);return t>=lower&&t<=upper}),"slot_start_utc",["actual_kwh"]]);
  const grid=comparisonGrid(groups);
  const series=COMPARE_SERIES.filter(s=>!(same&&s.key==="a_kwh")&&!(s.key==="reference_kwh"&&referenceSame)&&!(s.key==="preview_kwh"&&!previewRows.length));
  plot("forecastChart",grid,series,"slot_start_utc","kWh / 15 min");
  const legend=$("comparisonLegend");
  if(legend){legend.replaceChildren();for(const spec of series){const span=document.createElement("span"),swatch=document.createElement("i");swatch.style.backgroundColor="var("+spec.color+")";span.append(swatch,document.createTextNode(spec.name));legend.append(span)}}
  tableRows("forecastStats",series.filter(s=>s.key!=="actual_kwh").map(s=>{
    const cut=["a_kwh","weather_kwh","weather_defrost_kwh","c_plus_kwh"].includes(s.key)?shadowCutoff:["candidate_kwh","core_proxy_kwh","persistence_kwh"].includes(s.key)?latestACutoff:-Infinity;
    const v=statsFor(grid,s.key,s.key==="core_kwh"?coreIsCo:s.key==="reference_kwh"?referenceIsCo:s.key!=="preview_kwh"&&Number.isFinite(cut),cut??Infinity);
    const expected=s.key==="core_kwh"?coreExpected:s.key==="reference_kwh"?referenceExpected:192;
    return [s.name,v.count+" / "+(expected??"—"),fmt(v.total,3),v.pairs,fmt(v.mae,4),fmt(v.bias,4),fmt(v.wape,1,"%")];
  }));
  const overlap=grid.filter(r=>coreIsCo&&Number.isFinite(r.core_kwh)&&Number.isFinite(r.candidate_kwh));
  const energyA=statsFor(overlap,"candidate_kwh").total,energyCore=statsFor(overlap,"core_kwh").total;
  put("overlapCoreStats",overlap.length?"Wspólny horyzont A / aktualny Core: "+overlap.length+" kwadransów · A "+fmt(energyA,3,"kWh")+" / Core "+fmt(energyCore,3,"kWh")+" · różnica A − Core "+fmt(energyA-energyCore,3,"kWh"):"Brak wspólnego horyzontu z potwierdzonym CO.");
  const common=grid.filter(r=>referenceIsCo&&Number.isFinite(r.reference_kwh)&&Number.isFinite(r.candidate_kwh)&&Number.isFinite(r.actual_kwh)&&Date.parse(r.slot_start_utc)>=latestACutoff);
  const a=statsFor(common,"candidate_kwh"),c=statsFor(common,"reference_kwh");
  put("matchedCoreStats",common.length?"Wspólna próba A i Core opublikowany przed emisją A: "+common.length+" par · MAE A / Core "+fmt(a.mae,4)+" / "+fmt(c.mae,4)+" kWh/15 min · WAPE "+fmt(a.wape,1,"%")+" / "+fmt(c.wape,1,"%"):"Wspólna próba A i Core: brak późniejszych kompletnych pomiarów lub potwierdzonego trybu CO.");
}
function renderCoreForecast(data){
  const core=data?.core;
  coreForecast=core?.status==="OK"?core.steps||[]:[];coreExpected=core?.expected_slots??null;
  actualForecast=data?.actual||[];coreIsCo=core?.is_co===true;
  const ref=latestAId&&data?.reference_a_forecast_id===latestAId?data?.reference:null;
  referenceExpected=ref?.expected_slots??null;referenceIsCo=ref?.is_co===true;referenceSame=ref?.run_id!=null&&ref.run_id===core?.run_id;
  coreReference=ref?.status==="OK"?(ref.steps||[]).map(r=>({...r,reference_kwh:r.core_kwh})):[];
  put("coreReferenceStatus",ref?.status==="OK"?"Core przed emisją A · publikacja "+date(ref.issued_at_utc)+(referenceSame?" · ta sama partia co aktualny plan":""):"Archiwalny plan Core przed emisją A niedostępny.");
  put("coreForecastStatus",core?.status==="OK"?"Core · publikacja "+date(core.issued_at_utc)+" · "+(core.mode||"niepotwierdzony tryb")+" · "+(core.model||"model nieustalony")+(coreIsCo?"":" · bez oceny błędu CO"):
    "Prognoza opublikowana przez Core niedostępna"+(core?.status?" ("+core.status+")":""));
}
function renderDailyBalance(data){
  const today=data?.today,yesterday=data?.yesterday;
  put("dailyBalanceStatus",today?"Dzisiaj "+today.local_day+" · do "+date(today.end_utc)+" · "+today.expected_slots+" zamkniętych kwadransów"+(Object.values(data.sources||{}).some(s=>s!=="OK")?" · częściowy odczyt":""):"Bilans niedostępny.");
  put("balanceYesterday",yesterday?"Wczoraj "+yesterday.local_day:"Wczoraj");
  const rows=[];
  const val=(day,mode,key)=>{const r=day?.modes?.[mode];if(!r)return "—";const coverage=key==="ee_kwh"?r.ee_slots:r.thermal_slots;return key==="efficiency"?fmt(r[key],2):fmt(r[key],2)+" ("+coverage+"/"+day.expected_slots+")"};
  for(const [mode,name] of [["co","CO"],["dhw","CWU"],["cool","Chłodzenie"]]){
    for(const [key,metric] of [["ee_kwh","EE"],["thermal_kwh","E "+(mode==="cool"?"chł.":"cieplna")],["efficiency",mode==="cool"?"EER":"COP"]])
      rows.push([name+" · "+metric,val(today,mode,key),val(yesterday,mode,key)]);
  }
  tableRows("balanceRows",rows);
}
let referenceChartRows=[];
function drawReference(){
  if($("houseReference")?.classList.contains("hidden"))return;
  const points=zoneReport.fireplace_detection?.points||[];
  plot("fireTempChart",points,[{key:"day_c",color:"--amber"},{key:"rooms_c",color:"--teal"}],"slot_start_utc","°C","temperature");
  const gaps=points.map(r=>({...r,heat:["LOCAL_HEATING","RETAINED_HEAT"].includes(r.state)?r.delta_c:null,cooling:r.state==="LOCAL_COOLING"?r.delta_c:null}));
  plot("fireGapChart",gaps,[{key:"delta_c",color:"--blue"},{key:"heat",color:"--amber"},{key:"cooling",color:"--teal"}],"slot_start_utc","°C","temperature");
  for(const [id,z] of [["refHomeChart","home"],["refGarageChart","garage"]])plot(id,referenceChartRows,[{key:z+"_actual_c",color:"--teal"},{key:z+"_model_c",color:"--blue",dash:[5,4]}],"slot_start_utc","°C","temperature");
  plot("refDeltaChart",referenceChartRows,[{key:"home_delta_c",color:"--teal"},{key:"garage_delta_c",color:"--amber"}],"slot_start_utc","°C","symmetric");
}
function housePower(v){return Number.isFinite(v)?(v>0?"+":"")+fmt(v,2,"kW"):"—"}
function houseArrow(id,value,marker){
  const el=$(id);if(!el)return;
  el.removeAttribute("marker-start");el.removeAttribute("marker-end");
  el.dataset.flow=!Number.isFinite(value)?"unknown":value===0?"zero":"active";
  if(Number.isFinite(value)&&value!==0)el.setAttribute(value>0?"marker-end":"marker-start","url(#"+marker+")");
}
let zoneReport={},zoneLive={};
function renderZones(){
  const cfg=zoneReport.geometry||{},r=zoneReport.latest||{},latest=r.latest||{},p=r.parameters||r.candidate_parameters||{},shown=r.accepted?latest:{};
  const gs=Object.values(cfg);
  put("zoneGeometryTotal",gs.length===4?"Łącznie: "+fmt(gs.reduce((v,g)=>v+g.area_m2,0),1,"m²")+" · "+fmt(gs.reduce((v,g)=>v+g.volume_m3,0),1,"m³"):"Geometria: —");
  const keys=["day","rooms","other","garage"],names=["Dzienna","Pokoje","Pozostałe","Garaż"];
  put("zoneLiveStamp",zoneLive.house?.checked_at_utc?"HA · "+date(zoneLive.house.checked_at_utc):"HA · brak odczytu");
  put("zoneModelStamp",zoneReport.state==="DISABLED"?"Model czterostrefowy wyłączony":(label(r.status||zoneReport.state)||"Oczekiwanie")+(r.accepted?" · zaakceptowana":r.status?" · niezaakceptowana":"")+(r.finished_at_utc?" · "+date(r.finished_at_utc):"")+(latest.slot_utc?" · kwadrans "+date(latest.slot_utc):""));
  const zs=zoneReport.state;
  const zoneState=zs==="IDLE"?(r.status?label(r.status):"Oczekiwanie na raport"):zs==="WAITING_DATABASE"?"Oczekiwanie na bazę":zs?label(zs):"Oczekiwanie na raport";
  put("physicalStatus",zoneState+(r.status&&zs==="IDLE"?(r.accepted?" · zaakceptowana badawczo":" · niezaakceptowana"):""));
  put("physicalPairs",fmt(r.training_pairs,0)+" / 672");
  put("physicalCoverage",fmt(zoneReport.complete_temperature_quarters,0));
  put("zoneOutdoor",fmt(zoneLive.house?.outdoor_c,2,"°C"));
  put("zoneOutdoorRh",fmt(zoneLive.house?.outdoor_rh_pct,1,"%"));put("zoneWind",fmt(zoneLive.house?.wind_kmh,1,"km/h"));put("zoneCircuit",housePower(zoneLive.house?.circuit_kw));
  keys.forEach((k,i)=>{
    const g=cfg[k];
    put("zoneGeometry"+i,g?fmt(g.area_m2,1,"m²")+" / "+fmt(g.volume_m3,1,"m³"):"—");
    put("zoneActual"+i,fmt(zoneLive.zone_temperatures?.zones?.[i],2,"°C"));
    put("zonePred"+i,fmt(shown.model_c?.[i],2,"°C"));
    put("zoneCo"+i,housePower(shown.heat_kw?.[i]));put("zoneLoss"+i,housePower(shown.loss_kw?.[i]));
    put("zoneResidual"+i,housePower(shown.unexplained_residual_kw?.[i]));
    houseArrow("zoneLossPath"+i,shown.loss_kw?.[i],"zoneArrow");houseArrow("zoneCoPath"+i,shown.heat_kw?.[i],"zoneArrow");
  });
  const sensors=[["salon","Salon"],["dining","Jadalnia"],["room1","Pokój 1"],["room2","Pokój 2"],["room3","Pokój 3"],["bath","Łazienka"],["garage","Garaż"]];
  tableRows("zoneSensorRows",sensors.map(([k,n])=>[zoneReport.sensor_labels?.[k]||zoneLive.zone_temperatures?.sensor_names?.[k]||n,fmt(zoneLive.zone_temperatures?.sensors?.[k],2,"°C"),fmt(zoneReport.coverage?.[k],0)]));
  put("zoneTraining","Pary uczące: "+fmt(r.training_pairs,0)+" / 672 (ostatni raport "+date(r.finished_at_utc)+") · komplet temperatur: "+fmt(zoneReport.complete_temperature_quarters,0)+" · "+(r.accepted?"zaakceptowany badawczo":"bez zatwierdzonych parametrów")+" · shadow");
  tableRows("zoneValidationRows",["6","12","24"].flatMap(h=>keys.map((k,i)=>{const v=r.validation?.[h],m=v?.zones?.[k];return [h+" h",names[i],fmt(v?.blocks,0),fmt(m?.rmse_c,3),fmt(m?.max_abs_c,3),fmt(m?.persistence_rmse_c,3)]})));
  tableRows("zoneParameterRows",keys.map((k,i)=>[names[i],fmt(p.capacity_kwh_per_k?.[i],2),fmt(p.loss_kw_per_k?.[i],3),fmt(Number.isFinite(p.heat_shares?.[i])?100*p.heat_shares[i]:null,1,"%")]));
  put("zoneMatchedStamp",latest.slot_utc?"Wspólny kwadrans: "+date(latest.slot_utc)+" · "+(r.accepted?"model zaakceptowany":"kandydat niezaakceptowany — diagnostyka"):"Brak porównania w tym samym kwadransie.");
  tableRows("zoneMatchedRows",keys.map((k,i)=>{const a=latest.actual_c?.[i],m=latest.model_c?.[i];return [names[i],fmt(a,2),fmt(m,2),fmt(Number.isFinite(a)&&Number.isFinite(m)?a-m:null,2)]}));
  renderFireSignature(zoneReport.fireplace_detection);
  const c=r.fireplace_comparison||{};
  put("zoneEvent",({POSSIBLE_LOCAL_HEAT_GAIN:"Możliwy lokalny zysk ciepła",POSSIBLE_LOCAL_HEAT_LOSS:"Możliwa lokalna strata ciepła",UNCLASSIFIED:"Brak rozpoznanego zdarzenia"})[latest.day_event_hint]||"—");
  put("zoneFireComparison","Błąd uczący bez / z harmonogramem kominka: "+fmt(c.false?.training_rmse_c_per_h,3)+" / "+fmt(c.true?.training_rmse_c_per_h,3)+" °C/h. Parametry kandydata, nie pomiary.");
  put("zoneQualification",zoneReport.garage_from_utc?"Garaż kwalifikowany od "+date(zoneReport.garage_from_utc)+" · aktualne okno kwalifikacji do "+date(zoneReport.qualification_end_utc)+". Wejścia z ostatniego przebiegu: "+date(r.finished_at_utc)+".":"Brak aktualnego okna kwalifikacji.");
  const days=zoneReport.daily_complete_temperatures||{};
  tableRows("zoneDayRows",[...new Set([...Object.keys(days),...Object.keys(r.daily_local||{})])].sort().reverse().map(d=>[d,fmt(days[d],0),fmt(r.daily_local?.[d]?.all_inputs,0)]));
}
function renderFireSignature(d){
  const last=d?.latest||{};
  const states={LOCAL_HEATING:"Prawdopodobny lokalny zysk ciepła (kominek?)",RETAINED_HEAT:"Utrzymane lokalne ciepło — możliwy kominek lub stygnięcie",LOCAL_COOLING:"Lokalne chłodzenie — możliwe wietrzenie",MIXED_HEATING:"Niejednoznaczne — ogrzewają się także pokoje",NO_LOCAL_SIGNAL:"Brak wyraźnej lokalnej zmiany",INSUFFICIENT_DATA:"Brak ciągłej historii 5 czujników"};
  put("fireSignatureState",(states[last.state]||"Brak dostępnej analizy")+(last.slot_start_utc?" · kwadrans "+date(last.slot_start_utc):""));
  put("fireGap",fmt(last.delta_c,2,"°C"));
  put("fireChanges",fmt(last.day_change_1h_c,2)+" / "+fmt(last.rooms_change_1h_c,2,"°C"));
  put("fireRelative",fmt(last.relative_change_1h_c,2,"°C"));
  put("fireCoverage",d?fmt(d.complete_quarters,0)+" / 192":"—");
  tableRows("fireEventRows",(d?.points||[]).filter(r=>["LOCAL_HEATING","LOCAL_COOLING","RETAINED_HEAT","MIXED_HEATING"].includes(r.state)).slice(-24).reverse().map(r=>[date(r.slot_start_utc),fmt(r.delta_c,2),fmt(r.relative_change_1h_c,2),states[r.state]]));
}
function renderHouseLive(data){zoneLive=data||{};renderZones();}
function renderReferencePreview(ref){
  const p=ref?.preview||{},latest=p.state==="AVAILABLE"?p.latest:null;
  referenceChartRows=p.state==="AVAILABLE"&&Array.isArray(p.points)?p.points:[];

  const labels={AVAILABLE:"Porównanie ostatnich zgodnych kwadransów",INSUFFICIENT_PREVIEW_HISTORY:"Oczekiwanie na ciągłe wejścia i rozgrzanie modelu (12 h)",UNAVAILABLE:"Podgląd niedostępny",UNSTABLE_PREVIEW:"Symulacja niestabilna"};
  const text=ref?.state==="DISABLED"?"Model wyłączony":ref?.state==="STALE"?"Kontrola nieświeża":ref?.state==="UNAVAILABLE"?"Odczyt niedostępny":labels[p.state]||"Oczekiwanie na nowe dane";
  put("refV2PreviewStatus",text+(p.checked_at_utc?" · kontrola "+date(p.checked_at_utc):""));
  for(const [id,z] of [["Home","home"],["Garage","garage"]]){
    put("ref"+id+"Actual",fmt(latest?.[z+"_actual_c"],2,"°C"));put("ref"+id+"Model",fmt(latest?.[z+"_model_c"],2,"°C"));
    const d=latest?.[z+"_delta_c"],el=$("ref"+id+"Delta");put("ref"+id+"Delta",Number.isFinite(d)?(d>0?"+":"")+fmt(d,2,"°C"):"—");
    if(el){el.classList.toggle("positive",Number.isFinite(d)&&d>0);el.classList.toggle("negative",Number.isFinite(d)&&d<0);}
  }
  put("refLink",fmt(ref?.reference_parameters?.exchange_kw_k==null?null:ref.reference_parameters.exchange_kw_k*1000,0,"W/K"));
  put("refV2LatestContext",latest?"Kwadrans porównania: "+date(p.last_slot_utc)+" · początek: "+date(p.first_slot_utc)+" · "+fmt(p.duration_hours,2,"h")+" · ogród "+fmt(latest.outdoor_c,1,"°C")+". Dane satelitarne mają opóźnienie co najmniej 3 h.":"Brak wspólnego kwadransa porównania. Dane satelitarne mają opóźnienie co najmniej 3 h.");
  tableRows("refPreviewRows",referenceChartRows.slice(-12).reverse().map(r=>[date(r.slot_start_utc),fmt(r.home_actual_c,2)+" / "+fmt(r.home_model_c,2),fmt(r.home_delta_c,2),fmt(r.garage_actual_c,2)+" / "+fmt(r.garage_model_c,2),fmt(r.garage_delta_c,2)]));
}
function draw(){drawOperationChart(operationChartRows(history,operationHistory));
  plot("temperatureChart",temperatureHistory(history),[{key:"room_c",color:"--teal"},{key:"supply_c",color:"--blue"},{key:"outdoor_c",color:"--amber"}],"hour_start_utc");
  if(!$("forecast")?.classList.contains("hidden"))drawComparison();drawReference()}
function clearData(){zoneReport={};renderCollectors(null);history=[];operationHistory=[];shadowForecast=[];previewRows=[];renderForecastBatch(null,true);renderShadowForecast(null);renderCoreForecast(null);renderDailyBalance(null);renderExecution(null);renderInstantPower(null,true);renderHouseLive(null);window.hpShowTemperatures?.(null);put("operationPowerStatus","Historia niedostępna");draw();put("historyEmpty","Brak dostępnej historii.")}
// Installation-specific entity mappings remain in local HA options, not in this UI.
function renderAnalysis(a){
  const n=$("settlementAnalysisState"),states={DISABLED:"Wyłączony — włącz kolektor rozliczeń shadow",WAITING:"Oczekiwanie na pierwszy raport",PARTIAL:"Raport częściowy — wyłącznie dostępne kwadranse",COMPLETE:"Pełne pokrycie okna",NO_DATA:"Brak rozliczonych kwadransów",UNAVAILABLE:"Raport niedostępny",RETRYING:"Ponawianie odczytu",STALE:"Raport nieaktualny"};
  n.className="notice "+(a.state==="COMPLETE"?"ok":["PARTIAL","NO_DATA","UNAVAILABLE","RETRYING","STALE"].includes(a.state)?"warn":"");
  n.textContent=(states[a.state]||"Oczekiwanie")+(a.reason?" · "+a.reason:"");
  const pair=(x,y,n=3)=>fmt(x,n)+" / "+fmt(y,n);
  const cov=d=>d.expected_slots==null?"—":pair(d.accepted_slots,d.expected_slots,0);
  put("analysisCoverage",cov(a));
  put("analysisCoveragePct",fmt(a.coverage_pct,1,"%"));
  put("analysisCosts",pair(a.observed_net_pln,a.planned_net_pln,3));
  put("analysisQuality",fmt(a.live_slots,0)+" LIVE · "+fmt(a.recovered_slots,0)+" RECOVERED · "+fmt(a.recovered_minutes,0)+" min");
  put("analysisRecoveredCosts",fmt(a.recovered_purchase_pln,4)+" / "+fmt(a.recovered_export_revenue_pln,4)+" / "+fmt(a.recovered_net_pln,4));
  put("analysisRecoveryLatency",fmt(a.recovered_latency_mean_seconds,0,"s")+" / "+fmt(a.recovered_latency_max_seconds,0,"s")+" · n="+fmt(a.recovered_latency_samples,0));
  put("analysisDelta",fmt(a.net_delta_pln,3));
  put("analysisHP",fmt(a.conditioning_actual_kwh,2));
  put("analysisPeriod",a.window_start_utc?date(a.window_start_utc)+" – "+date(a.window_end_utc)+" · raport "+date(a.checked_at_utc)+" · "+fmt(a.elapsed_ms,0,"ms"):"—");
  put("analysisImportDelta",fmt(a.import_delta_pln,3));put("analysisExportEffect",fmt(a.export_effect_pln,3));
  put("analysisImport",pair(a.observed_import_kwh,a.planned_import_kwh));
  put("analysisExport",pair(a.observed_export_kwh,a.planned_export_kwh));
  put("analysisSoc",pair(a.soc_end_mae_pct,a.soc_end_bias_pct,2));
  put("analysisManual",pair(a.manual_slots,a.changed_effective_slots,0));
  put("analysisConditioningPair",pair(a.conditioning_actual_kwh,a.conditioning_forecast_kwh));
  put("analysisConditioningError",pair(a.conditioning_error?.mae_kwh,a.conditioning_error?.bias_kwh));
  put("analysisConditioningWape",fmt(a.conditioning_error?.wape_pct,1));
  put("analysisDhw",fmt(a.dhw_actual_kwh,3));put("analysisPvPair",pair(a.pv_actual_kwh,a.pv_forecast_kwh));
  put("analysisPvError",pair(a.pv_error?.mae_kwh,a.pv_error?.bias_kwh));
  const group=g=>g?fmt(g.accepted_slots,0)+" / "+fmt(g.net_delta_pln,3):"—";
  put("analysisAutoGroup",group(a.groups?.auto_origin_only));
  put("analysisManualGroup",group(a.groups?.any_manual_origin));
  function rows(id,data){
    const body=$(id);body.replaceChildren();
    for(const cells of data){
      const tr=document.createElement("tr");for(const value of cells){const td=document.createElement("td");td.textContent=value;tr.appendChild(td)}body.appendChild(tr);
    }
  }
  rows("analysisDays",[...(a.days||[])].sort((a,b)=>b.local_day.localeCompare(a.local_day)).map(d=>[d.local_day+(d.partial_local_day?" *":""),cov(d)+(d.recovered_slots?" · R: "+d.recovered_slots:""),fmt(d.observed_net_pln,3),fmt(d.planned_net_pln,3),fmt(d.net_delta_pln,3),pair(d.conditioning_actual_kwh,d.conditioning_forecast_kwh),fmt(d.dhw_actual_kwh,3),pair(d.observed_import_kwh,d.planned_import_kwh),pair(d.observed_export_kwh,d.planned_export_kwh),fmt(d.missing_slots,0)]));
  rows("analysisProcesses",Object.entries(a.ppd_processes||{}).map(([name,d])=>[name,fmt(d.manual_observations,0),fmt(d.effective_changes,0),fmt(d.unknown_observations,0),fmt(d.off_running_observations,0)]));
}
Object.assign(labels,{HOLDOUT_REJECTED:"Walidacja odrzucona",INSUFFICIENT_HOLDOUT:"Za mało bloków walidacyjnych",UNIDENTIFIABLE_PARAMETERS:"Nieidentyfikowalne parametry",UNSTABLE_HOLDOUT:"Niestabilna walidacja",CALIBRATION_DISABLED:"Kalibracja wyłączona",CALIBRATING:"Trwa kalibracja",STALE:"Dane nieświeże",SQL_CONFIGURATION:"Konfiguracja SQL",SQL_LOCK_WAIT:"Oczekiwanie na blokadę SQL",SQL_TIMEOUT:"Limit czasu SQL",SQL_CONNECTION_INTERRUPTED:"Przerwane połączenie SQL",SQL_SCHEMA_OR_PERMISSION:"Schemat lub uprawnienia SQL",SQL_UNCLASSIFIED:"Przyczyna niepotwierdzona",LOCAL_SPOOL:"Kolejka lokalna",TRANSIENT:"Przejściowy — ponawianie",PERSISTENT:"Utrzymujący się / wymagający interwencji",UNCONFIRMED:"Niepotwierdzony — ponawianie"});
function renderStatus(s){
  if(s.timezone)uiTimezone=s.timezone;
  zoneReport=s?.multizone||{};renderZones();
  put("version","v"+s.version);connected=s.database==="CONNECTED";const n=$("notice");n.className="notice "+(connected?"ok":"warn");
  const outbox=s.outbox||{},pending=outbox.pending_samples;
  n.textContent=connected?"Baza połączona · "+label(s.collector)+" · brak sterowania":label(s.database)+" · "+label(s.collector);
  if(typeof pending==="number"&&pending>0){n.className="notice warn";n.textContent+=" · W kolejce do MariaDB: "+pending;}
  if(["ERROR","FULL"].includes(outbox.status)||s.collector==="SPOOL_ERROR"||s.writer_error_code){n.className="notice warn";n.textContent+=" · "+(s.writer_error_code||label(outbox.status));}
  put("outboxState",label(outbox.status));put("outboxPending",fmt(pending,0));
  put("outboxOldest",date(outbox.oldest_pending_utc));put("outboxCapacity",fmt(outbox.capacity_minutes,0));
  put("writerState",s.writer==="IDLE"?"Oczekiwanie":label(s.writer));put("writerError",s.writer_error_code||"Brak");
  put("writerFaultKind",s.writer_fault_kind?label(s.writer_fault_kind):"Brak");
  put("writerFaultStatus",s.writer_fault_status?label(s.writer_fault_status):"Brak");
  put("writerFailureAge",s.writer_failure_since_utc?fmt(s.writer_failure_seconds,0)+" s":"—");
  put("captureTime",date(s.last_success_utc));put("writeTime",date(s.last_written_utc));
  const c=s.continuity||{},cs=s.continuity_status||"WAITING",alarm=$("continuityAlarm");
  const waiting=["WAITING","STARTING"].includes(cs),g=s.gap_coverage||{};
  const gapCovered=cs==="GAPS"&&g.status==="COVERED"&&g.affected>0&&g.missing===0&&g.pending===0;
  const collecting=s.collector==="COLLECTING";
  if(["READ_ERROR","HA_RETRYING","MISSED_DEADLINE","NO_VALID_NUMERIC","ERROR"].includes(s.collector))n.className="notice warn";
  alarm.className="notice "+(cs==="OK"?"ok":waiting||gapCovered?"":"warn");
  const continuityLabel=cs==="GAPS"?"Luki zapisu minutowego: "+fmt(c.missing_minutes,0)+" / "+fmt(c.expected_minutes,0)+" · brak mocy CO: "+fmt(c.invalid_co_minutes,0):label(cs);
  alarm.textContent=continuityLabel+(gapCovered?" · agregaty HP dla dotkniętych kwadransów kompletne":"")+(pending>0?" · "+pending+" próbek oczekuje na zapis":"");
  if(!waiting&&cs!=="OK"){
    if(!gapCovered||!collecting)n.className="notice warn";
    n.textContent+=" · "+(gapCovered&&collecting?"Historyczna luka minutowa; agregaty HP kompletne":continuityLabel);
  }
  const gapMsg=cs==="OK"?"Brak luki minutowej do kwalifikacji": cs!=="GAPS"?"Brak bieżącej kwalifikacji luk":
    gapCovered?"Agregaty HP kompletne (brakujących minut nie odtworzono)":
    g.status==="PENDING"?"Oczekiwanie na zamknięcie kwadransa / statystyki Recorder":
    g.status==="MISSING"?"Brakuje agregatów HP do historii": "Brak potwierdzenia pokrycia agregatów";
  put("gapCoverage",gapMsg);put("gapAffected",fmt(g.affected,0));put("gapRecovered",fmt(g.recovered,0));
  put("gapMissing",fmt(g.missing,0));put("gapPending",fmt(g.pending,0));
  put("haReadRetries",fmt(s.ha_read_retries,0));put("haReadDetail",s.ha_read_detail?label(s.ha_read_detail):"Brak");
  const fault=s.last_ha_read_fault;
  put("lastHaReadFault",fault?label(fault.code)+" · "+date(fault.minute_utc)+" · próba "+fault.attempt:"Brak");
  put("channelReadRetries",fmt(s.channel_read_retries,0));
  const ch=s.last_channel_read_incident;
  const channelResult={RECOVERED:"Odzyskano w minucie",UNRESOLVED:"Brak prawidłowej wartości",MODE_UNCERTAIN:"Niepewny tryb pracy"};
  put("lastChannelReadIncident",ch?date(ch.minute_utc)+" · "+fmt(ch.attempts,0)+" prób · "+Object.values(ch.channels||{}).map(v=>v.entity_id+" · "+v.reason+" · "+(channelResult[v.result]||v.result)).join("; "):"Brak");
  put("recentRecoveryState",s.recent_recovery==="IDLE"?"Brak nowych luk":label(s.recent_recovery));
  put("recentRecoveryChecked",date(s.recent_recovery_checked_utc));
  put("recentRecoveryPending",fmt(s.recent_recovery_pending,0));
  put("recentRecoveryError",s.recent_recovery_error_code||"Brak");
  put("continuityWritten",typeof c.written_minutes==="number"?c.written_minutes+" / "+c.expected_minutes:"—");
  put("continuityMissing",fmt(c.missing_minutes,0));put("continuityInvalid",fmt(c.invalid_co_minutes,0));
  put("continuityLatest",date(c.latest_minute_utc));put("continuityChecked",date(s.continuity_checked_utc));
  put("recoveryState",s.recovery==="IDLE"?"Brak nowych luk":label(s.recovery));put("recoveryChecked",date(s.recovery_checked_utc));put("recoveryLookback",fmt(s.recovery_lookback_hours,0));
  put("recoveryQuarters",fmt(s.recovery_imported?.quarters,0));put("recoveryHours",fmt(s.recovery_imported?.hours,0));
  put("recoveryPending",fmt(s.recovery_windows_pending,0));put("recoveryMissing",fmt(s.recovery_unrecoverable,0));
  put("recoveryError",s.recovery_error_code||"Brak");
  put("collectorMissed",fmt(s.missed_minutes,0));put("researchStatus",s.research==="IDLE"?"Oczekiwanie":label(s.research));
  put("researchError",s.research_error_code||"Brak");
  put("db",label(s.database));put("collector",label(s.collector));put("errorCode",s.last_error_code||"Brak");put("pollTime",date(s.last_poll_utc));
  const d=s.data||{},sample=d.latest_sample||{},q=d.latest_slot||{},day=d.today||{},cov=d.coverage_40d||{},run=d.latest_run||{},metrics=run.metrics||{},model=d.latest_model||{};
  put("bridgedQuarters",fmt(d.flag_bridged_quarters_40d,0));
  const rc=d.room_coverage||{},rcAlarm=$("roomCoverageAlarm");
  const covered=typeof rc.available_quarters==="number"&&typeof rc.expected_quarters==="number";
  rcAlarm.className="notice "+(!covered?"":rc.missing_quarters===0&&rc.schema_available?"ok":"warn");
  rcAlarm.textContent=!covered?"Brak kontroli historii":!rc.schema_available?"Brak tabeli lub uprawnień odzysku salonu":rc.missing_quarters===0?"Historia temperatury kompletna":"Nie wszystkie kwadranse mają potwierdzoną temperaturę";
  put("roomCoverage",covered?rc.available_quarters+" / "+rc.expected_quarters:"—");
  put("roomCoverageLive",fmt(rc.live_quarters,0));put("roomCoverageRecorder",fmt(rc.recorder_quarters,0));
  put("roomCoverageHeld",fmt(rc.held_quarters,0));put("roomCoverageShared",fmt(rc.shared_quarters,0));put("outdoorCoverageShared",fmt(rc.shared_outdoor_quarters,0));put("sharedTemperatureStatus",label(rc.shared_status));put("roomCoverageMissing",fmt(rc.missing_quarters,0));put("roomCoverageWindow",rc.start_utc&&rc.end_utc?date(rc.start_utc)+" – "+date(rc.end_utc):"—");
  put("roomRecoveryState",s.room_recovery==="IDLE"?"Brak nowych luk":label(s.room_recovery));
  put("roomRecoveryQuarters",fmt(s.room_recovery_imported?.quarters,0));put("roomRecoveryHours",fmt(s.room_recovery_imported?.hours,0));
  put("roomRecoveryChecked",date(s.room_recovery_checked_utc));put("roomRecoveryError",s.room_recovery_error_code||"Brak");
  put("roomRecoveryMissing",fmt(s.room_recovery_unrecoverable,0));put("roomRecoveryPending",fmt(s.room_recovery_pending,0));
  const deferred=sample.quality?.deferred_channels||[];
  put("outdoor",fmt(deferred.includes("outdoor")?null:sample.outdoor,1));
  // A held valid HA room state can be learning input without a new Zigbee report.
  const room=sample.quality?.room_report;
  const validRoom=room&&typeof room.value_c==="number"&&Number.isFinite(room.value_c)&&
    typeof room.age_seconds==="number"&&Number.isFinite(room.age_seconds)&&room.age_seconds>=0&&
    typeof room.reported_at_utc==="string"&&Number.isFinite(Date.parse(room.reported_at_utc));
  const expired=Boolean(validRoom&&(!room.fresh_for_learning||sample.room==null));
  const held=Boolean(validRoom&&!expired&&room.age_seconds>=60);
  put("room",fmt(deferred.includes("room")?null:validRoom?room.value_c:sample.room,1));
  const roomStatus=$("roomStatus");
  roomStatus.classList.toggle("stale",expired);
  put("roomStatus",deferred.includes("room")?"Wspólny zapis — zobacz panel temperatur":validRoom?(expired?"Ostatni znany · ":held?"Stan utrzymany · ":"Raport · ")+date(room.reported_at_utc)+
    ((expired||held)?" · "+Math.floor(room.age_seconds/60)+" min temu":"")+
    (expired?" · nie do uczenia":""):sample.room==null?"Brak odczytu":"Pomiar");

  put("water",fmt(sample.outlet,1)+" / "+fmt(sample.inlet,1)+" °C");put("freq",fmt(sample.freq,0,"Hz"));put("flow",fmt(sample.flow,1,"l/min"));put("lastSample",date(sample.captured_at_utc));
  put("seedQuarters",fmt(d.seed_history?.quarters,0));put("seedHours",fmt(d.seed_history?.hours,0));
  put("learningStatus",label(run.status||s.learning));put("lastRun",date(run.finished_at_utc));put("trainingSlots",fmt(run.training_slots,0));put("hybridStatus",label(run.hybrid_status));put("acceptedModel",date(model.created_at_utc));
  put("copCoverage",fmt(typeof metrics.coverage==="number"?metrics.coverage*100:null,1,"%"));put("copPoints",fmt(metrics.common_test_points,0));
  for(const [id,key] of [["copHybrid","hybrid"],["copRef","reference"],["copEmpirical","empirical"]])put(id,fmt(typeof metrics[key]?.mae_kw==="number"?metrics[key].mae_kw*1000:null,1,"W"));
  put("roomRmse",fmt(run.house_pilot?.room_rmse_c,3,"°C"));
  const th=s.thermal_calibration||{},tr=th.latest||{},ta=th.accepted||{},tp=ta.parameters||{};
  const thermalLabels={STALE:"Kontrola nieświeża",DISABLED:"Wyłączona",LOCATION_NOT_ENABLED:"Włącz archiwum pogody z właściwą lokalizacją",UNAVAILABLE:"Brak dostępu do danych / schematu",WAITING:"Oczekiwanie",MISSING_RADIATION:"Brak promieniowania",INSUFFICIENT_HISTORY:"Za krótka historia",INSUFFICIENT_VALID_HISTORY:"Za mało poprawnych par",UNIDENTIFIABLE_PARAMETERS:"Nieidentyfikowalne parametry",INSUFFICIENT_HOLDOUT:"Za mało pełnych bloków walidacji",UNSTABLE_HOLDOUT:"Niestabilna symulacja",HOLDOUT_REJECTED:"Walidacja odrzucona",RESEARCH_ACCEPTED:"Zaakceptowana badawczo"};
  const fitReasons={NO_FEATURE_VARIATION:"Brak zmienności wejść",RANK_OR_CONDITION:"Zależne wejścia / złe uwarunkowanie",NONPOSITIVE_CAPACITY:"Niedodatnia pojemność",NO_FEASIBLE_PHYSICAL_FIT:"Brak dopasowania w granicach fizycznych",NONPHYSICAL_COEFFICIENT:"Niefizyczny współczynnik",NONPOSITIVE_EXCHANGE_SCALE:"Niedodatnia skala wymiany",COMMON_PAIRS_INSUFFICIENT:"Za mało wspólnych par"};
  const fitText=r=>Object.entries(r?.fit_diagnostics||{}).map(([k,n])=>(fitReasons[k]||(k.startsWith("OUT_OF_BOUNDS_")?"Poza zakresem: "+k.slice(14).toLowerCase():k))+" ("+n+")").join(" · ")||"—";
  put("thermalFitDiagnostics",fitText(tr));
  const fitDetailText=d=>{
    const f=d.fit_details||{}, bounds=Object.entries(f.bound_violations||{}).map(([k,v])=>k+": "+v.direction+" o "+fmt(v.distance_outside,4)+" (granice "+fmt(v.minimum,3)+"–"+fmt(v.maximum,3)+")");
    return [fitText(d), f.fit_method==="PHYSICAL_CONSTRAINED_LS"?"Regresja ograniczona; RMSE uczące "+fmt(f.unconstrained_training_rmse_c_per_h,4)+" → "+fmt(f.constrained_training_rmse_c_per_h,4)+" °C/h":"", f.rank==null?"":"rząd "+f.rank+"/"+f.feature_count+" · uwarunkowanie "+fmt(f.condition_number,1),
      d.missing_training_pairs?"Brakuje "+d.missing_training_pairs+" par":"",...(bounds.length?["Naruszenia pierwotnej regresji: "+bounds.join(", ")]:[])].filter(v=>v&&v!=="—").join(" · ")||"—";
  };
  const delayRows=$("thermalDelayRows");
  if(delayRows){
    delayRows.replaceChildren();
    const states={INSUFFICIENT_VALID_HISTORY:"Za mało par",COMMON_PAIRS_INSUFFICIENT:"Za mało wspólnych par",UNIDENTIFIABLE_PARAMETERS:"Parametry odrzucone",FIT_VALID:"Dopasowanie fizyczne",SELECTED_TRAINING_ONLY:"Wybrany na próbie uczącej"};
    const entries=Array.isArray(tr.floor_delay_diagnostics)?tr.floor_delay_diagnostics:[];
    for(const d of entries){
      const row=document.createElement("tr");
      for(const value of [fmt(d.floor_delay_h,1),fmt(d.warmup_quarters,0),fmt(d.training_pairs,0)+" / "+fmt(tr.thresholds?.training_pairs,0),fmt(d.common_training_pairs,0),states[d.state]||"—",fitDetailText(d)]){
        const cell=document.createElement("td");cell.textContent=value;row.append(cell);
      }delayRows.append(row);
    }
    if(!entries.length){const row=document.createElement("tr"),cell=document.createElement("td");cell.colSpan=6;cell.textContent="Oczekiwanie na próbę pełnej siatki opóźnień.";row.append(cell);delayRows.append(row);}
  }
  put("thermalLast",date(tr.finished_at_utc));put("thermalResult",thermalLabels[tr.status||th.state]||"—");
  put("thermalSource",th.source?"Open-Meteo · satelita (W/m²)":"—");
  put("thermalCoverage",th.expected_quarters==null?"—":fmt(th.radiation_quarters,0)+" / "+fmt(th.expected_quarters,0));
  put("thermalTrain",fmt(tr.training_pairs,0));put("thermalInput",fmt(tr.heat_input_quarters,0));put("thermalMinute",fmt(tr.minute_circuit_quarters,0));
  put("thermalError",th.error_code||th.archive_error||(th.state==="IDLE"?"Brak":"—"));put("thermalAccepted",date(ta.finished_at_utc));
  for(const [id,key,digits,unit] of [["thermalLoss","loss_kw_k",3,"kW/K"],["thermalCapacity","room_capacity_kwh_k",2,"kWh/K"],["thermalDelay","floor_delay_h",1,"h"],["thermalWind","wind_loss_kw_k_per_kmh",4,"kW/K/(km/h)"],["thermalSolar","solar_gain_kw_per_kwm2",2,"kW/(kW/m²)"],["thermalGain","internal_gain_kw",2,"kW"]])put(id,fmt(tp[key],digits,unit));
  const fp=th.fireplace||tr.fireplace,fb=tr.outside_fireplace_schedule_balance,fc=tr.fireplace_comparison;
  put("thermalFireplace",fp?fp.start_local+"–"+fp.end_local+" ("+fp.timezone+"), wygaszanie τ "+fmt(fp.tail_time_constant_h,0,"h")+", do "+fmt(fp.tail_cutoff_h,0,"h")+"; niepotwierdzony":"Wyłączony / brak danych");
  put("thermalFireplaceGain",fmt(tp.fireplace_gain_kw,2,"kW"));
  put("thermalFireplaceBalance",fb?fmt(fb.blocks,0)+" bloków "+fmt(fb.window_h,0,"h")+"; mediana "+fmt(fb.apparent_w_per_k_median,0,"W/K")+" (nie pomiar strat)":"—");
  put("thermalFireplaceComparison",fp?(fc?.status==="SAME_COHORT_FIXED_FLOOR_DELAY"?"RMSE modelu bez kominka (te same dane i opóźnienie): "+[6,12,24].map(h=>h+" h: "+fmt(fc.validation?.[h]?.rmse_c,3,"°C")).join(" · "):fc?.status==="UNIDENTIFIABLE_BASELINE"?"Model bez kominka nieidentyfikowalny na tej samej próbie.":"Porównanie z modelem bez kominka oczekuje na poprawne dopasowanie."):"");
  for(const h of [6,12,24]){const v=tr.validation?.[h]||{};for(const [id,key,digits] of [["thermalBlocks","blocks",0],["thermalRmse","rmse_c",3],["thermalBase","persistence_rmse_c",3],["thermalMax","max_abs_c",3],["thermalEnd","terminal_mae_c",3]])put(id+h,fmt(v[key],digits));}
  const gt=s.garage_thermal||{},gr=gt.latest||{},ga=gt.accepted||{},gp=ga.parameters||{},gv=gt.latest_values||{};
  const garageLabels={...thermalLabels,COLLECTING:"Zbieranie danych",IDLE:"Zbieranie i kalibracja",CALIBRATION_UNAVAILABLE:"Archiwum działa; kalibracja niedostępna"};
  put("garageModelState",garageLabels[gr.status||gt.state]||"—");
  put("garageFitDiagnostics",fitText(gr));
  put("garageFrom",date(gt.garage_from_utc));
  put("garageTemperature",gv.temperature?fmt(gv.temperature.value,2,"°C")+" · "+date(gv.temperature.slot_start_utc):"—");
  put("garageHumidity",gv.humidity?fmt(gv.humidity.value,2,"%")+" · "+date(gv.humidity.slot_start_utc):"—");
  put("garageCoverage",gt.expected_quarters==null?"—":fmt(gt.temperature_quarters,0)+" / "+fmt(gt.humidity_quarters,0)+" z "+fmt(gt.expected_quarters,0));
  put("garageTraining",gr.training_pairs==null?"—":fmt(gr.training_pairs,0)+" / "+fmt(gr.thresholds?.training_pairs,0));
  put("garageAccepted",date(ga.finished_at_utc));
  put("garageLoss",fmt(gp.home_loss_kw_k,3,"kW/K")+" / "+fmt(gp.garage_loss_kw_k,3,"kW/K"));
  put("garageCapacity",fmt(gp.home_capacity_kwh_k,2,"kWh/K")+" / "+fmt(gp.garage_capacity_kwh_k,2,"kWh/K"));
  put("garageExchange",fmt(gp.exchange_kw_k,3,"kW/K"));
  put("garageHeatShare",gp.garage_heat_fraction==null?"—":fmt(100*gp.garage_heat_fraction,1,"%"));
  put("garageFireplace",fmt(gp.fireplace_gain_kw,2,"kW"));
  for(const h of [6,12,24]){const v=gr.validation?.[h]||{};put("garageBlocks"+h,fmt(v.blocks,0));put("garageHomeRmse"+h,fmt(v.home?.rmse_c,3)+" / "+fmt(v.home?.persistence_rmse_c,3));put("garageRmse"+h,fmt(v.garage?.rmse_c,3)+" / "+fmt(v.garage?.persistence_rmse_c,3));}

  const ref=s.thermal_reference_v2||{},rr=ref.latest||{},rp=ref.reference_parameters||{};
  renderReferencePreview(ref);
  const refLabels={WAITING:"Oczekiwanie na nowe dane",DISABLED:"Wyłączony",STALE:"Kontrola nieświeża",UNAVAILABLE:"Dane niedostępne",IDLE:"Ocena badawcza",INSUFFICIENT_REFERENCE_HISTORY:"Ocena wstępna — za mało danych",REFERENCE_UNSTABLE:"Niestabilna symulacja",REFERENCE_THRESHOLDS_MET:"Spełnia progi badawcze (bez akceptacji)",REFERENCE_THRESHOLDS_NOT_MET:"Nie spełnia progów badawczych"};
  put("refV2State",refLabels[rr.status||ref.state]||"—");put("refV2Last",date(rr.finished_at_utc));
  put("refV2Window",date(rr.window_start_utc||ref.reference_from_utc)+" / "+date(rr.window_end_utc));
  put("refV2Pairs",fmt(rr.evaluation_pairs,0)+" / "+fmt(ref.thresholds?.evaluation_pairs,0));
  const refPair=(a,b,n,u)=>fmt(a,n)+" / "+fmt(b,n,u);
  put("refV2Loss",refPair(rp.home_loss_kw_k==null?null:rp.home_loss_kw_k*1000,rp.garage_loss_kw_k==null?null:rp.garage_loss_kw_k*1000,0,"W/K"));
  put("refV2Capacity",refPair(rp.home_capacity_kwh_k,rp.garage_capacity_kwh_k,2,"kWh/K"));
  put("refV2Exchange",fmt(rp.exchange_kw_k,3,"kW/K"));put("refV2Delay",fmt(rp.floor_delay_h,1,"h"));
  put("refV2Share",fmt(rp.garage_heat_fraction==null?null:100*rp.garage_heat_fraction,0,"%"));
  put("refV2Fireplace",fmt(rp.fireplace_gain_kw,1,"kW"));
  put("refV2Wind",refPair(rp.home_wind_kw_k_per_kmh,rp.garage_wind_kw_k_per_kmh,4,"kW/K/(km/h)"));
  put("refV2Solar",refPair(rp.home_solar_kw_per_kwm2,rp.garage_solar_kw_per_kwm2,2,"kW/(kW/m²)"));
  put("refV2Gain",refPair(rp.home_internal_gain_kw,rp.garage_internal_gain_kw,2,"kW"));
  for(const h of [6,12,24]){const v=rr.validation?.[h]||{};put("refV2Blocks"+h,fmt(v.blocks,0));
    for(const [id,key] of [["refV2Rmse","rmse_c"],["refV2Base","persistence_rmse_c"],["refV2Max","max_abs_c"]])put(id+h,refPair(v.home?.[key],v.garage?.[key],3,"°C"));}

  put("core",label(d.core_calendar));put("qTotal",fmt(cov.n,0));put("qFull",fmt(Number.isFinite(cov.full_slots)?cov.full_slots:Number(cov.full_slots??NaN),0));put("qLinked",fmt(Number.isFinite(cov.linked_slots)?cov.linked_slots:Number(cov.linked_slots??NaN),0));put("presentCount",sample.numeric_present!==undefined?sample.numeric_present+" / "+(sample.quality?.numeric_expected??14)+" poprawnych pól liczbowych":"Brak próbki");
  const list=$("issues");list.replaceChildren();const problems=Object.entries(sample.quality?.issues||{});
  if(!problems.length){const li=document.createElement("li");li.textContent=sample.numeric_present===undefined?"Brak danych":"Brak zgłoszonych problemów w ostatnim odczycie";list.append(li)}
  for(const [k,v] of problems){const li=document.createElement("li");li.textContent=k+": "+v;list.append(li)}
  
  const iq=s.forecast_input_quality||{},src=iq.paired_by_source||{};
  put("inputPairs",iq.paired_slots==null?"—":fmt(iq.paired_slots,0)+" / "+fmt(iq.expected_slots,0));
  put("inputContext",iq.a?.context_paired_slots==null?"—":fmt(iq.a.context_paired_slots,0)+" / 96");
  const gapText=g=>!Array.isArray(g)?"—":!g.length?"Brak":g.map(x=>date(x.slot_start_utc)+" · "+x.reasons.join(", ")).join(" | ");
  put("inputContextGaps",gapText(iq.a?.context_gaps));
  const retry=s.forecast_context_retry||{};
  put("forecastContextRetry",["WAITING_CONTEXT","WAITING_SHARED_CONTEXT"].includes(retry.state)?(retry.state==="WAITING_SHARED_CONTEXT"?"Core: ":"")+fmt(retry.paired_slots,0)+" / 96 · "+gapText(retry.gaps):retry.state==="ISSUED"?date(retry.origin_utc)+" · "+(retry.trigger==="SHARED_CONTEXT_READY"?"dane Core gotowe":retry.trigger==="CONTEXT_READY"?"kontekst uzupełniony":"harmonogram / odzysk"):retry.state==="READY"?"Gotowy do ponowienia":"—");
  put("inputZeros",fmt(iq.zero_co_slots,0));
  put("inputRecorder",iq.paired_slots==null?"—":fmt((src.HA_RECORDER_5MIN||0)+(src.HA_RECORDER_5MIN_FLAG_BRIDGED||0),0));
  const w=s.weather_shadow||{},latest=w.latest||{},wn=$("weatherNotice");
  const weatherLabels={IDLE:"Archiwum aktualne",FETCHING:"Pobieranie",RETRYING:"Ponawianie",DISABLED:"Wyłączone",STALE:"Archiwum nieświeże",WAITING:"Oczekiwanie"};
  wn.className="notice "+(w.state==="IDLE"?"ok":["RETRYING","STALE"].includes(w.state)?"warn":"");
  wn.textContent=weatherLabels[w.state]||"Oczekiwanie";
  put("weatherProvider",w.provider&&w.model?w.provider+" / "+w.model:"—");
  put("weatherCount",fmt(w.snapshots,0));put("weatherReceived",date(latest.received_at_utc));
  put("weatherValid",date(latest.valid_to_utc));put("weatherNext",date(w.next_attempt_utc));
  put("weatherError",w.error_code||(w.state==="IDLE"?"Brak":"—"));
  const sh=s.model_shadow||{},sm=sh.metrics||{},sl=sh.latest||{},ab=sm.horizons?.all?.A_B||{},bc=sm.horizons?.all?.B_C_matched||{};
  put("modelShadowState",sh.state==="IDLE"?"Archiwum badawcze działa":sh.state==="DISABLED"?"Wyłączone":sh.state==="UNAVAILABLE"?"Archiwum niedostępne — sprawdź schemat i uprawnienia":"Oczekiwanie");
  put("modelShadowIssued",date(sl.origin_utc));
  put("modelShadowReason",forecastReason(sl.reason||sl.status));
  put("modelShadowAvailability",sm.b_availability==null?"—":fmt(100*sm.b_availability,1)+"%");
  put("modelShadowDays",fmt(sm.matured_issue_days,0));
  const ready=sh.readiness||{};
  put("modelShadowReadiness","B (bramka B/C): "+fmt(ready.bc_issue_days,0)+" / "+fmt(ready.bc_required_issue_days,0)+
      " (brakuje "+fmt(ready.bc_missing_issue_days,0)+") · C: "+fmt(ready.c_issue_days,0)+" dni · C+: "+fmt(ready.c_plus_issue_days,0)+" / "+fmt(ready.c_plus_required_issue_days,0)+
      " (brakuje "+fmt(ready.c_plus_missing_issue_days,0)+"). Dni kwalifikujące się, nie termin gotowości.");
  const qualification=sh.training_qualification;
  const qualificationReasons={QUALIFIED:"Zakwalifikowany",NO_RECORDED_ISSUE:"Brak emisji",NO_EMISSION_IN_WINDOW:"Brak emisji w oknie ±3 h",IMMATURE_48H:"Horyzont 48 h niezakończony",INVALID_DECISION_CUTOFF:"Nieprawidłowy czas decyzji",MISSING_CAUSAL_24H_CONTEXT:"Niepełny kontekst 96/96",MISSING_HISTORIC_SOURCE_MAPPING:"Brak udokumentowanego źródła temperatury Core",MISSING_PINNED_WEATHER:"Brak przypisanej pogody",NO_AVAILABLE_CO_LABELS:"Brak pomiarów EE CO",NO_SUPPORTED_DEFROST_BINS:"Brak wsparcia odszraniania",INSUFFICIENT_RECENT_MODULATION_OR_DEFROST:"Niepełny kontekst modulacji/odszraniania",NO_SUPPORTED_MODULATION_BINS:"Brak wsparcia modulacji",MODULATION_RESEARCH_FAILED:"Błąd badania modulacji"};
  const qcell=m=>m?.examples ? fmt(m.examples,0)+" kw. · "+date(m.origin_utc)+" → "+date(m.decision_at_utc)+(m.temperature_mapping?.outdoor_entity_id?" · "+m.temperature_mapping.outdoor_entity_id:"") : (qualificationReasons[m?.reason]||m?.reason||"—");
  put("qualificationStatus",Array.isArray(qualification)?"Rzeczywiste dni UTC: B "+qualification.filter(r=>r.b?.examples>0).length+", C "+qualification.filter(r=>r.c?.examples>0).length+", C+ "+qualification.filter(r=>r.c_plus?.examples>0).length+".":"Audyt niedostępny dla tej partii — oczekiwanie na kwalifikację w nowej emisji.");
  tableRows("qualificationRows",Array.isArray(qualification)?qualification.map(r=>[r.day_utc,
      [r.recorded,r.in_window,r.matured].join(" / "),qcell(r.b),qcell(r.c),qcell(r.c_plus),
      Object.entries(r.rejections||{}).map(([k,n])=>{const [m,reason]=k.split(":");return m.replace("c_plus","c+").toUpperCase()+": "+(qualificationReasons[reason]||reason)+" ("+n+")"}).join("; ")||"—"]):[]);
  const mapping=sh.temperature_mapping;
  put("modelShadowContract",(sm.input_contract||"—")+(mapping?" · Core (źródła): "+(mapping.registry||"—")+" · "+(mapping.outdoor_entity_id||"—")+(mapping.registry_matches===false?" · brak zgodnego przypisania historycznego":""):""));
  const sq=sh.input_quality||{};
  put("inputBContext",sq.b?.context_paired_slots==null?"—":fmt(sq.b.context_paired_slots,0)+" / 96");
  put("inputBContextGaps",gapText(sq.b?.context_gaps));
  put("inputBLabels",fmt(sq.b?.causal_co_label_slots,0));
  put("inputCDuty",fmt(sq.c?.known_humidity_and_duty_slots,0));
  put("modelShadowPairs",fmt(ab.paired_slots,0));put("modelShadowCPairs",fmt(bc.paired_slots,0));
  put("modelShadowMae",fmt(ab.base_mae_kwh,3)+" / "+fmt(ab.challenger_mae_kwh,3));
  put("modelShadowCMae",fmt(bc.base_mae_kwh,3)+" / "+fmt(bc.challenger_mae_kwh,3));
  const rh=sm.horizons?.all?.NO_RH_B_matched||{},ah=sm.horizons?.all?.B_ABSOLUTE_RH_matched||{};
  put("humidityCoverage",fmt(sq.c?.known_humidity_slots,0));
  put("humidityPairs",fmt(rh.paired_slots,0));
  put("humidityMae",fmt(rh.base_mae_kwh,3)+" / "+fmt(rh.challenger_mae_kwh,3));
  put("absoluteHumidityPairs",fmt(ah.paired_slots,0));
  put("absoluteHumidityMae",fmt(ah.base_mae_kwh,3)+" / "+fmt(ah.challenger_mae_kwh,3));
  const cp=sh.c_plus||{},cq=sq.c_plus||{},cm=sm.horizons?.all?.C_C_PLUS_matched||{};
  put("modulationState",forecastReason(cp.c_plus_reason||cp.c_plus_status||"Oczekiwanie na nową partię"));
  put("modulationCoverage",cp.c_plus_available_slots==null?"—":fmt(cp.c_plus_available_slots,0)+" / 192");
  put("modulationFrequency",fmt(cq.known_co_frequency_slots,0));
  put("modulationContext",cq.recent_co_frequency_slots==null?"—":fmt(cq.recent_co_frequency_slots,0)+" / "+fmt(cq.recent_defrost_slots,0)+" (z 24)");
  put("modulationTraining",cp.c_plus_training_issue_days==null?"—":fmt(cp.c_plus_training_issue_days,0)+" / "+fmt(cp.c_plus_unique_training_targets,0));
  put("modulationPairs",fmt(cm.paired_slots,0));
  put("modulationMae",fmt(cm.base_mae_kwh,3)+" / "+fmt(cm.challenger_mae_kwh,3));
  const cr=s.core_replay_archive||{},crn=$("coreReplayState");
  const crLabels={DISABLED:"Wyłączone — wymagane przygotowanie MariaDB i zgoda operatora",IDLE:"Archiwum zebrane; replay niezwalidowany",BACKLOG:"Trwa uzupełnianie archiwum",OVERSIZED_PENDING:"Część śladów przekracza limit rozmiaru",RETRYING:"Ponawianie — sprawdź schemat i uprawnienia",COLLECTING:"Archiwizacja",WAITING:"Oczekiwanie"};
  crn.className="notice "+(cr.state==="IDLE"?"ok":["RETRYING","OVERSIZED_PENDING"].includes(cr.state)?"warn":"");
  crn.textContent=crLabels[cr.state]||"Oczekiwanie";
  put("coreReplayArchived",fmt(cr.archived,0));put("coreReplayInputs",fmt(cr.inputs_present,0));
  put("coreReplayPending",cr.pending==null?"—":fmt(cr.pending,0)+" / "+fmt(cr.oversized_pending,0));
  put("coreReplaySize",cr.compressed_bytes==null?"—":fmt(cr.compressed_bytes/1048576,2)+" MiB");
  put("coreReplayLast",date(cr.last_archived_utc));put("coreReplayError",cr.error_code||"Brak");
  const ca=s.core_trace_audit||{},ao=ca.outcomes||{},ac=ca.calls||{},ap=ca.publications||{},ar=ca.runtimes||{},aw=ca.flow_rows||{},an=$("coreAuditState");
  const al={WAITING:"Oczekiwanie",DISABLED:"Wyłączony",SCANNING:"Audyt w toku",CYCLE_COMPLETE:"Cykl zakończony — replay nadal niezwalidowany",COVERAGE_CHANGED:"Zakres zmienił się — ponowienie",EMPTY:"Brak śladów",RETRYING:"Ponawianie odczytu"};
  const issues=(ao.VIOLATION||0)+(ao.INCOMPLETE_EVIDENCE||0)+(ao.INTEGRITY_ERROR||0)+(ap.INVALID_LINK||0)+(ar.INVALID||0)+(aw.MISMATCH||0)+(aw.INVALID||0);
  an.className="notice "+(issues||["RETRYING","COVERAGE_CHANGED"].includes(ca.state)?"warn":ca.state==="CYCLE_COMPLETE"&&ca.checked>0?"ok":"");
  an.textContent=al[ca.state]||"Oczekiwanie";
  put("coreAuditChecked",ca.expected==null?"—":fmt(ca.checked,0)+" / "+fmt(ca.expected,0));
  put("coreAuditPassed",ca.expected==null?"—":fmt(ao.CHECKS_PASSED||0,0));
  put("coreAuditIssues",ca.expected==null?"—":[ao.VIOLATION||0,ao.INCOMPLETE_EVIDENCE||0,ao.INTEGRITY_ERROR||0].map(x=>fmt(x,0)).join(" / "));
  put("coreAuditCalls",ca.expected==null?"—":fmt(Object.values(ac).reduce((a,b)=>a+b,0),0));
  put("coreAuditLinked",ca.expected==null?"—":[ap.LINKED_CHECKS_PASSED||0,ap.LINKED_VIOLATION||0,ap.LINKED_INCOMPLETE_EVIDENCE||0].map(x=>fmt(x,0)).join(" / "));
  put("coreAuditLinkMissing",ca.expected==null?"—":[ap.LEGACY_UNBOUND||0,(ap.UNAVAILABLE||0)+(ap.TRACE_INCOMPLETE||0)+(ap.INTEGRITY_ERROR||0),ap.INVALID_LINK||0].map(x=>fmt(x,0)).join(" / "));
  put("coreAuditRuntime",ca.expected==null?"—":fmt(ar.DECLARED_FINGERPRINT||0,0)+" / "+fmt(ca.checked,0));
  put("coreAuditRows",ca.expected==null||!ca.flow_rows?"—":[aw.MATCH||0,aw.MISMATCH||0,Object.entries(aw).filter(([k])=>k!=="MATCH"&&k!=="MISMATCH").reduce((n,[,v])=>n+v,0)].map(x=>fmt(x,0)).join(" / "));
  const l=ca.latest||{}, ln=$("coreLatestState"), engines={python:"Python",cython_v1:"Cython V1",cython_v2:"Cython V2"};
  const links={LINKED_CHECKS_PASSED:"Zgodny w zakresie kontroli",LINKED_VIOLATION:"Naruszenie",LINKED_INCOMPLETE_EVIDENCE:"Niepełne dowody",LEGACY_UNBOUND:"Starszy ślad — brak powiązania",UNAVAILABLE:"Niedostępny",INVALID_LINK:"Nieprawidłowy znacznik",TRACE_INCOMPLETE:"Niepełny ślad",INTEGRITY_ERROR:"Błąd integralności"};
  const rowLabels={MATCH:"Zgodne (7 pól)",MISMATCH:"Rozbieżność",INVALID:"Nieprawidłowe dowody",LEGACY_MISSING:"Starszy ślad — brak odczytu SQL",UNAVAILABLE:"Odczyt niedostępny",TRACE_INCOMPLETE:"Niepełny ślad",INTEGRITY_ERROR:"Błąd integralności"};
  const checked=l.state==="CHECKED", success=checked&&l.publication==="LINKED_CHECKS_PASSED"&&l.flow_rows==="MATCH"&&l.runtime==="DECLARED_FINGERPRINT";
  const issue=checked&&(["INVALID_LINK","LINKED_VIOLATION","INTEGRITY_ERROR"].includes(l.publication)||["INVALID","MISMATCH","INTEGRITY_ERROR"].includes(l.flow_rows)||l.runtime==="INVALID");
  ln.className="notice "+(success?"ok":issue||l.state==="RETRYING"?"warn":"");
  ln.textContent=success?"Zgodność wybranego wyniku i opublikowanych pól":checked?(issue?"Potrzebna weryfikacja":"Kontrola ukończona — zakres częściowy"):({RETRYING:"Ponawianie odczytu",EMPTY:"Brak śladów",DISABLED:"Wyłączony"}[l.state]||"Oczekiwanie na ślad");
  put("coreLatestRuntime",l.core_version?l.core_version+" / "+(engines[l.backend]||"—"):"—");
  put("coreLatestSelection",l.optimizer_sequence!=null?"#"+l.optimizer_sequence+" · "+l.optimizer_stage+" / "+fmt(l.published_slots,0):"—");
  put("coreLatestLink",links[l.publication]||"—");
  put("coreLatestRows",(rowLabels[l.flow_rows]||"—")+(l.row_reasons?.length?" · "+l.row_reasons.join(", "):""));
  const shortHash=x=>typeof x==="string"?x.slice(0,12)+"…":"—";
  put("coreLatestHashes",shortHash(l.source_sha256)+" / "+shortHash(l.solver_sha256));
  put("coreLatestKernel",shortHash(l.kernel_sha256));
  put("coreLatestTime",date(l.archived_at_utc)+" / "+date(l.checked_at_utc));
  put("coreAuditLast",date(ca.checked_at_utc));
  const er=s.core_economic_replay||{},en=$("economicReplayState");
  const erLabels={WAITING:"Oczekiwanie na ślad",DISABLED:"Wyłączony",EMPTY:"Brak śladów",RUNNING:"Niezależne przeliczenie w toku",OBJECTIVE_MATCH:"Cel kosztowy zgodny",REFERENCE_LOWER_OBJECTIVE:"Referencja znalazła niższy cel — wymaga analizy",REFERENCE_HIGHER_OBJECTIVE:"Referencja uzyskała wyższy cel — wymaga analizy",UNAVAILABLE:"Replay niedostępny",RETRYING:"Ponawianie odczytu"};
  en.className="notice "+(er.state==="OBJECTIVE_MATCH"?"ok":["REFERENCE_LOWER_OBJECTIVE","REFERENCE_HIGHER_OBJECTIVE","UNAVAILABLE","RETRYING"].includes(er.state)?"warn":"");
  en.textContent=(erLabels[er.state]||"Oczekiwanie")+(er.reason?" · "+er.reason:"");
  put("economicReplayScope",er.core_version?er.core_version+" / "+fmt(er.slots,0):"—");
  put("economicReplayObjectives",fmt(er.archived_objective_pln,4)+" / "+fmt(er.reference_objective_pln,4));
  put("economicReplayEqualSoc",fmt(er.reference_equal_soc_objective_pln,4));
  put("economicReplayGap",fmt(er.gap_equal_soc_pln,6));
  put("economicReplayPolicyGap",fmt(er.gap_policy_pln,6));
  put("economicReplaySoc",fmt(er.archived_terminal_soc_pct,2)+"% / "+fmt(er.reference_terminal_soc_pct,2)+"%");
  put("economicReplayMarket",fmt(er.archived_breakdown?.market_net_pln,4)+" / "+fmt(er.reference_equal_soc_breakdown?.market_net_pln,4));
  put("economicReplayTime",fmt(er.elapsed_ms,0)+" ms / "+date(er.checked_at_utc));
  const se=s.core_settlement||{},sn=$("settlementState"),settleLatest=se.latest||{};
  const seLabels={DISABLED:"Wyłączony — wymagane widoki MariaDB i zgoda operatora",WAITING:"Oczekiwanie",IDLE:"Cykl zakończony",SCANNING:"Weryfikacja zamkniętych kwadransów",RETRYING:"Ponawianie — sprawdź schemat i uprawnienia"};
  sn.className="notice "+(se.state==="RETRYING"||se.missing_slots>0?"warn":se.complete_window?"ok":"");
  sn.textContent=(seLabels[se.state]||"Oczekiwanie")+(se.reason?" · "+se.reason:"");
  put("settlementCoverage",se.expected_slots==null?"—":fmt(se.accepted_slots,0)+" / "+fmt(se.expected_slots,0));
  put("settlementQuality",fmt(se.live_slots,0)+" / "+fmt(se.recovered_slots,0)+" / "+fmt(se.recovered_minutes,0));
  put("settlementEnergy",fmt(se.observed_import_kwh,3)+" / "+fmt(se.observed_export_kwh,3));
  put("settlementCosts",fmt(se.observed_net_pln,4)+" / "+fmt(se.planned_net_pln,4));
  put("settlementDelta",fmt(se.net_delta_pln,4));
  put("settlementHP",fmt(se.observed_hp_kwh,3));
  put("settlementPPD",[se.override_observations,se.unknown_observations,se.off_running_observations].map(x=>fmt(x,0)).join(" / "));
  put("settlementLatest",date(settleLatest.slot_start_utc));
  const soc=a=>a?fmt(a.first_soc_pct,1)+" → "+fmt(a.last_soc_pct,1)+"%":"—";
  put("settlementSoc",soc(settleLatest.actual)+" / "+soc(settleLatest.plan));
  put("settlementReasons",Object.entries(se.reasons||{}).map(([k,v])=>k+": "+v).join(" · ")||"—");
  put("settlementReasons168",Number.isInteger(se.rejection_unique_slots)?se.rejection_unique_slots+" · "+(Object.entries(se.rejection_reasons||{}).map(([k,v])=>k+": "+v).join(" · ")||"brak odrzuceń"):"—");
  put("settlementForecastFields",Object.entries(se.forecast_changed_fields||{}).map(([k,v])=>k+": "+v).join(" · ")||"—");
  const sc=se.coverage_168h,rq=se.recovery_queue||{},fa=se.forecast_audit||{};
  put("settlementRecoveryQueue",rq.state==="OK"?fmt(rq.due_slots,0)+" gotowe do ponownej próby · "+fmt(rq.waiting_slots,0)+" wymagających uzupełnienia / weryfikacji":"—");
  put("settlementRejectedKinds",fmt(sc?.permanent_rejected_slots,0)+" / "+fmt(sc?.temporary_rejected_slots,0));
  put("settlementForecastAudit",fmt(fa.checked_slots,0)+" / "+fmt(fa.rejected_slots,0)+" · "+(Object.entries(fa.max_abs_delta_kwh||{}).map(([k,v])=>k+": "+fmt(v,5,"kWh")).join(" · ")||"—"));
  put("settlementRecoveredCosts",fmt(se.recovered_purchase_pln,4)+" / "+fmt(se.recovered_export_revenue_pln,4)+" / "+fmt(se.recovered_net_pln,4));
  put("settlementRecoveryLatency",fmt(se.recovered_latency_mean_seconds,0,"s")+" / "+fmt(se.recovered_latency_max_seconds,0,"s")+" · n="+fmt(se.recovered_latency_samples,0));
  put("analysisSourceCoverage",sc?fmt(sc.archived_slots,0)+" / "+fmt(sc.expected_slots,0):"—");
  put("analysisMissingHeaders",fmt(sc?.source_header_missing_slots,0));
  put("analysisPending",fmt(sc?.pending_slots,0));
  put("analysisRejected",fmt(sc?.rejected_slots,0));
  put("analysisRejectionReasons",sc?Object.entries(sc.rejection_reasons||{}).map(([k,v])=>k+": "+v).join(" · ")||"Brak":"—");
  put("analysisRejectionWindow",sc?date(se.rejection_window_start_utc)+" – "+date(se.rejection_window_end_utc)+" · kontrola "+date(se.checked_at_utc):"—");
  const breakdown=o=>Object.entries(o||{}).map(([k,v])=>k+": "+v).join(" · ")||"—";
  put("analysisRejectedVersions",breakdown(sc?.unsupported_core_versions));
  put("analysisChangedForecastFields",breakdown(sc?.forecast_changed_fields));
  put("analysisMinuteCounts",breakdown(sc?.minute_sample_counts));
  const diagnosticBody=$("analysisCoverageDays");
  if(diagnosticBody){
    diagnosticBody.replaceChildren();
    for(const d of [...(se.coverage_days||[])].sort((a,b)=>b.local_day.localeCompare(a.local_day))){
      const tr=document.createElement("tr");
      for(const value of [d.local_day,fmt(d.archived_slots,0)+" / "+fmt(d.expected_slots,0),
          fmt(d.source_header_missing_slots,0),fmt(d.pending_slots,0),fmt(d.rejected_slots,0),
          breakdown(d.rejection_reasons),breakdown(d.unsupported_core_versions),
          breakdown(d.forecast_changed_fields),breakdown(d.minute_sample_counts)]){
        const td=document.createElement("td");td.textContent=value;tr.appendChild(td);
      }
      diagnosticBody.appendChild(tr);
    }
  }
  renderAnalysis(s.core_settlement_analysis||{});

}
const HP_LIVE_MODES={HEAT:"CO",DHW:"CWU",COOL:"Chłodzenie (COOL)",DEFROST:"Odszranianie",IDLE:"Postój",UNKNOWN:"Tryb nieznany"};
function renderInstantPower(data,failed=false){
  const mode=Object.hasOwn(HP_LIVE_MODES,data?.mode)?data.mode:"UNKNOWN",defrost=mode==="DEFROST",idle=mode==="IDLE";
  $("hpLiveCard").dataset.mode=mode;
  put("hpLiveMode",failed?"Odczyt niedostępny":HP_LIVE_MODES[mode]);
  put("hpLiveElectric",fmt(data?.electric_kw,3));
  put("hpLiveThermalLabel",defrost?"Moc cieplna obiegu (szacunek)":mode==="COOL"?"Moc chłodnicza":mode==="HEAT"||mode==="DHW"?"Moc cieplna":"Moc cieplna / chłodnicza");
  put("hpLiveThermal",fmt(data?.thermal_kw,3));
  put("hpLiveEfficiencyLabel",mode==="COOL"?"EER":mode==="HEAT"||mode==="DHW"?"COP":"COP / EER");
  put("hpLiveEfficiency",defrost||idle?"Nie dotyczy":fmt(data?.efficiency,2));
  $("hpLiveDefrostSource").hidden=!defrost;
  const hydraulic=data?.defrost_heat_source==="CO"?"CO":data?.defrost_heat_source==="CWU"?"CWU":"Nieznane";
  const channels=Array.isArray(data?.defrost_electric_channels)?data.defrost_electric_channels.join(" + ")||"Brak dodatniego poboru":"Nieznany";
  put("hpLiveDefrostSource","Źródło ciepła (obieg): "+hydraulic+" · kanał raportowania EE: "+channels);
  const source=defrost?(data?.electric_source==="HP_TOTAL"?"EE: całkowity pobór HP":data?.electric_source==="CHANNEL_SUM"?"EE: suma trzech kanałów":"EE: brak potwierdzonego pomiaru")+
    " · moc cieplna: "+(data?.thermal_source==="WATER_PROXY"?"szacunek z przepływu i różnicy temperatur; znak ujemny oznacza pobór ciepła z obiegu":"brak danych do oszacowania")+
    " · COP/EER nie dotyczy odszraniania":idle?"Brak aktywnego trybu pracy":mode==="UNKNOWN"?"Brak świeżych lub jednoznacznych danych trybu":"COP/EER = moc cieplna lub chłodnicza / moc elektryczna";
  put("hpLiveNote",failed?"Nie udało się odczytać bieżącej telemetrii.":source+(data?.checked_at_utc?" · odczyt "+date(data.checked_at_utc):""));
}
// A single in-flight generation. All related panels are rendered synchronously
// from one response; a changed chart range invalidates the older generation.
let refreshBusy=false,refreshPending=false,lastRefresh=0;
const collectorHealth={OK:"OK",CURRENT:"Uwaga bieżąca",HISTORY:"Braki historyczne",RESEARCH:"Gotowość modeli",PROGRESS:"Audyt w toku",WARNING:"Uwaga",ERROR:"Błąd",UNKNOWN:"Nieustalone",DISABLED:"Nie dotyczy"};
const defrostGapReason={INCOMPLETE_LIVE:"Niepełne próbki minutowe live",UNKNOWN_DEFROST_FLAG:"Niepełna / niepoprawna flaga odszraniania",RECOVERED_ENERGY_ONLY:"Tylko odzysk energii, brak flag live",NO_LIVE_EVIDENCE:"Brak dowodu live"};
function collectorDuration(v){if(!Number.isFinite(v))return "—";if(v<60)return fmt(v,1,"s");if(v<3600)return fmt(v/60,1,"min");return fmt(v/3600,1,"h")}
const collectorTime=v=>v&&Number.isFinite(Date.parse(v))?new Date(v).toLocaleString("pl-PL",{timeZone:uiTimezone,month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit"}):"—";
function renderCollectors(d){
  const body=$("collectorRows"),summary=$("collectorCounts"),gaps=$("defrostGapRows");
  if(!body||!summary||!gaps)return;
  body.replaceChildren();summary.replaceChildren();gaps.replaceChildren();
  if(d?.contract!=="HP_COLLECTOR_MONITOR_V1"){
    put("collectorsStamp","Dane monitoringu niedostępne.");
    put("defrostGapSummary","Brak potwierdzonego odczytu.");
    put("collectorCoverageComparison","—");
    const tr=document.createElement("tr"),td=document.createElement("td");td.colSpan=9;td.textContent="Dane niedostępne";tr.append(td);body.append(tr);return;
  }
  put("collectorsStamp","Wspólny odczyt: "+collectorTime(d.as_of_utc));
  const rows=Array.isArray(d.rows)?d.rows:[];
  const kind=r=>collectorHealth[r.category]?r.category:r.health;
  const cmp=d.settlement_coverage||{},strict=cmp.strict||{},research=cmp.research||{};
  const ratio=(n,total)=>Number.isInteger(n)&&Number.isInteger(total)?n+" / "+total:"—";
  put("collectorCoverageComparison","Rozliczenia ekonomiczne (LIVE + RECOVERED): "+ratio(strict.available,strict.expected)+" (kontrola "+collectorTime(strict.checked_at_utc)+
    ") · pełne minuty live: "+ratio(research.original_complete_quarters,research.expected_quarters)+
    " · po odzysku badawczym: "+ratio(research.research_complete_quarters,research.expected_quarters)+
    " (kontrola "+collectorTime(cmp.research_checked_at_utc)+"). Okna mogą się różnić; odzysk wymaga niezależnej kwalifikacji ekonomicznej.");
  for(const [key,name] of Object.entries(collectorHealth)){
    const chip=document.createElement("span");chip.className="collector-chip "+key.toLowerCase();chip.textContent=name+": "+rows.filter(r=>kind(r)===key).length;summary.append(chip);
  }
  const headers=["Kolektor / cykl","Stan","Kontrola","Czas danych","Ostatni zapis","Opóźnienie","Pokrycie","Kolejka","Diagnostyka"];
  for(const r of rows){
    const tr=document.createElement("tr");tr.dataset.collector=r.id;
    const values=[r.title+" · "+r.cadence,collectorHealth[kind(r)]||"Nieustalone",collectorTime(r.checked_at_utc),
       collectorTime(r.latest_at_utc)+(Number.isFinite(r.age_seconds)?" · wiek "+collectorDuration(r.age_seconds):""),
       collectorTime(r.last_write_utc),collectorDuration(r.delay_seconds),
       Number.isInteger(r.available)&&Number.isInteger(r.expected)?r.available+" / "+r.expected:"—",
       Number.isInteger(r.pending)?String(r.pending):"—",[r.error,r.detail].filter(Boolean).join(" · ")||"—"];
    values.forEach((value,i)=>{const td=document.createElement("td");td.dataset.label=headers[i];td.textContent=value;if(i===1)td.className="collector-health "+(collectorHealth[kind(r)]?kind(r).toLowerCase():"unknown");tr.append(td)});
    body.append(tr);
  }
  const defrost=rows.find(r=>r.id==="defrost_minutes");
  const list=Array.isArray(d.defrost_gaps)?d.defrost_gaps:[];
  put("defrostGapSummary",Number.isInteger(defrost?.expected)?list.length+" brakujących kwadransów z "+defrost.expected:"Pokrycie nieustalone");
  for(const x of list){const line=document.createElement("p");line.textContent=collectorTime(x.slot_start_utc)+" · "+(defrostGapReason[x.reason]||"Brak dowodu");gaps.append(line)}
}
$("collectorsRefresh")?.addEventListener("click",()=>refresh(true));
function renderDashboard(d){
  renderStatus(d.status);
  renderCollectors(d.collectors);
  window.hpShowTemperatures?.(d.temperatures);
  renderInstantPower(d.instant,!d.instant);
  renderHouseLive(d.instant);
  history=d.history||[];
  const op=d.operation_history;
  operationHistory=op?.rows||[];
  put("operationPowerStatus",op?"Kanoniczne kwadranse · pełne godziny · "+date(op.start_utc)+" – "+date(op.end_utc)+(Object.values(op.sources||{}).some(v=>v!=="OK")?" · częściowy odczyt":""):"Historia niedostępna");
  renderForecastBatch(d.forecast,!d.forecast);
  renderShadowForecast(d.shadow);
  renderCoreForecast(d.comparison);
  renderDailyBalance(d.balance);
  renderExecution(d.execution);
  put("historyEmpty",operationChartRows(history,operationHistory).some(r=>[...ENERGY_SERIES.map(s=>s.key),"defrost_sample_minutes"].some(k=>Number.isFinite(r[k])))?"":"Brak pełnych godzin z pomiarami.");
  put("dashboardRefreshStamp","Odczyt: "+new Date(d.as_of_utc).toLocaleString("pl-PL",{timeZone:uiTimezone})+(d.energy_end_utc?" · energia do "+date(d.energy_end_utc):"")+(d.errors?.length?" · częściowy odczyt":""));
  draw();
}
async function refresh(force=false){
  if(document.visibilityState!=="visible"&&!force)return;
  if(refreshBusy){if(force)refreshPending=true;return}
  refreshBusy=true;refreshPending=false;
  const mine=++generation,chosen=hours,controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),25000);
  $("operationsRefresh").disabled=true;
  try{
    const response=await fetch("./api/dashboard?hours="+chosen,{cache:"no-store",credentials:"same-origin",signal:controller.signal});
    if(!response.ok)throw Error("HTTP");
    const d=await response.json();
    if(d.contract!=="HP_DASHBOARD_V1"||!d.status)throw Error("contract");
    if(mine!==generation||chosen!==hours)return;
    renderDashboard(d);
    lastRefresh=Date.now();
  }catch(e){
    if(mine===generation&&chosen===hours){connected=false;renderStatus({version:"?",database:"READ_UNAVAILABLE",continuity_status:"READ_ERROR"});clearData();put("dashboardRefreshStamp","Odświeżanie nieudane · "+new Date().toLocaleTimeString("pl-PL",{timeZone:uiTimezone}));}
  }finally{
    clearTimeout(timeout);refreshBusy=false;$("operationsRefresh").disabled=false;
    if(refreshPending)refresh(true);
  }
}
for(const button of document.querySelectorAll("[data-tab]"))button.addEventListener("click",()=>{for(const other of document.querySelectorAll("[data-tab]")){const selected=other===button;other.classList.toggle("active",selected);other.setAttribute("aria-selected",String(selected));$(other.dataset.tab).classList.toggle("hidden",!selected)}draw();if(Date.now()-lastRefresh>=30000)refresh()});
for(const button of document.querySelectorAll("[data-hours]"))button.addEventListener("click",()=>{const chosen=Number(button.dataset.hours);if(chosen===hours)return;hours=chosen;for(const b of document.querySelectorAll("[data-hours]"))b.classList.toggle("active",b===button);++generation;refresh(true)});
window.addEventListener("resize",draw);
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")refresh()});
setTimeout(()=>refresh(),0);setInterval(()=>refresh(),30000);


const executionTables={co:"executionCoDays",dhw:"executionDhwDays",cool:"executionCoolDays"};
function renderExecutionDays(mode,days){
  const body=$(executionTables[mode]);body.replaceChildren();
  for(const d of days){
    const tr=document.createElement("tr"), n=d.expected_slots;
    const cover=prefix=>d[prefix+"_ee_slots"]+"/"+n+" · "+d[prefix+"_thermal_slots"]+"/"+n;
    const values=[d.local_day+(d.partial?" *":""),fmt(d.forecast_ee,3),fmt(d.actual_ee,3),
      fmt(d.forecast_thermal,3),fmt(d.actual_thermal,3),fmt(d.forecast_efficiency,2),fmt(d.actual_efficiency,2),
      cover("forecast"),cover("actual")];
    if(mode==="co")values.push(fmt(d.defrost_minutes,0),d.defrost_slots+"/"+n);
    for(const v of values){const td=document.createElement("td");td.textContent=v;tr.appendChild(td)}
    body.appendChild(tr);
  }
}
function renderExecution(r){
  if(!r){
    put("operationsStatus","Raport niedostępny");
    for(const id of Object.values(executionTables))$(id).replaceChildren();
    return;
  }
  const unavailable=Object.entries({co:"CO",operation:"CWU/chłodzenie",forecast:"archiwum prognoz"})
    .filter(([k])=>r.sources[k]!=="OK").map(([,label])=>label);
  put("operationsStatus",date(r.start_utc)+" – "+date(r.end_utc)+(unavailable.length?" · Niedostępne źródła: "+unavailable.join(", "):""));
  for(const mode of Object.keys(executionTables))renderExecutionDays(mode,r.modes[mode]);
}
$("operationsRefresh").addEventListener("click",()=>refresh(true));
$("previewRun").addEventListener("click",async()=>{const b=$("previewRun");b.disabled=true;put("previewStatus","Obliczanie…");try{const r=await get("research-preview");previewRows=r.steps;put("previewStatus",date(r.origin_utc)+" · "+r.valid_slots+"/192 kwadransów · 0–24 h: "+fmt(r.first_24h_kwh,3,"kWh")+" · 24–48 h: "+fmt(r.second_24h_kwh,3,"kWh"));draw()}catch{previewRows=[];put("previewStatus","Prognoza orientacyjna niedostępna");draw()}finally{b.disabled=false}});

/* Identical read-only shared temperature presentation used by both apps. */
// Process-only monitoring; no SQL queries or dependence on collector health.
(()=>{
  const panel=$("performance"),range=$("perfRange"),details=$("perfHistory");
  if(!panel||!range||!details)return;
  let data=null,busy=false,pending=false;
  const visible=()=>!panel.classList.contains("hidden")&&document.visibilityState==="visible";
  const stamp=t=>Number.isFinite(t)?new Date(t*1000).toLocaleString("pl-PL",{timeZone:uiTimezone}):"—";
  const clock=t=>new Date(t*1000).toLocaleString("pl-PL",{timeZone:uiTimezone,...(data?.range_hours>=24?{day:"2-digit",month:"2-digit"}:{}),hour:"2-digit",minute:"2-digit"});
  function chart(id,key,colorKey){
    const c=$(id);if(!c.clientWidth||!c.clientHeight)return;
    const w=c.clientWidth,h=c.clientHeight,dpr=Math.min(window.devicePixelRatio||1,2);
    c.width=w*dpr;c.height=h*dpr;
    const ctx=c.getContext("2d"),style=getComputedStyle(document.documentElement);
    const color=k=>style.getPropertyValue(k).trim();
    ctx.scale(dpr,dpr);ctx.clearRect(0,0,w,h);ctx.font="11px system-ui";
    const left=42,right=w-12,top=10,bottom=h-25;
    if(right<=left||bottom<=top)return;
    const points=data?.points||[],from=data?.from,to=data?.to;
    const max=Math.max(key==="cpu_pct"?100:32,...points.map(p=>Number.isFinite(p[key])?p[key]:0));
    const step=Math.max(1,Math.ceil(max/4/(key==="cpu_pct"?10:8))*(key==="cpu_pct"?10:8)),upper=step*4;
    const x=t=>left+(t-from)/(to-from)*(right-left),y=v=>bottom-v/upper*(bottom-top);
    for(let i=0;i<=4;i++){const yy=y(i*step);ctx.strokeStyle=color("--line");ctx.beginPath();ctx.moveTo(left,yy);ctx.lineTo(right,yy);ctx.stroke();ctx.fillStyle=color("--muted");ctx.textAlign="right";ctx.fillText(String(i*step),left-5,yy+4)}
    if(!Number.isFinite(from)||!Number.isFinite(to)||to<=from)return;
    const ticks=w<380?2:4;
    for(let i=0;i<ticks;i++){const t=from+(to-from)*i/(ticks-1);ctx.fillStyle=color("--muted");ctx.textAlign=i===0?"left":i===ticks-1?"right":"center";ctx.fillText(clock(t),x(t),h-6)}
    ctx.strokeStyle=color(colorKey);ctx.fillStyle=color(colorKey);ctx.lineWidth=1.6;ctx.beginPath();
    let previous=null;
    for(const p of points){
      if(!Number.isFinite(p[key])){previous=null;continue}
      const bucket=Math.min(239,Math.floor((p.timestamp-from)/data.bucket_seconds));
      if(previous===null||bucket>previous+1)ctx.moveTo(x(p.timestamp),y(p[key]));
      else ctx.lineTo(x(p.timestamp),y(p[key]));
      previous=bucket;
    }
    ctx.stroke();
    for(const p of points){if(Number.isFinite(p[key])){ctx.beginPath();ctx.arc(x(p.timestamp),y(p[key]),1.8,0,Math.PI*2);ctx.fill()}}
  }
  function drawPerf(){if(visible()&&details.open){chart("perfCpuChart","cpu_pct","--teal");chart("perfRamChart","rss_mib","--blue")}}
  function show(d){
    data=d;
    const latest=d?.latest,run=d?.last_calculation,b=d?.backend;
    const stale=latest&&d.to-latest.timestamp>15;
    put("perfRuntime",b?b.runtime+" "+b.version:"—");
    put("perfMode",b?b.architecture+" · tryb uczenia, bez sterowania":"Tryb uczenia · bez sterowania");
    put("perfStamp",!d?"Pomiar niedostępny":latest?(stale?"Pomiar opóźniony: ":"Pomiar: ")+stamp(latest.timestamp):"Oczekiwanie na pomiar");
    put("perfCpu",fmt(stale?null:latest?.cpu_pct,1,"%"));put("perfRam",fmt(stale?null:latest?.rss_mib,1,"MiB"));
    put("perfSystem",fmt(stale?null:latest?.system_cpu_pct,1,"%")+" / "+fmt(stale?null:latest?.system_ram_pct,1,"%"));
    put("perfCalc",fmt(run?.duration_s,3,"s"));
    put("perfCalcDetail",run?(run.kind==="FORECAST_CO"?"Prognoza CO":"Uczenie")+" · "+stamp(run.finished_at)+" · "+(labels[run.status]||run.status):"Brak obliczeń od uruchomienia");
    const research=d?.research_memory,taskNames={LEARNING:"Uczenie",FORECAST_CO:"Prognoza CO",WEATHER_SHADOW:"Modele pogodowe",TRACE_ARCHIVE:"Archiwizacja śladów",TRACE_AUDIT:"Audyt śladów",ECONOMIC_REPLAY:"Replay ekonomiczny",SETTLEMENT:"Rozliczenia Core",SETTLEMENT_ANALYSIS:"Analiza ekonomiczna",THERMAL_CALIBRATION:"Kalibracja domu",GARAGE_THERMAL:"Garaż",TELEMETRY:"Telemetria",SQL_WRITER:"Zapis MariaDB",RESEARCH_WORKER:"Agregacja i badania",CONTINUITY:"Ciągłość",RECORDER_RECOVERY:"Odzysk Recorder",ROOM_RECOVERY:"Odzysk temperatur",WEATHER_COLLECTOR:"Prognozy pogody",OPERATION_RECOVERY:"Odzysk trybów pracy",ALLOCATOR_TRIM:"Zwalnianie pamięci"};
    const privateFresh=research?.private_sample_at!=null&&d?.to-research.private_sample_at<=45;
    put("perfPrivate",fmt(!stale&&privateFresh?research.private_mib:null,1,"MiB"));
    const active=research?.active?.kind,waiting=research?.waiting||[];
    put("perfTaskActive",!research?"Brak pomiarów zadań":(active?"W toku: "+(taskNames[active]||active):"Brak ciężkiego zadania w toku")+" · kolejka: "+waiting.length);
    const taskRows=$("perfTaskRows");
    if(taskRows){taskRows.replaceChildren();for(const [kind,r] of Object.entries(research?.tasks||{})){
      const tr=document.createElement("tr");
      for(const value of [taskNames[kind]||kind,fmt(r.runs,0),fmt(r.duration_s,3),fmt(r.rss_before_mib,1)+" / "+fmt(r.rss_after_mib,1),fmt(r.rss_delta_mib,1),fmt(r.rss_sampled_peak_mib,1)+" / "+fmt(r.max_sampled_peak_mib,1)]){
        const td=document.createElement("td");td.textContent=value;tr.appendChild(td)
      }
      taskRows.appendChild(tr)
    }}
    const makeRows=(id, rows)=>{const body=$(id);if(!body)return;body.replaceChildren();for(const values of rows){
      const tr=document.createElement("tr");for(const value of values){const td=document.createElement("td");td.textContent=value;tr.appendChild(td)}body.appendChild(tr)
    }};
    const rssPair=r=>fmt(r.rss_before_mib,1)+" / "+fmt(r.rss_after_mib,1);
    makeRows("perfCollectorRows",Object.entries(research?.collectors||{}).map(([kind,r])=>[taskNames[kind]||kind,fmt(r.runs,0),fmt(r.duration_s,3),rssPair(r),fmt(r.rss_delta_mib,1)]));
    const events=research?.events||[],trim=research?.allocator_trim,states={COMPLETE:"OK",ERROR:"Błąd",RELEASED:"Zwolniono strony",NO_RELEASE:"Bez zwolnienia",UNAVAILABLE:"Niedostępne"};
    put("perfTrim",trim?"Ostatnie zwalnianie pamięci: "+stamp(trim.finished_at)+" · "+(states[trim.status]||trim.status)+" · "+rssPair(trim)+" MiB":"Brak prób zwalniania pamięci od uruchomienia");
    put("perfEventCount","Ostatnie zdarzenia ("+events.length+" / "+(research?.event_capacity||512)+")");
    makeRows("perfEventRows",($("perfEvents")?.open?[...events].reverse():[]).map(r=>[stamp(r.finished_at),taskNames[r.kind]||r.kind,fmt(r.duration_s,3),rssPair(r),fmt(r.rss_delta_mib,1),fmt(r.rss_sampled_peak_mib,1),states[r.status]||r.status]));
    put("perfCoverage",d?d.sample_count+" próbek · od "+stamp(d.first_sample_at)+" · przedział "+d.bucket_seconds+" s":"Brak próbek");
    drawPerf();
  }
  async function load(){
    if(!visible())return;
    if(busy){pending=true;return}
    busy=true;pending=false;
    const chosen=range.value,controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),8000);
    try{
      const response=await fetch("./api/performance?hours="+chosen,{cache:"no-store",credentials:"same-origin",signal:controller.signal});
      if(!response.ok)throw Error("HTTP");
      const d=await response.json();
      if(chosen===range.value)show(d);
    }catch{if(chosen===range.value)show(null)}
    finally{clearTimeout(timeout);busy=false;if(pending)load()}
  }
  document.querySelector('[data-tab="performance"]').addEventListener("click",load);
  range.addEventListener("change",()=>{show(null);load()});
  details.addEventListener("toggle",drawPerf);
  $("perfEvents")?.addEventListener("toggle",()=>show(data));
  window.addEventListener("resize",drawPerf);
  document.addEventListener("visibilitychange",()=>{if(visible())load()});
  setInterval(()=>{if(visible()&&!busy)load()},5000);
})();

$("legacyHousePreview")?.addEventListener("toggle",drawReference);

(function sharedTemperaturePanel(){
  const el=id=>document.getElementById(id);
  const panel=el("sharedTemperaturePanel");
  if(!panel)return;
  let busy=false;
  const put=(id,value,warning=false)=>{
    const node=el(id);if(!node)return;
    node.textContent=value;
    node.classList.toggle("st-warning",warning);
  };
  const labels={OK:"Wszystkie oczekiwane kwadranse dostępne",GAPS:"Brakuje oczekiwanych kwadransów",
    LEGACY:"Wspólny zapis nie jest aktywowany — dane historyczne pozostają w dotychczasowym formacie",
    WAITING:"Oczekiwanie na pierwszy zamknięty kwadrans",UNAVAILABLE:"Brak dostępu do wspólnych temperatur"};
  const recovery={NO_GAPS:"Nie ma oczekiwanych luk",GAPS_REMAIN:"Pozostały luki w odczycie kwadransów",
    UNKNOWN:"Nie można ocenić — odczyt niedostępny",NOT_APPLICABLE:"Jeszcze nie dotyczy"};
  const fmt=v=>typeof v==="number"&&Number.isFinite(v)?v.toLocaleString("pl-PL",{minimumFractionDigits:2,maximumFractionDigits:2}):"—";
  const count=v=>Number.isInteger(v)?String(v):"—";
  function show(data){
    let tz=data.timezone||"Europe/Warsaw";
    const date=v=>{
      if(!v||!Number.isFinite(Date.parse(v)))return "—";
      try{return new Date(v).toLocaleString("pl-PL",{timeZone:tz,day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit",timeZoneName:"short"});}
      catch{return "—";}
    };
    const status=labels[data.status]?data.status:"UNAVAILABLE";
    const warning=status==="GAPS"||status==="UNAVAILABLE";
    const legacy=status==="LEGACY"||(status==="WAITING"&&data.cutover_utc&&data.checked_at_utc&&Date.parse(data.checked_at_utc)<Date.parse(data.cutover_utc));
    // HP's previous minute-temperature tiles are explicitly legacy. Never show
    // them as a substitute for missing shared data; Core has no legacy tiles.
    for(const id of ["legacyRoomCard","legacyOutdoorCard"]){const node=el(id);if(node)node.hidden=!legacy;}
    const r=data.channels?.room||{},o=data.channels?.outdoor||{};
    const due=data.expected_slot_start_utc;
    const different=r.latest&&o.latest&&r.latest.slot_start_utc!==o.latest.slot_start_utc;
    const state=labels[status]+(different?" · Ostatnie temperatury pochodzą z różnych kwadransów":"");
    put("stStatus",state,warning||Boolean(different));
    put("stRecovery","Odzyskiwanie (obserwacja pokrycia): "+(recovery[data.recovery_status]||recovery.UNKNOWN),warning);
    put("stWindow",data.expected_quarters>0?"Okno wspólne: "+date(data.window_start_utc)+" – "+date(data.window_end_utc)+
      " · oczekiwane "+count(data.expected_quarters)+" kwadransów · sprawdzono "+date(data.checked_at_utc):
      (data.cutover_utc?"Aktywacja: "+date(data.cutover_utc):status==="LEGACY"?"Brak aktywacji wspólnego zapisu":"Nie można ustalić okna wspólnego zapisu"));
    put("stSource","Źródło: Core · Recorder HA · "+(data.source==="HA_RECORDER_TIME_WEIGHTED_V1"?"średnia ważona czasem; pojedyncze luki: średnia sąsiadów":"odczyt niepotwierdzony"));
    for(const [suffix,channel] of [["Room",r],["Outdoor",o]]){
      const last=channel.latest,behind=Boolean(due&&(!last||last.slot_start_utc!==due));
      put("st"+suffix+"Value",last?fmt(last.value_c)+" °C"+(last.estimated?" (szacunek)":""):"—",behind||status==="UNAVAILABLE");
      put("st"+suffix+"Slot",last?(behind?"Ostatni potwierdzony (opóźniony) · ":"Kwadrans · ")+date(last.slot_start_utc):
        due?"Brak potwierdzonego kwadransa":"Brak odczytu",behind);
      put("st"+suffix+"Published",last?"Zapisano: "+date(last.recorded_at_utc)+(last.late?" · opóźniony zapis":""):"Zapisano: —",Boolean(last?.late));
      put("st"+suffix+"Entity",channel.entity_id||"Czujnik: —");
      put("st"+suffix+"Coverage","Pokrycie: "+count(channel.available)+" / "+count(channel.expected)+" · braki: "+count(channel.missing)+(Number.isInteger(channel.estimated)?" · szacunki: "+channel.estimated:""),
        Number.isInteger(channel.missing)&&channel.missing>0);
      put("st"+suffix+"Late","Opóźnione zapisy: "+count(channel.late),Number.isInteger(channel.late)&&channel.late>0);
    }
    const body=el("stRows");body.replaceChildren();
    const rows=Array.isArray(data.quarters)?data.quarters.slice(-8):[];
    if(!rows.length){
      const tr=document.createElement("tr"),td=document.createElement("td");
      td.colSpan=3;td.textContent=status==="UNAVAILABLE"?"Nie można odczytać danych":"Brak zamkniętych kwadransów";tr.appendChild(td);body.appendChild(tr);
    }
    for(const row of rows){
      const tr=document.createElement("tr");
      const time=document.createElement("td");time.textContent=date(row.slot_start_utc);tr.appendChild(time);
      for(const key of ["room","outdoor"]){
        const td=document.createElement("td"),v=row[key];td.textContent=v?fmt(v.value_c)+(v.estimated?" (szac.)":"")+(v.late?" *":""):"Brak";
        if(!v)td.className="st-missing st-warning";
        else if(v.late)td.className="st-warning";
        tr.appendChild(td);
      }
      body.appendChild(tr);
    }
  }
  async function refresh(){
    if(busy)return;
    busy=true;
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),10000);
    try{
      const response=await fetch("./api/temperatures",{cache:"no-store",credentials:"same-origin",signal:controller.signal});
      if(!response.ok)throw Error("HTTP");
      const data=await response.json();
      if(data.contract!=="CORE_TEMPERATURE_VIEW_V1")throw Error("contract");
      show(data);
    }catch{show({status:"UNAVAILABLE",recovery_status:"UNKNOWN"});}
    finally{clearTimeout(timeout);busy=false;}
  }
  if(typeof window!=="undefined"){
    window.hpShowTemperatures=data=>show(data?.contract==="CORE_TEMPERATURE_VIEW_V1"?data:{status:"UNAVAILABLE",recovery_status:"UNKNOWN"});
  }else{
    // Standalone shared-panel contract fixture, without the HP dashboard.
    refresh();
  }
})();



