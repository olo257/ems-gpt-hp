const fs=require("fs"),vm=require("vm"),assert=require("assert"),path=require("path");
const app=fs.readFileSync(path.join(__dirname,"../ems_gpt_hp/webui/app.js"),"utf8");
const part=app.slice(app.indexOf("async function refresh(force=false)"),app.indexOf('for(const button of document.querySelectorAll("[data-tab]"))',app.indexOf("async function refresh(force=false)")));
const pending=[],rendered=[],failed=[],button={disabled:false};
const sandbox={document:{visibilityState:"visible"},$ :()=>button,
  renderDashboard:d=>rendered.push(d),renderStatus:()=>failed.push("status"),clearData:()=>failed.push("clear"),
  put:()=>{},uiTimezone:"Europe/Warsaw",AbortController,setTimeout:()=>123,clearTimeout:()=>{},
  fetch:url=>new Promise((resolve,reject)=>pending.push({url,resolve,reject}))};
vm.createContext(sandbox);
vm.runInContext("let refreshBusy=false,refreshPending=false,lastRefresh=0,generation=0,hours=48,connected=true;\n"+part,sandbox);
const fulfill=(index,id)=>pending[index].resolve({ok:true,json:async()=>({contract:"HP_DASHBOARD_V1",status:{},id})});
(async()=>{
  const first=vm.runInContext("refresh()",sandbox);
  await vm.runInContext("refresh()",sandbox);
  assert.equal(pending.length,1,"periodic polling never overlaps");
  vm.runInContext("hours=24;++generation;refresh(true)",sandbox);
  fulfill(0,"obsolete");
  await first;
  assert.equal(rendered.length,0,"obsolete response cannot render");
  assert.equal(pending.length,2);
  assert(pending[1].url.endsWith("hours=24"));
  fulfill(1,"current");
  await new Promise(r=>setImmediate(r));
  assert.deepEqual(rendered.map(d=>d.id),["current"]);
  assert.equal(button.disabled,false);
  const error=vm.runInContext("refresh()",sandbox);
  pending[2].reject(Error("offline"));
  await error;
  assert.deepEqual(failed,["status","clear"]);
  sandbox.document.visibilityState="hidden";
  await vm.runInContext("refresh()",sandbox);
  assert.equal(pending.length,3);
  console.log("dashboard UI: one in-flight request, range race, full error reset, hidden pause PASS");
})().catch(err=>{console.error(err);process.exitCode=1});
