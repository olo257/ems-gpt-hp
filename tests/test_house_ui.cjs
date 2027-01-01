const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const app=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/app.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'../ems_gpt_hp/webui/index.html'),'utf8');
const house=html.slice(html.indexOf('<section id="houseReference"'),html.indexOf('<section id="forecast"'));
assert(html.includes('data-tab="houseReference" aria-selected="false">Dom<'));
assert(!house.replace(/<[^>]*>/g,'').includes('V2'));
const ids=new Map();for(const m of html.matchAll(/id="([^"]+)"/g)){
 assert(!ids.has(m[1]),`duplicate id ${m[1]}`);const attrs={};ids.set(m[1],{dataset:{},attrs,textContent:'',setAttribute:(k,v)=>attrs[k]=v,removeAttribute:k=>delete attrs[k]});
}
const $=id=>ids.get(id),put=(id,v)=>{assert($(id),id);$(id).textContent=v};
const sandbox={$,put,fmt:(v,n,u)=>Number.isFinite(v)?v.toFixed(n)+(u?' '+u:''):'—',date:v=>v,HP_LIVE_MODES:{HEAT:'CO',DHW:'CWU',DEFROST:'Odszranianie'}};
vm.createContext(sandbox);vm.runInContext(app.slice(app.indexOf('function housePower'),app.indexOf('function renderReferencePreview')),sandbox);
sandbox.d={mode:'HEAT',house:{checked_at_utc:'live-time',home_c:23.8,garage_c:18.56,outdoor_c:2,wind_kmh:10,circuit_kw:4,circuit_source:'MODE_SENSOR',losses:{home_loss_kw:3.597,garage_loss_kw:.828,exchange_kw:.262}}};
vm.runInContext('renderHouseLive(d)',sandbox);
assert.equal($('houseHomeNow').textContent,'23.80 °C');assert.equal($('houseExchangeNow').textContent,'+0.26 kW');
assert.equal($('houseExchangePath').attrs['marker-end'],'url(#houseExchangeArrow)');
assert($('houseLiveStamp').textContent.includes('live-time'));
sandbox.last={home_model_c:22.1,garage_model_c:16.8,flows:{home_loss_kw:3.1,garage_loss_kw:.8,exchange_kw:.265,home_co_kw:2.7,garage_co_kw:-.3,circuit_kw:4,floor_kw:2.4,fireplace_kw:0,home_solar_kw:.2,garage_solar_kw:.03,home_internal_kw:.3,garage_internal_kw:.1}};
vm.runInContext('renderHouseModel({last_slot_utc:"model-time"},last)',sandbox);
assert.equal($('houseHomeModel').textContent,'22.10 °C');assert.equal($('houseHomeNow').textContent,'23.80 °C');
assert($('houseModelStamp').textContent.includes('model-time'));assert.equal($('houseGarageCoPath').attrs['marker-start'],'url(#houseCoArrow)');
assert.equal($('houseFireplace').textContent,'0.00 kW');
vm.runInContext('renderHouseLive({house:{losses:{exchange_kw:-0.1,home_loss_kw:0}}})',sandbox);
assert.equal($('houseExchangePath').attrs['marker-start'],'url(#houseExchangeArrow)');assert.equal($('houseExchangePath').attrs['marker-end'],undefined);
assert.equal($('houseHomeLossPath').dataset.flow,'zero');assert.equal($('houseHomeLossPath').attrs['marker-end'],undefined);
vm.runInContext('renderHouseLive(null);renderHouseModel({},null)',sandbox);
assert.equal($('houseHomeNow').textContent,'—');assert.equal($('houseHomeCo').textContent,'—');assert.equal($('houseExchangePath').attrs['marker-start'],undefined);
console.log('house UI: source separation, paths, signs, unavailable states and visibility labels PASS');
