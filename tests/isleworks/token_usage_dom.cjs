const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const fixture = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
class Element {
  constructor(){this.value='';this.innerHTML='';this.textContent='';this.disabled=false;this.children=[];this.events={};this.classList={add(){},remove(){}};}
  replaceChildren(...items){this.children=items;this.value=items[0]?.value||'';}
  append(item){this.children.push(item);}
  addEventListener(type,fn){this.events[type]=fn;}
}
const elements = new Map();
const document={getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);}};
const requests=[];
const context={document,Option:function(text,value){return {text,value};},URLSearchParams,location:{search:'?run=fixture'},history:{replaceState(){}},
  fetch:async url=>{requests.push(url);return {ok:true,json:async()=>url==='/api/runs'?{runs:[{id:'fixture',mode:'llm',day:5}]}:fixture};},console};
vm.runInNewContext(fs.readFileSync(process.argv[3],'utf8'),context);
setImmediate(()=>{try{
 assert.ok(elements.get('decisions').innerHTML.includes('展开请求记录'));
 assert.ok(elements.get('decisions').innerHTML.includes('首次请求'));
 assert.ok(elements.get('scope').textContent.includes('当前筛选已知用量最高'));
 assert.ok(!elements.get('decisions').innerHTML.includes('PRIVATE_INPUT'));
 elements.get('resident-select').value='r1';elements.get('resident-select').events.change();
 setImmediate(()=>{try{assert.ok(requests.some(url=>url.includes('resident=r1')));console.log('Token usage DOM render and filter passed');}catch(e){console.error(e);process.exitCode=1;}});
}catch(e){console.error(e);process.exitCode=1;}});
