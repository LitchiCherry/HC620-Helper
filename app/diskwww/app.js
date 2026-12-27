'use strict';
const API = '/app/hc620bind/disk/api';
const $ = (id) => document.getElementById(id);
const escapeHTML = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = (n) => n === null || n === undefined ? '—' : Number(n).toLocaleString('zh-CN');
function bytes(n) { if (n === null || n === undefined) return '—'; if (n === 0) return '0 B'; const units=['B','KiB','MiB','GiB','TiB']; const i=Math.min(4,Math.floor(Math.log(n)/Math.log(1024))); return `${(n/1024**i).toFixed(i>2?2:i>0?1:0)} ${units[i]}`; }
function clock(t, date = false) { if(!t)return '—'; const d=new Date(t); if(Number.isNaN(+d))return '—'; return d.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',...(date?{month:'2-digit',day:'2-digit'}:{}),hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}); }
const stateLabel = {empty:'空区域', valid:'有效数据', invalid:'含无效数据', unknown:'未知',conventional:'常规区'};
const condLabel = {0:'常规区',1:'空',2:'隐式打开',3:'显式打开',4:'关闭',13:'只读',14:'写满',15:'离线'};
const GC_ACTIVE=['queued','precheck','collecting','checkpoint','verifying'];
let gcSelection=null, gcDismissed=new Set();
let regionSelection=new Set(),regionRows=[];
const regionFilters=new Map();
function savedRegionFilter(){try{return localStorage.getItem("hm-smr-region-filter:"+selected)||regionFilters.get(selected)||"all";}catch{return regionFilters.get(selected)||"all";}}
function saveRegionFilter(){const v=$("regionFilter").value;regionFilters.set(selected,v);try{localStorage.setItem("hm-smr-region-filter:"+selected,v);}catch{}}
function eligibleZone(r){return r.type===2&&r.cond===14&&r.state==="invalid"&&!r.current;}
function updateRegionSelection(){const count=regionSelection.size;$("batchGC").textContent=`整理已选（${count}）`;$("batchGC").disabled=!count||!disk()?.gc_available||data.disks.some(d=>GC_ACTIVE.includes(d.gc_job?.state));}
const gcAutoTimers=new Map(),gcFading=new Set();
let diskDragging=false, diskOrderSaving=false, draggedDisk='', orderSnapshot=[], suppressDiskClickUntil=0;
let data=null, selected='', page='overview', timer, inFlight=false, historyData=[], historyOffset=0, detail={first:0,last:99999999,offset:0,total:0}, detailSerial=0, toastTimer, mapSignature='', historySignature='', logOffset=0, logTotal=0;
function disk(){return data?.disks.find(d=>d.id===selected);}
function toast(text){$('toast').textContent=text;$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').hidden=true,4500);}
async function request(path, options={}){ const r=await fetch(API+path,{...options,headers:{...(options.method?{'Content-Type':'application/json','X-Zone-Token':data?.token||''}:{}),...options.headers}}); const value=await r.json();if(!r.ok)throw new Error(value.error||`请求失败 (${r.status})`);return value; }
async function load(){
  if(diskDragging || diskOrderSaving){clearTimeout(timer);timer=setTimeout(load,1000);return;}
  if(inFlight)return;inFlight=true;
  try{const fresh=await request('/status');if(diskDragging || diskOrderSaving)return;data=fresh;data.disks=orderedDisks(data.disks,data.disk_order);if(!data.disks.some(d=>d.id===selected)){selected=data.disks.find(d=>GC_ACTIVE.includes(d.gc_job?.state))?.id||data.disks[0]?.id||'';mapSignature='';historySignature='';}render();$('serviceState').textContent=data.errors.length?'采样需检查':'监测中';}
  catch(e){$('serviceState').textContent='连接中断';$('updated').textContent=e.message;$('errors').innerHTML=`<div class="notice warning">无法更新，当前页面可能是旧数据：${escapeHTML(e.message)}</div>`;}
  finally{inFlight=false;clearTimeout(timer);const busy=data?.disks.some(d=>['queued','running'].includes(d.job?.state)||GC_ACTIVE.includes(d.gc_job?.state));timer=setTimeout(load,busy?1500:10000);}
}
function render(){
  if(diskDragging || diskOrderSaving)return;
  data.disks=orderedDisks(data.disks,data.disk_order);
  const d=disk();$('demo').hidden=!data.preview;
  $('updated').textContent=d?`统计更新于 ${clock(d.sampled_at)}`:'未检测到 HM-SMR 主机管理型硬盘';
 window.parent.postMessage({type:'hm-disk-status',text:$('updated').textContent},location.origin);
  const notes=[...data.errors];
  if(d?.stats_error)notes.push(d.stats_error);
  if(d?.kernel_safety?.legacy_conflict) notes.push(d.kernel_safety.reason);
  if(d&&!d.stable_identity)notes.push('此盘缺少稳定硬件标识，设备名变化后记录可能无法自动关联。');
  if(d&&!d.supported)notes.push('此设备不属于第一版地图支持的整盘主机管理型 F2FS 布局，仍可查看可用统计。');
  if(d?.job?.state==='error')notes.push(`地图刷新失败：${d.job.error}。保留的地图属于上次采集结果。`);
  $('errors').innerHTML=notes.map(s=>`<div class="notice warning">${escapeHTML(s)}</div>`).join('');
  renderDiskChoices();
  if(!$('interval').matches(':focus'))$('interval').value=String(data.settings.interval);
  const interval=data.settings.interval;
  $('next').textContent=interval?`后台自动刷新 · 下次约 ${Math.max(1,Math.ceil((d?.next_refresh_seconds||0)/60))} 分钟后`:'手动模式：点击按钮才采集地图';
  const busy=['queued','running'].includes(d?.job?.state);
  const gcBusy=GC_ACTIVE.includes(d?.gc_job?.state);
  const anyGC=data.disks.some(x=>GC_ACTIVE.includes(x.gc_job?.state));
  $('refresh').disabled=!d||!d.supported||busy||gcBusy;
  $('gcDisk').disabled=!d?.gc_available||busy||anyGC;
  const safety=d?.kernel_safety;
  $('kernelSafety').textContent=safety?`内核补丁：${safety.status==='fixed'?'已确认修复':safety.status==='affected'?'已确认受影响':'未确认'}${safety.status==='unknown'?' · 整理前请备份':safety.status==='affected'?' · 整理已禁用':''}`:'内核修复状态：正在查询';
  $('kernelSafety').title=safety?JSON.stringify(safety.evidence,null,2):'';
  $('gcDisk').title=d?.gc_available?'由 F2FS 选择回收区域':safety?.reason||'当前设备不支持整理';
  $('refresh').textContent=busy?'刷新中…':'↻ 刷新地图';
  $('progressBox').hidden=!busy||gcBusy;
  if(busy){const j=d.job;$('progressStage').textContent=j.stage;$('progressPercent').textContent=`${j.progress}%`;$('progress').value=j.progress;$('progressDetail').textContent=j.total?`已处理 ${fmt(j.done)} / ${fmt(j.total)} 个 Segment`:'任务按顺序执行，请稍候';}
  const stats=d?.stats||{}, snap=d?.map, sums=snap?.summary;
  const invalidComplete=!!(sums?.invalid_complete??sums?.complete);
  const unwrittenComplete=!!(sums?.unwritten_complete??sums?.complete);
  const fresh=d&&!d.stats_error&&Date.now()-Date.parse(d.sampled_at)<35000;
  const activity=!fresh?'未知':d.activity==='recent'?'近期有活动':d.activity==='idle'?'本轮未见活动':'建立采样基线';
  const metrics=[
    ['有效数据',bytes(stats.valid_blocks===undefined||stats.valid_blocks===null?null:stats.valid_blocks*4096),'F2FS 有效块 · 含节点数据',''],
    ['顺序区无效空间',sums?knownBytes(sums.invalid_bytes,invalidComplete):'—',sums?`仅统计顺序区；${invalidComplete?'数据完整':'未包含 '+fmt(sums.sequential_unknown_zones)+' 个缺少有效性数据的区域'}，常规区不适用此指标`:'刷新地图后显示','估算'],
    ['顺序区未写入',sums?knownBytes(sums.unwritten_bytes,unwrittenComplete):'—','仅顺序区未写入尾部，包含文件系统预留，不等于用户可用容量','地图采样'],
    ['回收状态',gcBusy?'手动整理中':activity,`后台 GC：${d?(d.has_f2fs===false?'不适用':d.background_gc?'开启':'关闭'):'—'} · 10 秒采样`,'']
  ];
  $('metrics').innerHTML=metrics.map((m,i)=>`<div class="metric" title="${escapeHTML(m[2])}"><div class="metric-label">${m[0]}<b>${m[3]}</b></div><div class="metric-value ${i===3?'activity':m[1].startsWith('已知 ')?'partial':''}">${escapeHTML(m[1])}</div></div>`).join('');
  renderGC(d);
  $('emptyMap').hidden=!!snap;$('map').hidden=!snap;
  if(snap){
    $('mapTime').textContent=`地图采集于 ${clock(snap.sampled_at,true)} · 用时 ${snap.duration} 秒`;
    const sig=selected+snap.sampled_at;
    if(sig!==mapSignature){mapSignature=sig;$('map').innerHTML=snap.cells.map((c,i)=>`<button class="zone ${escapeHTML(c.state)} ${c.current?'current':''}" data-cell="${i}" aria-label="Zone ${c.first} 至 ${c.last}：${stateLabel[c.state]}" title="Zone ${c.first}–${c.last} · ${c.count} 个区域 · 常规区 ${c.states?.conventional||0} 个 · 已知顺序区无效空间 ${bytes(c.invalid_bytes)}"></button>`).join('');}
    $('mapNote').textContent=`${fmt(sums.total_zones)} 个主数据区 Zone · ${fmt(sums.conventional_zones||0)} 个常规区 · ${fmt(sums.empty_zones)} 个空区域 · ${fmt(sums.invalid_zones)} 个含无效数据 · ${fmt(sums.unknown_zones)} 个未知。色块是聚合逻辑地址，点击查看详情。`;
  }else{$('map').innerHTML='';mapSignature='';$('mapTime').textContent='尚未采集地图';$('mapNote').textContent='每个色块代表一组连续的逻辑 Zone。应用不会主动执行空间整理。';}
  const events=(data.history||[]).filter(e=>e.disk_id===selected&&['gc_reclaimed','gc_attempt','manual_gc'].includes(e.kind));
  $('recent').innerHTML=historyTable(events.slice(0,2));
  if(page==='history'){const merged=new Map(historyData.map(e=>[e.id,e]));for(const e of data.history||[])merged.set(e.id,e);historyData=Array.from(merged.values()).sort((a,b)=>b.at.localeCompare(a.at));}
  if(page==='history')renderHistory();
  window.ZoneSelect?.sync();
}
function historyTable(items){
  if(!items.length)return '<div class="no-record">尚未观测到符合条件的记录。后台会持续采样。</div>';
  return `<div class="table-wrap"><table><thead><tr><th>观测时间</th><th>事件</th><th>回收区段</th><th>GC 调用</th><th>说明</th></tr></thead><tbody>${items.map(e=>{
    const manual=e.kind==='manual_gc';
    const title=manual?`手动整理 · ${e.task?.scope==='zones'?'批量 '+e.task.zones.length+' 个 Zone':e.task?.scope==='zone'?'Zone '+e.task.zone:'当前硬盘'}`:({gc_reclaimed:'GC 处理活动',gc_attempt:'GC 尝试',baseline:'建立采样基线'}[e.kind]||e.kind);
    const time=e.from_at?`${clock(e.from_at,true)} — ${clock(e.to_at)}`:clock(e.at,true);
    const delta=manual?e.task?.counter_delta:e.delta;
    const note=manual?(e.task?.stage||'结果未核验'):e.kind==='gc_attempt'?'本区间 GC 处理计数未增长':e.kind==='gc_reclaimed'?'处理计数增量，不代表腾空容量或精确事件时长':e.note||'';
    return `<tr><td>${escapeHTML(time)}</td><td><span class="pill">${escapeHTML(title)}</span></td><td>${delta?`${fmt(delta.reclaimed_segments)} segments`:'—'}</td><td>${delta?`${fmt(delta.gc_calls)}（后台 ${fmt(delta.gc_thread)}）`:'—'}</td><td>${escapeHTML(note)}${manual&&e.task?.batch_results?.length?`<details><summary>逐项结果</summary>${e.task.batch_results.map(x=>`<div>Zone ${x.zone} · ${escapeHTML(x.label)}</div>`).join('')}</details>`:''}${delta&&Number.isFinite(e.valid_before)&&Number.isFinite(e.valid_after)?`<div class="record-more">有效数据 ${bytes(e.valid_before*4096)} → ${bytes(e.valid_after*4096)}（含正常读写影响）</div>`:''}</td></tr>`;
  }).join('')}</tbody></table></div>`;
}
function switchPage(value){window.ZoneSelect?.close();page=value;renderDiskChoices();$('kernelSafety').hidden=value==='logs';for(const p of ['overview','history','logs'])$(p).hidden=p!==value;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page===value));$('pageTitle').textContent={overview:'磁盘整理',history:'整理记录',logs:'服务日志'}[value];window.parent.postMessage({type:'hm-disk-page',page:value},location.origin);if(value==='history')loadHistory();if(value==='logs')loadLogs();}
async function loadHistory(){try{historyData=await request('/history');renderHistory();}catch(e){toast(e.message);}}
function renderHistory(){const filter=$('historyFilter').value;const rows=historyData.filter(e=>e.disk_id===selected&&(filter==='all'||(filter==='gc'?['gc_reclaimed','gc_attempt','manual_gc'].includes(e.kind):e.kind===filter)));historyOffset=Math.min(historyOffset,Math.max(0,Math.ceil(rows.length/20)-1)*20);$('historyList').innerHTML=historyTable(rows.slice(historyOffset,historyOffset+20));$('historyPage').textContent=`${Math.floor(historyOffset/20)+1} / ${Math.max(1,Math.ceil(rows.length/20))} · 共 ${rows.length} 条`;$('historyPrev').disabled=historyOffset===0;$('historyNext').disabled=historyOffset+20>=rows.length;}
function knownBytes(value, complete){return (complete?'':'已知 ')+bytes(value);}
function regionCapacity(value, region) {
  if(value===null||value===undefined)return '—';
  const capacity=region.capacity*512;
  const ratio=capacity>0 ? (value/capacity*100).toFixed(2).replace(/\.00$/, '')+'%' : '—';
  return `<span class="capacity-number">${bytes(value)}</span><small class="region-ratio">占区域 ${ratio}</small>`;
}
function zoneWriteHint(region) {
  if(region.type===1)return '支持随机写入，由 F2FS 管理分配';
  if(region.cond===1)return '空区，可从头写入';
  if(region.cond===14){
    if(region.invalid_bytes===null||region.invalid_bytes===undefined)return '已写满，有效性待核验';
    if(region.invalid_bytes===0)return '已写满，无无效空间';
    return region.valid_bytes>0 ? '需搬迁有效数据后整区回收' : '整区无有效数据，等待回收';
  }
  if(region.unwritten_bytes>0)return '尾部仍有可追加空间';
  return '有效性或可写状态待核验';
}
async function loadRegions(){
  const serial=++detailSerial;const key=selected;
  $('detailRows').innerHTML='<div class="no-record">正在读取区域详情…</div>';
  try{const q=new URLSearchParams({disk_id:key,first:detail.first,last:detail.last,offset:detail.offset,filter:$('regionFilter').value});const res=await request('/regions?'+q);if(serial!==detailSerial||key!==selected)return;detail.total=res.total;regionRows=res.rows;
    $('detailTitle').textContent=`Zone ${detail.first}–${detail.last} 区域详情`;$('detailTime').textContent=`采集于 ${clock(res.sampled_at,true)} · 所有容量均来自该次快照`;
    const allow=disk()?.gc_available&&!data.disks.some(x=>GC_ACTIVE.includes(x.gc_job?.state));
    $('detailRows').innerHTML=res.rows.length?`<div class="table-wrap"><table><thead><tr><th>选择</th><th>Zone</th><th>类型 / 状态</th><th>有效数据</th><th>无效数据（估算）</th><th>未写入</th><th>判定</th><th>操作</th></tr></thead><tbody>${res.rows.map(r=>`<tr><td>${allow&&eligibleZone(r)?`<input class="zone-checkbox" type="checkbox" aria-label="选择 Zone ${r.index}" data-select-zone="${r.index}" ${regionSelection.has(r.index)?'checked':''}>`:'—'}</td><td class="detail-number">${r.index}</td><td>${r.type===1?'常规写入区':r.type===2?'顺序写入区':'未知类型'}<small class="region-ratio">${r.type===1?'不受顺序写指针限制':escapeHTML(condLabel[r.cond]||'未知')}</small></td><td>${regionCapacity(r.valid_bytes,r)}</td><td>${r.type===1?'不适用':regionCapacity(r.invalid_bytes,r)}</td><td>${r.type===1?'不适用':regionCapacity(r.unwritten_bytes,r)}</td><td>${stateLabel[r.state]}${r.current?' · 当前写入区':''}<small class="region-ratio">${zoneWriteHint(r)}</small></td><td>${allow&&r.cond===14&&r.state==='invalid'&&!r.current?`<button class="text-button zone-gc" data-gc-zone="${r.index}">整理此 Zone</button>`:'—'}</td></tr>`).join('')}</tbody></table></div>`:'<div class="no-record">此范围没有符合筛选条件的区域。</div>';
    updateRegionSelection();
    $('regionPage').textContent=`${Math.floor(detail.offset/80)+1} / ${Math.max(1,Math.ceil(res.total/80))} · 共 ${res.total} 个`;$('regionPrev').disabled=detail.offset===0;$('regionNext').disabled=detail.offset+80>=res.total;
  }catch(e){if(serial===detailSerial)$('detailRows').innerHTML=`<div class="notice warning">${escapeHTML(e.message)}</div>`;}
}
function renderGC(d){
  const t=d?.gc_job, active=GC_ACTIVE.includes(t?.state);
  const visible=!!t&&!gcDismissed.has(t.id);
  $('gcProgressBox').hidden=!visible;
  $('metrics').hidden=visible;
  $('gcProgressBox').classList.toggle('gc-fading',!!t&&gcFading.has(t.id));
  $('batchOverall').hidden=!t||t.scope!=='zones';
  if(!t)return;
  if(t.scope==='zones'){
    $('batchOverallLabel').textContent=`逐项处理：${fmt(t.batch_done)} / ${t.zones.length} · 全部处理后统一核验`;
    $('batchOverallProgress').value=t.zones.length?100*(t.batch_done||0)/t.zones.length:0;
  }
  if(visible&&['done','cancelled'].includes(t.state)&&!gcAutoTimers.has(t.id)){
    gcAutoTimers.set(t.id,setTimeout(()=>{
      gcFading.add(t.id);
      if(disk()?.gc_job?.id===t.id)render();
      gcAutoTimers.set(t.id,setTimeout(()=>{
        gcDismissed.add(t.id);gcFading.delete(t.id);
        if(disk()?.gc_job?.id===t.id)render();
      },300));
    },2000));
  }
  $('gcProgressStage').textContent=`${t.scope==='zones'?'批量 '+t.zones.length+' 个 Zone':t.scope==='zone'?'Zone '+t.zone:'当前硬盘'} · ${t.stage}`;
  const phase={queued:'等待',precheck:'步骤 1/4 · 预检查',collecting:'步骤 2/4 · 整理',checkpoint:'步骤 3/4 · 提交',verifying:'步骤 4/4 · 核验',done:'任务已结束',error:'任务未完成',interrupted:'结果未核验',cancelled:'已取消'};
  $('gcProgressPhase').textContent=phase[t.state]||t.state;
  if(!active)$('gcProgress').value=t.state==='done'?100:0;else if(t.progress===null||t.progress===undefined)$('gcProgress').removeAttribute('value');else $('gcProgress').value=t.progress;
  const end=t.finished_at?Date.parse(t.finished_at):Date.now();
  const elapsed=Math.max(0,Math.floor((end-Date.parse(t.started_at))/1000));
  const segment=t.segments_total?` · 已读取 ${fmt(t.segments_done)} / ${fmt(t.segments_total)} 段`:'';
  $('gcProgressDetail').textContent=`已运行 ${elapsed} 秒 · 已完成 ${fmt(t.rounds)} 轮请求${t.scope==='zones'?` · 已处理 ${fmt(t.batch_done)} / ${t.zones.length} 个 Zone`: ''}${segment}${t.stop_requested?' · 当前请求结束后停止追加':''}`;
  const delta=t.counter_delta||t.live_delta;
  $('gcProgressCounts').textContent=`GC 处理计数增量（非腾空段数）：${fmt(delta?.reclaimed_segments)} 段${t.result?' · 观测到 '+fmt(t.result.reset_zones_observed)+' 个 Zone 写指针回退或重置':''}`;
  $('gcStop').hidden=!active||['checkpoint','verifying'].includes(t.state);
  $('gcStop').disabled=!!t.stop_requested;
  $('gcDismiss').hidden=active;
  $('gcProgressBox').classList.toggle('gc-failed',['error','interrupted'].includes(t.state));
}
function openGC(scope,zone=null){
  const d=disk();if(!d?.gc_available){toast('此设备当前不支持手动整理');return;}
  gcSelection={diskId:d.id,scope,zone,zones:scope==='zones'?[...zone]:undefined};
  $('gcTitle').textContent=scope==='zones'?`整理 ${zone.length} 个 Zone`:scope==='zone'?`整理 Zone ${zone}`:'整理当前硬盘';
  $('gcTarget').textContent=`${d.label} · ${d.device}`;
  $('gcDescription').textContent=scope==='zones'?`按顺序整理 ${zone.length} 个 Zone，每个请求后提交检查点，最后统一刷新地图核验。状态变化的 Zone 会跳过；空间不足时内核可能处理其他区域。`:scope==='zone'?'针对该 Zone 的地址范围发起一次 F2FS GC；先迁移有效数据，再核验整区是否已回收。空间不足时，内核可能继续处理其他区域。':'由 F2FS 选择合适的回收区域。达到时间预算后不再追加请求，正在执行的请求仍需等待结束。';
  $('gcBudgetRow').hidden=scope!=='disk';
  const unverified=d.kernel_safety?.status==='unknown';
  $('gcRisk').hidden=!unverified;
  $('gcRisk').textContent=unverified?'内核补丁状态尚未确认。此次整理会实际搬迁有效数据并提交检查点；断电、硬件故障或内核缺陷可能造成文件系统损坏或数据丢失。请确保重要数据已有备份。':'';
  $('startGC').textContent=unverified?'仍要开始整理':'开始整理';
  $('startGC').disabled=false;
  $('gcDialog').showModal();
}
function orderedDisks(disks, savedOrder = []) {
  const collator = new Intl.Collator('zh-Hans-CN-u-co-pinyin', {numeric:true,sensitivity:'base'});
  const rank = new Map((savedOrder || []).map((id, index) => [id, index]));
  return [...disks].sort((a,b) => {
    const ra=rank.get(a.id) ?? Infinity, rb=rank.get(b.id) ?? Infinity;
    if (ra!==rb) return ra<rb?-1:1;
    return collator.compare(a.label || a.name || '',b.label || b.name || '') || collator.compare(a.id,b.id);
  });
}
function mergeDiskOrder(visible, previous=[]) {
  const present=new Set(visible);
  return [...visible,...previous.filter(id=>!present.has(id))];
}
async function saveDiskOrder(visible) {
  const previous=[...(data.disk_order || [])];
  const next=mergeDiskOrder(visible,previous);
  if(next.join('\0')===previous.join('\0'))return;
  diskOrderSaving=true;
  $('disks').setAttribute('aria-busy','true');
  try {
    const saved=await request('/disk-order',{method:'POST',body:JSON.stringify({disk_order:next})});
    data.disk_order=saved.disk_order;
    toast('磁盘顺序已自动保存');
  } catch(e) {data.disk_order=previous;toast('排序保存失败，已恢复原顺序：'+e.message);}
  finally {diskOrderSaving=false;$('disks').removeAttribute('aria-busy');render();}
}
$('disks').addEventListener('click',e=>{if(diskDragging || diskOrderSaving || Date.now()<suppressDiskClickUntil)return;const scope=e.target.closest('[data-log-scope]');if(page==='logs'&&scope){selectLogScope(scope.dataset.logScope);return;}const el=e.target.closest('[data-disk]');if(!el)return;if(page==='logs')$('logDetail').close();selected=el.dataset.disk;historyOffset=0;logScope=selected;logOffset=0;mapSignature='';render();if(page==='history')loadHistory();if(page==='logs')loadLogs();});
document.querySelectorAll('[data-page]').forEach(b=>b.addEventListener('click',()=>switchPage(b.dataset.page)));
$('allHistory').addEventListener('click',()=>switchPage('history'));
$('interval').addEventListener('change',async()=>{const value=Number($('interval').value);$('interval').disabled=true;try{await request('/settings',{method:'POST',body:JSON.stringify({interval:value})});data.settings.interval=value;toast(value?'已保存，关闭窗口后仍会自动刷新':'已切换为手动刷新');await load();}catch(e){toast(e.message);$('interval').value=String(data.settings.interval);}finally{$('interval').disabled=false;window.ZoneSelect?.sync();}});
$('refresh').addEventListener('click',async()=>{$('refresh').disabled=true;try{await request('/refresh',{method:'POST',body:JSON.stringify({disk_id:selected})});await load();}catch(e){toast(e.message);$('refresh').disabled=false;}});
$('map').addEventListener('click',e=>{const el=e.target.closest('[data-cell]');if(!el)return;const c=disk()?.map?.cells[Number(el.dataset.cell)];if(!c)return;detail={first:c.first,last:c.last,offset:0,total:0};regionSelection.clear();$('regionFilter').value=savedRegionFilter();window.ZoneSelect?.sync();$('zoneSearch').value='';$('detail').showModal();loadRegions();});
$('closeDetail').addEventListener('click',()=>$('detail').close());
$('detail').addEventListener('click',e=>{if(e.target===$('detail')){const r=$('detail').getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)$('detail').close();}});
$('regionFilter').addEventListener('change',()=>{saveRegionFilter();detail.offset=0;loadRegions();});
$('findZone').addEventListener('click',()=>{const value=$('zoneSearch').value.trim();if(!/^\d+$/.test(value)){toast('请输入 Zone 编号');return;}const n=Number(value);detail={first:n,last:n,offset:0,total:0};$('regionFilter').value='all';window.ZoneSelect?.sync();loadRegions();});
$('zoneSearch').addEventListener('keydown',e=>{if(e.key==='Enter')$('findZone').click();});
$('regionPrev').addEventListener('click',()=>{detail.offset=Math.max(0,detail.offset-80);loadRegions();});
$('regionNext').addEventListener('click',()=>{detail.offset+=80;loadRegions();});
$('historyFilter').addEventListener('change',()=>{historyOffset=0;renderHistory();});
$('historyPrev').addEventListener('click',()=>{historyOffset=Math.max(0,historyOffset-20);renderHistory();});
$('historyNext').addEventListener('click',()=>{historyOffset+=20;renderHistory();});
$('reloadHistory').addEventListener('click',loadHistory);
function logSummary(entry) {
  const d=entry.detail||{},lines=[entry.title];
  const device=[d.disk_label||d.label,d.device].filter(Boolean).join(' · ');
  if(device)lines.push('硬盘：'+device);
  const reason={manual:'手动刷新',auto:'定时自动刷新',gc:'整理后刷新'}[d.reason];
  if(reason)lines.push('触发方式：'+reason);
  const elapsed=d.duration_seconds ?? ((Date.parse(d.finished_at)-Date.parse(d.started_at))/1000);
  if(Number.isFinite(elapsed)&&elapsed>=0)lines.push('耗时：'+elapsed.toFixed(1)+' 秒');
  if(d.result?.label||d.stage)lines.push('结果：'+(d.result?.label||d.stage));
  if(d.error)lines.push('原因：'+d.error);
  if(d.summary)lines.push('区域：'+fmt(d.summary.total_zones)+' 个，空区 '+fmt(d.summary.empty_zones)+' 个');
  const delta=d.delta||d.counter_delta;
  if(delta)lines.push('GC 调用增量：'+fmt(delta.gc_calls)+' 次；处理计数增量：'+fmt(delta.reclaimed_segments)+' 段（不等于释放空间）');
  if(d.first!==undefined)lines.push('区域范围：Zone '+d.first+'–'+d.last+'；匹配 '+fmt(d.total)+' 个');
  return lines.join('\n');
}
let logScope=null, logRequestSerial=0, logKnownDisks=[];
function logScopeParams(scope=logScope) {
  if(scope==='__all__')return {};
  return {disk_id:scope==='__service__'?'':scope};
}
function renderDiskChoices() {
  if(diskDragging || diskOrderSaving)return;
  const scope=page==='logs'?(logScope??selected):selected;
  const live=data?.disks||[];
  let html=live.map(x=>`<button draggable="false" title="拖动调整顺序，松开自动保存" aria-pressed="${x.id===scope}" class="disk ${x.id===scope?'selected':''}" data-disk="${escapeHTML(x.id)}"><img draggable="false" class="disk-icon" src="/app/hc620bind/disk/disk.svg?v=1.1.7" alt="" aria-hidden="true"><span><strong>${escapeHTML(x.label)} · ${escapeHTML(String(x.model||'').includes('HSH721414')?'HC620':x.model)}</strong><small>${escapeHTML(x.device)} · ${bytes(x.capacity)} · ${escapeHTML(x.filesystem||'F2FS')}</small></span><span class="disk-check">${x.id===scope?'●':'○'}</span></button>`).join('');
  if(page==='logs') {
    const offline=new Map(logKnownDisks.filter(d=>!live.some(x=>x.id===d.id)).map(d=>[d.id,d.label]));
    if(scope && !['__all__','__service__'].includes(scope) && !live.some(d=>d.id===scope) && !offline.has(scope))offline.set(scope,'历史硬盘');
    const choices=[['__all__','全部日志','全部硬盘与公共服务'],['__service__','公共服务','服务运行事件'],...Array.from(offline,([id,label])=>[id,label,'已离线 · 历史日志'])];
    html+=choices.map(([id,label,note])=>`<button draggable="false" class="disk log-scope-card ${id===scope?'selected':''}" data-log-scope="${escapeHTML(id)}" aria-pressed="${id===scope}"><span><strong>${escapeHTML(label)}</strong><small>${escapeHTML(note)}</small></span><span class="disk-check">${id===scope?'●':'○'}</span></button>`).join('');
  }
  $('disks').innerHTML=html;
}
function selectLogScope(scope) {
  logScope=scope;logOffset=0;$('logDetail').close();renderDiskChoices();return loadLogs();
}
function syncLogDisks(options=logKnownDisks) {
  logKnownDisks=options;
  renderDiskChoices();
}
async function loadLogs(){
  if(logScope===null)logScope=selected||'__service__';
  const serial=++logRequestSerial,scope=logScope,offset=logOffset,kind=$('logFilter').value;
  syncLogDisks();
  $('logList').innerHTML='<div class="no-record">正在读取所选范围的日志…</div>';
  $('logPrev').disabled=true;$('logNext').disabled=true;
  try{
    const res=await request('/logs?'+new URLSearchParams({kind,offset,...logScopeParams(scope)}));
    if(serial!==logRequestSerial || scope!==logScope || offset!==logOffset || kind!==$('logFilter').value)return;
    syncLogDisks(res.disk_options||[]);logTotal=res.total;
    if(logOffset && logOffset>=logTotal){logOffset=Math.max(0,Math.floor((logTotal-1)/50)*50);return loadLogs();}
    $('logList').innerHTML=res.rows.length?`<div class="table-wrap"><table><thead><tr><th>时间</th><th>事件与结果</th><th>状态</th><th></th></tr></thead><tbody>${res.rows.map(r=>`<tr><td>${clock(r.at,true)}</td><td>${escapeHTML(r.title)}</td><td><span class="pill">${({success:'成功',warning:'需检查',error:'失败',info:'信息'})[r.level]||escapeHTML(r.level)}</span></td><td><button class="text-button" data-log="${Number(r.id)}">详情 →</button></td></tr>`).join('')}</tbody></table></div>`:'<div class="no-record">所选范围暂无服务事件。</div>';
    $('logPage').textContent=`${Math.floor(logOffset/50)+1} / ${Math.max(1,Math.ceil(logTotal/50))} · 共 ${logTotal} 条`;
    $('logPrev').disabled=logOffset===0;$('logNext').disabled=logOffset+50>=logTotal;
  }catch(e){if(serial===logRequestSerial){$('logList').innerHTML=`<div class="notice warning">日志读取失败：${escapeHTML(e.message)}</div>`;$('logPage').textContent='读取失败';}}
}
$('reloadLogs').addEventListener('click',loadLogs);
$('logFilter').addEventListener('change',()=>{logOffset=0;loadLogs();});
$('logPrev').addEventListener('click',()=>{logOffset=Math.max(0,logOffset-50);loadLogs();});
$('logNext').addEventListener('click',()=>{logOffset+=50;loadLogs();});
$('logList').addEventListener('click',async e=>{const b=e.target.closest('[data-log]');if(!b)return;try{const scope=logScope;const entry=await request('/logs/detail?'+new URLSearchParams({id:b.dataset.log,...logScopeParams(scope)}));if(scope!==logScope)return;$('logTitle').textContent=entry.title;$('logTime').textContent=`${clock(entry.at,true)} · ${entry.kind} · ${entry.level}`;const raw=entry.detail.raw_statistics;const parsed={...entry.detail};delete parsed.raw_statistics;$('logResult').textContent=logSummary(entry);$('logTechnical').textContent=JSON.stringify(parsed,null,2);$('rawTitle').hidden=!raw;$('logRaw').hidden=!raw;$('logRaw').textContent=raw||'';$('exportLog').href=API+'/logs/export?'+new URLSearchParams({id:Number(entry.id),...logScopeParams(scope)});$('logDetail').showModal();}catch(err){toast(err.message);}});
$('closeLog').addEventListener('click',()=>$('logDetail').close());
$('gcDisk').addEventListener('click',()=>openGC('disk'));
$('detailRows').addEventListener('change',e=>{const el=e.target.closest('[data-select-zone]');if(!el)return;const n=Number(el.dataset.selectZone);if(el.checked){if(regionSelection.size>=256){el.checked=false;toast('每批最多选择 256 个 Zone');return;}regionSelection.add(n);}else regionSelection.delete(n);updateRegionSelection();});
$('selectPageZones').addEventListener('click',()=>{for(const r of regionRows.filter(eligibleZone)){if(regionSelection.size>=256)break;regionSelection.add(r.index);}loadRegions();});
$('clearZoneSelection').addEventListener('click',()=>{regionSelection.clear();loadRegions();});
$('batchGC').addEventListener('click',()=>{if(!regionSelection.size)return;$('detail').close();openGC('zones',[...regionSelection].sort((a,b)=>a-b));});
$('detailRows').addEventListener('click',e=>{const button=e.target.closest('[data-gc-zone]');if(!button)return;$('detail').close();openGC('zone',Number(button.dataset.gcZone));});
$('closeGC').addEventListener('click',()=>$('gcDialog').close());
$('cancelGC').addEventListener('click',()=>$('gcDialog').close());
$('startGC').addEventListener('click',async()=>{
  if(!gcSelection)return;const choice={...gcSelection};$('startGC').disabled=true;
  try{const job=await request('/gc/start',{method:'POST',body:JSON.stringify({disk_id:choice.diskId,scope:choice.scope,zone:choice.scope==='zone'?choice.zone:undefined,zones:choice.zones,seconds:Number($('gcSeconds').value)})});const d=data.disks.find(x=>x.id===choice.diskId);if(d)d.gc_job=job;$('gcDialog').close();render();clearTimeout(timer);timer=setTimeout(load,300);}
  catch(e){toast(e.message);$('startGC').disabled=false;}
});
$('gcStop').addEventListener('click',async()=>{const t=disk()?.gc_job;if(!t)return;try{await request('/gc/stop',{method:'POST',body:JSON.stringify({disk_id:selected,task_id:t.id})});t.stop_requested=true;render();toast('当前请求结束后停止追加整理，并核验结果');}catch(e){toast(e.message);}});
$('gcDismiss').addEventListener('click',()=>{const t=disk()?.gc_job;if(t)gcDismissed.add(t.id);render();});
document.addEventListener('visibilitychange',()=>{if(!document.hidden){clearTimeout(timer);load();}});
load();

// Same-origin embedding keeps the complete original map/GC frontend isolated
// from mounting selectors, while the host owns navigation and the titlebar.
window.HMDisk = {
  switchPage(value) { if (['overview','history','logs'].includes(value)) switchPage(value); },
  refresh() { return load(); }
};
window.addEventListener('message', event => {
  if(event.source!==parent || event.origin!==location.origin) return;
  if(event.data?.type==='hm-disk-page') window.HMDisk.switchPage(event.data.page);
  if(event.data?.type==='hm-disk-refresh') load();
});
window.parent.postMessage({type:'hm-disk-ready'},location.origin);

let diskPointer = null;
let diskDragPreview = null;
function moveDiskPreview(event) {
  if(diskDragPreview && diskPointer) {
    diskDragPreview.style.transform=`translate3d(${event.clientX-diskPointer.offsetX}px,${event.clientY-diskPointer.offsetY}px,0)`;
  }
}
$('disks').addEventListener('pointerdown', event => {
  const card=event.target.closest('[data-disk]');
  if(!card || diskPointer || diskOrderSaving || event.button!==0 || event.isPrimary===false)return;
  const bounds=card.getBoundingClientRect();
  diskPointer={id:event.pointerId,x:event.clientX,y:event.clientY,offsetX:event.clientX-bounds.left,offsetY:event.clientY-bounds.top,moved:false,card};
  diskDragging=true;draggedDisk=card.dataset.disk;
  orderSnapshot=[...$('disks').querySelectorAll('[data-disk]')].map(item=>item.dataset.disk);
});
$('disks').addEventListener('pointermove', event => {
  if(!diskPointer || event.pointerId!==diskPointer.id)return;
  if(!diskPointer.moved && Math.hypot(event.clientX-diskPointer.x,event.clientY-diskPointer.y)<6)return;
  const list=$('disks');
  if(!diskPointer.moved){
    diskPointer.moved=true;list.setPointerCapture(event.pointerId);
    const bounds=diskPointer.card.getBoundingClientRect();
    diskDragPreview=diskPointer.card.cloneNode(true);
    diskDragPreview.removeAttribute('data-disk');
    diskDragPreview.removeAttribute('title');
    diskDragPreview.setAttribute('aria-hidden','true');
    diskDragPreview.inert=true;
    diskDragPreview.classList.add('disk-drag-preview');
    Object.assign(diskDragPreview.style,{width:`${bounds.width}px`,minWidth:`${bounds.width}px`,maxWidth:`${bounds.width}px`,height:`${bounds.height}px`});
    document.body.append(diskDragPreview);
    document.body.classList.add('disk-drag-active');
  }
  moveDiskPreview(event);
  event.preventDefault();
  const target=document.elementFromPoint(event.clientX,event.clientY)?.closest('[data-disk]');
  const moving=[...list.querySelectorAll('[data-disk]')].find(item=>item.dataset.disk===draggedDisk);
  moving?.classList.add('dragging');
  if(target && moving && target!==moving && list.contains(target)) {
    const bounds=target.getBoundingClientRect();
    list.insertBefore(moving,event.clientX<bounds.left+bounds.width/2 ? target : target.nextSibling);
  }
  const edge=26,box=list.getBoundingClientRect();
  if(event.clientX<box.left+edge)list.scrollLeft-=18;
  if(event.clientX>box.right-edge)list.scrollLeft+=18;
});
function finishDiskPointer(event,cancelled=false) {
  if(!diskPointer || event.pointerId!==diskPointer.id)return;
  const moved=diskPointer.moved,list=$('disks');
  diskDragPreview?.remove();diskDragPreview=null;
  diskPointer.card.classList.remove('dragging');
  document.body.classList.remove('disk-drag-active');
  diskPointer=null;diskDragging=false;draggedDisk='';
  if(list.hasPointerCapture(event.pointerId))list.releasePointerCapture(event.pointerId);
  if(!moved)return;
  suppressDiskClickUntil=Date.now()+250;
  const visible=[...list.querySelectorAll('[data-disk]')].map(item=>item.dataset.disk);
  if(!cancelled && visible.join('\0')!==orderSnapshot.join('\0'))saveDiskOrder(visible);else render();
}
$('disks').addEventListener('pointerup',event=>finishDiskPointer(event));
$('disks').addEventListener('pointercancel',event=>finishDiskPointer(event,true));
$('disks').addEventListener('lostpointercapture',event=>finishDiskPointer(event,true));
window.addEventListener('pointerup',event=>finishDiskPointer(event));
window.addEventListener('blur',()=>{if(diskPointer)finishDiskPointer({pointerId:diskPointer.id},true);});
window.addEventListener('keydown',event=>{if(event.key==='Escape' && diskPointer)finishDiskPointer({pointerId:diskPointer.id},true);});
