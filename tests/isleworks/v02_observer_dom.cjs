// Unit-test the actual app bootstrap/rendering without a browser or dependencies.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const data=JSON.parse(fs.readFileSync(0,'utf8'));
class Element{
  constructor(tag='div'){this.tagName=tag;this.children=[];this.dataset={};this.style={};this.value='';this.checked=false;this.disabled=false;this._text='';this._classes=new Set();this.classList={add:(...xs)=>xs.forEach(x=>this._classes.add(x)),remove:(...xs)=>xs.forEach(x=>this._classes.delete(x)),toggle:(x,on)=>{if(on===undefined)on=!this._classes.has(x);on?this._classes.add(x):this._classes.delete(x);return on;},contains:x=>this._classes.has(x)};}
  set textContent(v){this._text=String(v);this.children=[];}
  get textContent(){return this._text+this.children.map(c=>c.textContent||'').join('');}
  append(...nodes){this.children.push(...nodes);}
  setAttribute(k,v){this[k]=v;}
}
const elements=new Map([...data.html.matchAll(/id="([^"]+)"/g)].map(m=>[m[1],new Element()]));
const document={getElementById:id=>elements.get(id),createElement:tag=>new Element(tag),createElementNS:(ns,tag)=>new Element(tag),createTextNode:text=>({textContent:text}),querySelector:()=>null,querySelectorAll:selector=>selector==='.model-only'?['max-calls-field','service-config','allow-paid-field'].map(id=>elements.get(id)):[]};

if(data.flow==='model'){
  const run=data.detail.run, calls=[];let pendingResolve,pendingBody;const base={initial_fish_units:1000,fishing_abundance_percent:80,nets_enabled:true,shock_enabled:false,credit_enabled:true},presets={baseline:base,'no-nets':{...base,nets_enabled:false},'fishing-shock':{...base,shock_enabled:true},'no-credit':{...base,credit_enabled:false}};
  const responseFor=(path,opts={})=>{if(opts.method==='POST'){const body=JSON.parse(opts.body||'{}');calls.push({path,body});if(path==='/api/runs'){if(data.fail_launch)return Promise.resolve({ok:false,status:503,json:async()=>({})});return new Promise(resolve=>{pendingBody=body;pendingResolve=()=>resolve({ok:true,json:async()=>({run:{id:'model-run',mode:body.mode,day:0,status:'paused',config:{days:body.days,max_calls:body.max_calls,rules_version:'0.2.0',model_name:'fixture-model'}}})});});}if(path.endsWith('/resume'))return Promise.resolve({ok:true,json:async()=>({status:'paused'})});if(path.endsWith('/step'))return Promise.resolve({ok:true,json:async()=>({status:'paused'})});if(path.endsWith('/pause'))return Promise.resolve({ok:true,json:async()=>({status:'paused'})});}return Promise.resolve({ok:true,json:async()=>path==='/api/session'?{token:'unit-token',automatic_review:data.automatic_review,world_presets:presets}:path==='/api/runs'?{runs:[]}:data.detail});};
  const modelContext={document,URLSearchParams,location:{search:''},history:{replaceState(){}},window:{IsleworksPixel:{render(){}},IsleworksReview:{render(){}}},Option:function(text,value){const e=new Element('option');e.textContent=text;e.value=value;return e;},clearInterval(){},setInterval(){return 1;},fetch:responseFor};
  vm.runInNewContext(data.app,modelContext,{filename:'app.js'});
  (async()=>{for(let i=0;i<4;i++)await new Promise(setImmediate);elements.get('scenario').value='baseline';if(data.fail_launch){elements.get('scenario-dialog').classList.add('hidden');elements.get('new-run').onclick();elements.get('mode').value='llm';elements.get('mode').onchange();elements.get('allow-paid').checked=true;elements.get('days').value='7';elements.get('max-calls').value='84';await elements.get('launch').onclick();assert(elements.get('launch-error').textContent.includes('503'));assert(!elements.get('scenario-dialog').classList.contains('hidden'));console.log('model launch failure DOM unit checks passed');return;}const mode=elements.get('mode');mode.value='rules';assert.equal(mode.value,'rules');assert(elements.get('max-calls-field').classList.contains('hidden'));
    elements.get('new-run').onclick();elements.get('scenario').value='baseline';elements.get('seed').value='42';elements.get('days').value='30';const legacyLaunch=elements.get('launch').onclick();await new Promise(setImmediate);assert.equal(elements.get('launch').disabled,true);pendingResolve();await legacyLaunch;assert.deepEqual(calls[0],{path:'/api/runs',body:{scenario:'baseline',seed:42,mode:'rules',days:30,world_params:base}});
    elements.get('new-run').onclick();mode.value='llm';mode.onchange();assert(!elements.get('max-calls-field').classList.contains('hidden'));assert(elements.get('service-config').textContent.includes(data.automatic_review?'已启用':'未启用'));assert(elements.get('intraday-phase').textContent.includes('借款请求'));assert(elements.get('market-public').textContent.includes('fiber'));assert(elements.get('market-public').textContent.includes('r2'));assert(!data.html.match(/(api[_-]?key|model[_-]?url|browser[_-]?key)/i));
    elements.get('launch').onclick();await new Promise(setImmediate);assert(elements.get('launch-error').textContent.includes('费用同意'));assert.equal(calls.length,1);
    elements.get('allow-paid').checked=true;elements.get('days').value='7';elements.get('max-calls').value='84';elements.get('initial-fish').value='1.0001';await elements.get('launch').onclick();assert.equal(calls.length,1);assert(elements.get('launch-error').textContent.includes('三位小数'));elements.get('scenario').value='no-nets';elements.get('scenario').onchange();assert.equal(elements.get('nets-enabled').checked,false);elements.get('scenario').value='baseline';elements.get('scenario').onchange();elements.get('initial-fish').value='1.250';elements.get('abundance').value='60';elements.get('abundance').onchange();assert(elements.get('world-summary').textContent.includes('60%'));const launch=elements.get('launch').onclick();await new Promise(setImmediate);assert.equal(elements.get('launch').disabled,true);pendingResolve();await launch;assert.deepEqual(calls[1],{path:'/api/runs',body:{scenario:'baseline',seed:42,mode:'llm',days:7,world_params:{...base,initial_fish_units:1250,fishing_abundance_percent:60},max_calls:84,allow_paid:true}});assert(elements.get('model-budget').textContent.includes('已用 3 / 84'));assert(elements.get('resume').textContent.includes('模型调用'));elements.get('resume').onclick();await new Promise(setImmediate);elements.get('step').onclick();await new Promise(setImmediate);elements.get('pause').onclick();await new Promise(setImmediate);const actionCalls=calls.slice(2);assert.deepEqual(actionCalls.map(x=>x.body),[{allow_paid:true},{allow_paid:true},{}]);console.log('model DOM unit checks passed');})().catch(e=>{console.error(e);process.exitCode=1;});
} else {
let historical;
const context={document,URLSearchParams,location:{search:'?run=test-run&day=2'},history:{replaceState(){}},
  window:{IsleworksPixel:{render(){}},IsleworksReview:{render(d,h){historical=h;}}},
  Option:function(text,value){const e=new Element('option');e.textContent=text;e.value=value;return e;},
  clearInterval(){},setInterval(){throw Error('Historical view must not poll');},
  fetch:async path=>({ok:true,json:async()=>path==='/api/session'?{token:'unit-token'}:path==='/api/runs'?{runs:[data.detail.run]}:path.includes('/residents/')?data.extra:data.detail})};
vm.runInNewContext(data.app,context,{filename:'app.js'});
(async()=>{
  for(let i=0;i<8;i++)await new Promise(setImmediate);
  assert.equal(elements.get('error').textContent,'');
  assert.equal(historical,true);
  let cards=elements.get('residents').children;
  assert.equal(cards.length,2);
  const resident=cards.find(c=>c.dataset.residentId==='r3');
  assert(resident.textContent.includes('40/100'));
  assert(resident.textContent.includes('工程 2/4'));
  assert.equal(resident.children.find(c=>c.tagName==='progress').value,4000);
  assert(elements.get('credit').textContent.includes('8%'));
  assert(elements.get('credit').textContent.includes('1.62'));
  elements.get('resident-search').value='r99';
  await elements.get('resident-lookup').onclick();
  cards=elements.get('residents').children;
  assert.equal(cards.length,1);assert.equal(cards[0].dataset.residentId,'r99');
  assert.equal(cards[0].children.find(c=>c.tagName==='progress').value,8000);
  assert(cards[0].textContent.includes('工程 1/4'));
  elements.get('resident-search').value='';elements.get('resident-search').oninput();
  assert.equal(elements.get('residents').children.length,2);
  console.log('observer DOM unit checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
}
