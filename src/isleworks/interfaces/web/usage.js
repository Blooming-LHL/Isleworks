(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  const state = {run: params.get('run'), page: 1, request: 0};
  const phases = {daily_base:'日基础决策',announcement:'发布公告',request:'申请借款',response:'放贷响应',purchase:'购买',labor:'劳动',legacy:'历史协议'};
  const sources = {daily_base:'来自日基础决策',authorized_noop:'授权不参与',conditional_authorization:'条件购买授权',model_new:'模型新决策',model_reused:'授权复用',skipped:'阶段跳过',rule:'规则居民',fallback:'故障降级',uncommitted:'尚未提交'};
  const categories = {initial:'首次请求',correction:'格式/前提纠错',risk_reassessment:'风险复议',risk_correction:'风险复议中的纠错'};
  const statuses = {completed:'成功',error:'失败',pending:'待确认'};
  const esc = x => String(x ?? '—').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const n = x => x == null ? '—' : Number(x).toLocaleString('zh-CN');
  async function get(url) { const r=await fetch(url,{headers:{Accept:'application/json'}});if(!r.ok)throw Error(`读取失败（${r.status}）`);return r.json(); }
  function options(id,values,selected,label=x=>x) { const node=$(id);node.replaceChildren(new Option('全部',''));values.forEach(x=>node.append(new Option(label(x),String(x))));node.value=selected||''; }
  function requestRows(row) {
    if(!row.calls.length)return row.source_decision?`<p>此阶段没有额外请求，费用计入第 ${esc(row.source_decision.day)} 天的 ${esc(row.source_decision.phase)} 来源决策，未重复计费。</p>`:'<p>此项没有模型请求，用量为 0。</p>';
    return `<table><thead><tr><th>请求序号 / ID</th><th>类型</th><th>结果</th><th>输入</th><th>输出</th><th>总计</th><th>缓存命中 / 未命中</th><th>诊断</th></tr></thead><tbody>${row.calls.map(c=>`<tr><td>${esc(c.attempt)}<br><small>${esc(c.call_id)}</small></td><td>${esc(categories[c.category]||c.category)}</td><td>${esc(statuses[c.status]||c.status)}</td><td>${n(c.prompt_tokens)}</td><td>${n(c.completion_tokens)}</td><td>${c.usage_complete?n(c.total_tokens):`≥ ${n(c.known_total_tokens)}（用量不完整）`}</td><td>${n(c.prompt_cache_hit_tokens)} / ${n(c.prompt_cache_miss_tokens)}</td><td>${esc(c.error_code||'—')}<br>system ${n(c.system_characters)} 字符；记录输入 ${n(c.input_characters)} 字符${c.largest_input_fields.length?`<br>输入字段：${c.largest_input_fields.map(f=>`${esc(f.field)} ${n(f.characters)} 字符`).join('、')}`:''}</td></tr>`).join('')}</tbody></table>`;
  }
  function render(payload) {
    const s=payload.summary, top=s.highest_known_decision;
    const cards=[['决策项',n(s.decision_count)],['模型请求',n(s.call_count)],['已知总 Tokens',n(s.known_total_tokens)],['无调用的决策',n(s.zero_call_decisions)],['用量不完整的请求',n(s.missing_usage_calls)]];
    $('summary').innerHTML=cards.map(([title,value])=>`<article class="panel stat-card"><div class="kicker">${esc(title)}</div><div class="value">${value}</div></article>`).join('');
    $('scope').textContent=`${top?`当前筛选已知用量最高：第 ${top.day??'未知'} 天 · ${top.resident_id} · ${phases[top.phase]||top.phase}，${n(top.known_total_tokens)} tokens。`:''} ${payload.note} 自动复盘另有 ${payload.review_usage.calls||0} 次调用，不混入居民排名。${s.missing_usage_calls?' 存在未知用量，排名仅按已知下限，不能保证真实最高项。':''}`;
    $('record-count').textContent=`${payload.total} 项，按已知总 tokens 降序`;
    $('decisions').innerHTML=payload.rows.length?`<table><thead><tr><th>排名</th><th>居民 / 日期</th><th>阶段 / 来源</th><th>输入</th><th>输出</th><th>总 Tokens</th><th>请求 / 失败</th><th>详细拆解</th></tr></thead><tbody>${payload.rows.map((r,i)=>`<tr><td>${(payload.page-1)*payload.limit+i+1}</td><td>${esc(r.resident_id)}<br>第 ${esc(r.day)} 天</td><td>${esc(phases[r.phase]||r.phase)}<br>${esc(sources[r.source]||r.source)}</td><td>${n(r.prompt_tokens)}</td><td>${n(r.completion_tokens)}</td><td>${r.missing_usage_calls?'≥ ':''}${n(r.known_total_tokens)}</td><td>${n(r.call_count)} / ${n(r.failed_calls)}</td><td><details><summary>展开请求记录</summary><p>重新决策原因：${esc(r.replan_reason||'—')}；${Object.entries(r.category_tokens).map(([k,v])=>`${esc(categories[k]||k)} ${n(v)} tokens`).join('；')||'没有调用'}</p>${requestRows(r)}</details></td></tr>`).join('')}</tbody></table>`:'<p>该筛选下没有决策或调用记录。</p>';
    $('page-label').textContent=`第 ${payload.page} / ${Math.max(1,Math.ceil(payload.total/payload.limit))} 页`;
    $('previous').disabled=payload.page<=1;$('next').disabled=!payload.has_more;
  }
  async function load() {
    if(!state.run)return;const serial=++state.request;
    $('error').classList.add('hidden');$('loading').classList.remove('hidden');
    const query=new URLSearchParams({page:String(state.page),limit:'25'});
    for(const [key,id] of [['resident','resident-select'],['day','day-select'],['phase','phase-select']])if($(id).value)query.set(key,$(id).value);
    try {
      const p=await get(`/api/runs/${encodeURIComponent(state.run)}/token-usage?${query}`);if(serial!==state.request)return;
      options('resident-select',p.filters.residents,query.get('resident'));
      options('day-select',p.filters.days,query.get('day'),x=>`第 ${x} 天`);
      options('phase-select',p.filters.phases,query.get('phase'),x=>phases[x]||x);
      render(p);
      const url=new URLSearchParams({run:state.run});for(const key of ['resident','day','phase'])if(query.has(key))url.set(key,query.get(key));history.replaceState(null,'',`/usage.html?${url}`);
      $('home-link').href=`/?run=${encodeURIComponent(state.run)}`;$('statistics-link').href=`/statistics.html?run=${encodeURIComponent(state.run)}`;
    } catch(e) {if(serial===state.request){$('error').textContent=e.message;$('error').classList.remove('hidden');}}
    finally {if(serial===state.request)$('loading').classList.add('hidden');}
  }
  $('run-select').addEventListener('change',()=>{state.run=$('run-select').value;state.page=1;for(const id of ['resident-select','day-select','phase-select'])options(id,[]);load();});
  for(const id of ['resident-select','day-select','phase-select'])$(id).addEventListener('change',()=>{state.page=1;load();});
  $('refresh').addEventListener('click',load);$('previous').addEventListener('click',()=>{state.page--;load();});$('next').addEventListener('click',()=>{state.page++;load();});
  (async()=>{try{const p=await get('/api/runs');const runs=Array.isArray(p)?p:p.runs||[];if(!runs.length)throw Error('暂无实验记录');const select=$('run-select');select.replaceChildren();runs.forEach(r=>select.append(new Option(`${r.id.slice(0,12)} · ${r.mode==='llm'?'模型居民':'规则居民'} · 第 ${r.day??0} 天`,r.id)));state.run=runs.some(r=>r.id===state.run)?state.run:runs[0].id;select.value=state.run;for(const [key,id] of [['resident','resident-select'],['day','day-select'],['phase','phase-select']])if(params.get(key)){$(id).append(new Option(params.get(key),params.get(key)));$(id).value=params.get(key);}await load();}catch(e){$('loading').classList.add('hidden');$('error').textContent=e.message;$('error').classList.remove('hidden');}})();
})();
