const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const app=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/app.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/index.html'),'utf8');
for(const name of ["Model historyczny (A)","Model pogodowy (B)","Model pogodowo-odszraniania (C)","Model pogodowo-modulacyjny (C+)","Model warunkowy COP (hybrydowy)"])assert(html.includes(name));
function element(){return {children:[],append(child){this.children.push(child)},replaceChildren(){this.children=[]}}}
const energyRows=element(),putValues={};
const sandbox={put:(id,v)=>putValues[id]=v,fmt:v=>v??"—",label:v=>v??"—",date:v=>v,get:async()=>sandbox.result,draw:()=>{},
  $:id=>id==="energyForecastRows"?energyRows:null,document:{createElement:element}};
vm.createContext(sandbox);vm.runInContext('let forecast=[],shadowForecast=[];\n'+app.slice(app.indexOf('const A_MODEL_KIND='),app.indexOf('function draw(){')),sandbox);
const start="2026-12-30T12:00:00Z",next="2026-12-30T12:15:00Z",third="2026-12-30T12:30:00Z";
sandbox.batch={batch:{model_kind:"QUARTER_HOUR_CO_0.5.2",issued_at_utc:start,status:"RESEARCH_PARTIAL",training_examples:100},steps:[{slot_start_utc:start,candidate_kwh:0,core_proxy_kwh:.1},{slot_start_utc:third,candidate_kwh:.2},{slot_start_utc:"2026-12-30T12:31:00Z",candidate_kwh:9}]};
vm.runInContext('renderForecastBatch(batch)',sandbox);
assert.equal(vm.runInContext('forecast.length',sandbox),192);
assert.equal(vm.runInContext('forecast[0].candidate_kwh',sandbox),0);
assert.equal(vm.runInContext('forecast[1].candidate_kwh',sandbox),undefined);
assert.equal(vm.runInContext('forecast[2].candidate_kwh',sandbox),.2);
assert(putValues.forecastCoverage.includes('A 2/192'));
sandbox.batch.batch.model_kind="OLD";
vm.runInContext('renderForecastBatch(batch)',sandbox);
assert.equal(vm.runInContext('forecast.length',sandbox),0);
sandbox.result={latest:{metadata:{forecast_id:"x",origin_utc:start,decision_at_utc:start,finished_at_utc:start},report:{a_forecast_id:"x",a_model_kind:"QUARTER_HOUR_CO_0.5.2",issued_at_utc:start,status:"RESEARCH_FORECAST",steps:[{start_utc:next,a_kwh:0,weather_kwh:.2,weather_defrost_kwh:null,c_plus_kwh:.3}]}}};
(async()=>{
vm.runInContext('renderShadowForecast(result)',sandbox);
assert.equal(vm.runInContext('shadowForecast[1].a_kwh',sandbox),0);
assert.equal(vm.runInContext('shadowForecast[1].weather_defrost_kwh',sandbox),undefined);
assert(putValues.shadowForecastCoverage.includes('C 0/192'));
assert(putValues.shadowForecastCoverage.includes('C+ 1/192'));
assert.equal(energyRows.children.length,0);
sandbox.result.latest.report.energy_forecast={contract:"HP_ENERGY_PROFILE_V1",origin_utc:start,
  channels:{co_thermal_kwh:[0,.5],dhw_electric_kwh:[null],dhw_thermal_kwh:[.75]}};
vm.runInContext('renderShadowForecast(result)',sandbox);
assert.deepStrictEqual(energyRows.children.map(row=>row.children.map(cell=>cell.textContent)),[
  ["Ciepło CO","0.5 · 2/96","—"],["Prąd CWU","—","—"],["Ciepło CWU","0.75 · 1/96","—"]]);
sandbox.result.latest.report.a_forecast_id="other";
vm.runInContext('renderShadowForecast(result)',sandbox);
assert.equal(vm.runInContext('shadowForecast.length',sandbox),0);
assert(putValues.shadowForecastStatus.includes('niespójna'));
assert.equal(energyRows.children.length,0);
console.log('forecast UI: labels, exact quarter grid, zeros, no mixed batches, coverage PASS');
})().catch(err=>{console.error(err);process.exitCode=1});

// New single-chart helpers: absolute time merge, gaps, signed bias, actual zero.
const compare={QUARTER_MS:900000};
vm.createContext(compare);
vm.runInContext(app.slice(app.indexOf("function comparisonGrid("),app.indexOf("function tableRows(")),compare);
compare.groups=[[[{slot_start_utc:start,candidate_kwh:0},{slot_start_utc:third,candidate_kwh:0.2}],"slot_start_utc",["candidate_kwh"]],
 [[{slot_start_utc:next,core_kwh:0.3},{slot_start_utc:third,core_kwh:0.1}],"slot_start_utc",["core_kwh"]],
 [[{slot_start_utc:start,actual_kwh:0},{slot_start_utc:third,actual_kwh:0.3}],"slot_start_utc",["actual_kwh"]]];
vm.runInContext("var combined=comparisonGrid(groups)",compare);
assert.equal(vm.runInContext("combined.length",compare),3);
assert.equal(vm.runInContext("combined[0].candidate_kwh",compare),0);
assert.equal(vm.runInContext("combined[1].candidate_kwh",compare),undefined);
const metrics=vm.runInContext('statsFor(combined,"candidate_kwh",true,Date.parse("2026-12-30T12:15:00Z"))',compare);
assert.equal(metrics.count,2);assert.equal(metrics.pairs,1);assert(Math.abs(metrics.bias+0.1)<1e-8);
assert.equal(vm.runInContext('statsFor(combined,"core_kwh",false).pairs',compare),0);
assert.equal((html.match(/<canvas id="forecastChart"/g)||[]).length,1);
assert(!html.includes('id="previewChart"'));assert(!html.includes('id="shadowForecastChart"'));
assert(html.includes('id="balanceRows"')&&html.includes('id="balanceYesterday"')&&html.includes('id="matchedCoreStats"'));

