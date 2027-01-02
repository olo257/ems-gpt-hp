const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const app=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/app.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/index.html'),'utf8');
const ids=new Map();for(const m of html.matchAll(/id="([^"]+)"/g)){
 assert(!ids.has(m[1]),m[1]);const attrs={};ids.set(m[1],{dataset:{},attrs,textContent:'',setAttribute:(k,v)=>attrs[k]=v,removeAttribute:k=>delete attrs[k]});
}
const $=id=>ids.get(id),put=(id,v)=>{assert($(id),id);$(id).textContent=v};
const sandbox={label:v=>v,$,put,fmt:(v,n,u)=>Number.isFinite(v)?v.toFixed(n)+(u?' '+u:''):'—',date:v=>v,tableRows:(id,r)=>{assert($(id),id);$(id).rows=r}};
vm.createContext(sandbox);vm.runInContext(app.slice(app.indexOf('function housePower'),app.indexOf('function renderReferencePreview')),sandbox);
vm.runInContext('zoneReport={state:"IDLE",geometry:{day:{area_m2:36,volume_m3:144}},latest:{status:"RESEARCH_ACCEPTED",accepted:true,latest:{model_c:[22.1,22,23,17],loss_kw:[3.6,0,1,-.1],heat_kw:[2.7,1,.5,-.3]}}};renderHouseLive({house:{checked_at_utc:"live-time",circuit_kw:4,outdoor_c:2,outdoor_rh_pct:82.5,wind_kmh:0},zone_temperatures:{zones:[23.8,22,23,18.56],sensors:{salon:23.8}}})',sandbox);
assert.equal($('zoneOutdoorRh').textContent,'82.5 %');
assert.equal($('zoneWind').textContent,'0.0 km/h');
vm.runInContext('zoneReport.sensor_labels={room1:"Study"};renderHouseLive({zone_temperatures:{zones:[23.8,22,23,18.56],sensors:{salon:23.8},sensor_names:{room1:"HA label",room2:"Office"}}})',sandbox);
assert.equal($('zoneSensorRows').rows[2][0],'Study');
assert.equal($('zoneSensorRows').rows[3][0],'Office');
assert.equal($('zoneActual0').textContent,'23.80 °C');assert.equal($('zonePred0').textContent,'22.10 °C');
assert.equal($('zoneCo3').textContent,'-0.30 kW');assert.equal($('zoneCoPath3').attrs['marker-start'],'url(#zoneArrow)');
assert.equal($('zoneLossPath1').attrs['marker-end'],undefined);
vm.runInContext('zoneReport.latest.accepted=false;renderZones()',sandbox);
assert.equal($('zonePred0').textContent,'—');
assert.equal($('zoneCo3').textContent,'—');
vm.runInContext('renderFireSignature({latest:{state:"LOCAL_HEATING",delta_c:2,relative_change_1h_c:.5},complete_quarters:12,points:[]})',sandbox);
assert($('fireSignatureState').textContent.includes('kominek'));
assert.equal($('fireGap').textContent,'2.00 °C');
vm.runInContext('zoneReport={};renderHouseLive(null)',sandbox);
assert.equal($('zoneActual0').textContent,'—');assert.equal($('zoneCo3').textContent,'—');assert.equal($('zoneCoPath3').attrs['marker-start'],undefined);
assert.equal($('zoneOutdoorRh').textContent,'—');assert.equal($('zoneWind').textContent,'—');
console.log('four-zone house UI PASS');
