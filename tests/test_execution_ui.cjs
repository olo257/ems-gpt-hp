const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const app=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/app.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/index.html'),'utf8');
assert(html.includes('data-tab="operations" aria-selected="false">Wykonanie HP</button>'));
for(const id of ['executionCoDays','executionDhwDays','executionCoolDays'])assert(html.includes('id="'+id+'"'));
const element=()=>({children:[],textContent:'',disabled:false,appendChild(v){this.children.push(v)},replaceChildren(){this.children=[]}});
const elements=new Map(),$=id=>{if(!elements.has(id))elements.set(id,element());return elements.get(id)};
const sandbox={$,
    document:{createElement:element},
    fmt:(v,n)=>Number.isFinite(v)?v.toFixed(n):'—',
    date:v=>v,put:(id,v)=>$(id).textContent=v,
    get:async()=>sandbox.response};
vm.createContext(sandbox);
vm.runInContext(app.slice(app.indexOf('const executionTables='),app.indexOf('$("operationsRefresh").addEventListener("click",()=>refresh(true))')),sandbox);
const day={local_day:'2026-12-30',partial:true,expected_slots:12,forecast_ee:null,actual_ee:0,forecast_thermal:null,actual_thermal:0,forecast_efficiency:null,actual_efficiency:null,forecast_ee_slots:0,forecast_thermal_slots:0,actual_ee_slots:12,actual_thermal_slots:12,defrost_minutes:10,defrost_slots:11};
sandbox.response={start_utc:'start',end_utc:'end',sources:{co:'OK',operation:'OK',forecast:'UNAVAILABLE'},modes:{co:[day],dhw:[day],cool:[day]}};
(async()=>{
vm.runInContext('renderExecution(response)',sandbox);
for(const id of ['executionCoDays','executionDhwDays','executionCoolDays']){
    const cells=$(id).children[0].children.map(c=>c.textContent);
    assert.deepEqual(cells.slice(0,9),['2026-12-30 *','—','0.000','—','0.000','—','—','0/12 · 0/12','12/12 · 12/12']);
    assert.equal(cells.length,id==='executionCoDays'?11:9);
}
assert($('operationsStatus').textContent.includes('archiwum prognoz'));
vm.runInContext('renderExecution(null)',sandbox);
assert.equal($('executionCoDays').children.length,0);
assert.equal($('operationsRefresh').disabled,false);
console.log('execution UI: three tables, missing versus zero, coverage, error state PASS');
})().catch(err=>{console.error(err);process.exitCode=1});

