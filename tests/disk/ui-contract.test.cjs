const test=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const path=require('node:path');
const root=path.resolve(__dirname,'../../app/diskwww');const html=fs.readFileSync(path.join(root,'index.html'),'utf8');const js=fs.readFileSync(path.join(root,'app.js'),'utf8');
test('all referenced UI IDs exist',()=>{for(const match of js.matchAll(/\$\('([^']+)'\)/g))assert.ok(html.includes(`id="${match[1]}"`),match[1]);});
test('all local assets use gateway absolute URLs',()=>{for(const match of html.matchAll(/(?:src|href)="([^"]+)"/g))assert.ok(match[1].startsWith('/app/hc620bind/disk/'),match[1]);});
test('interval controls match requested choices',()=>{for(const value of ['0','300','600','1800','3600'])assert.ok(html.includes(`value="${value}"`));});
test('safe escaping handles disk metadata',()=>{assert.ok(js.includes("escapeHTML(String(x.model||'')"));assert.ok(js.includes('escapeHTML(e.message)'));assert.ok(js.includes('escapeHTML(x.id)'));});
test('zone details distinguish valid percentage from reclaimable percentage',()=>{
 const vm=require('node:vm');const ctx={};vm.createContext(ctx);
 vm.runInContext(js.slice(0,js.indexOf("$('disks').addEventListener"))+ '\nthis.helpers={regionCapacity,zoneWriteHint};',ctx);
 const r={capacity:524288,cond:14,valid_bytes:268214272,invalid_bytes:221184,unwritten_bytes:0};
 assert.match(ctx.helpers.regionCapacity(r.valid_bytes,r),/99\.92%/);
 assert.match(ctx.helpers.regionCapacity(r.invalid_bytes,r),/0\.08%/);
 assert.match(ctx.helpers.zoneWriteHint(r),/搬迁有效数据/);
 assert.match(ctx.helpers.zoneWriteHint({...r,cond:4,unwritten_bytes:4096}),/可追加/);
 assert.match(ctx.helpers.zoneWriteHint({...r,invalid_bytes:0}),/无无效空间/);
});
test('both GC modes show indeterminate kernel progress and actual scan progress',()=>{
 const vm=require('node:vm');const elements=new Map();
 const get=id=>{if(!elements.has(id))elements.set(id,{hidden:false,value:0,classList:{toggle(){}},removeAttribute(name){if(name==='value')this.value=undefined;}});return elements.get(id);};
 const ctx={document:{getElementById:get},setTimeout(){return 1;}};vm.createContext(ctx);
 vm.runInContext(js.slice(0,js.indexOf("$('disks').addEventListener"))+'\nthis.draw=renderGC;',ctx);
 for(const scope of ['disk','zone']){
  const task={id:scope,scope,zone:3390,state:'collecting',stage:'F2FS 正在整理',progress:null,started_at:new Date().toISOString(),rounds:1};
  ctx.draw({gc_job:task});assert.equal(get('gcProgressBox').hidden,false);assert.equal(get('gcProgress').value,undefined);
  ctx.draw({gc_job:{...task,state:'precheck',progress:34}});assert.equal(get('gcProgress').value,34);
  ctx.draw({gc_job:{...task,state:'done',progress:100}});assert.equal(get('gcProgress').value,100);assert.equal(get('gcStop').hidden,true);
  ctx.draw({gc_job:{...task,state:'error',progress:null}});assert.equal(get('gcProgress').value,0);
 }
});
test('conventional zones are separate from unknown and incomplete subtotals stay visible',()=>{
 const vm=require('node:vm');const ctx={};vm.createContext(ctx);
 vm.runInContext(js.slice(0,js.indexOf("$('disks').addEventListener"))+'\nthis.helpers={knownBytes,zoneWriteHint};',ctx);
 assert.equal(ctx.helpers.knownBytes(0,true),'0 B');
 assert.equal(ctx.helpers.knownBytes(1024,false),'已知 1.0 KiB');
 assert.match(ctx.helpers.zoneWriteHint({type:1}),/随机写入/);
 assert.ok(html.includes('常规区'));
});

test('completed GC fades once then restores metrics; failures remain visible',()=>{
 const vm=require('node:vm'),elements=new Map(),timers=[];
 const get=id=>{if(!elements.has(id))elements.set(id,{classList:{toggle(k,v){this[k]=v;}},removeAttribute(){}});return elements.get(id);};
 const ctx={document:{getElementById:get},setTimeout(fn,ms){timers.push({fn,ms});return timers.length;}};
 vm.createContext(ctx);vm.runInContext(js.slice(0,js.indexOf("$('disks').addEventListener"))+'\nthis.draw=renderGC;',ctx);
 const task={id:'finished',scope:'zone',zone:5,state:'done',started_at:new Date().toISOString(),rounds:1};
 ctx.draw({gc_job:task});ctx.draw({gc_job:task});
 assert.equal(timers.length,1);assert.equal(timers[0].ms,2000);assert.equal(get('metrics').hidden,true);
 timers.shift().fn();ctx.draw({gc_job:task});assert.equal(get('gcProgressBox').classList['gc-fading'],true);
 assert.equal(timers[0].ms,300);timers.shift().fn();ctx.draw({gc_job:task});
 assert.equal(get('gcProgressBox').hidden,true);assert.equal(get('metrics').hidden,false);assert.equal(timers.length,0);
 ctx.draw({gc_job:{...task,id:'failed',state:'error'}});assert.equal(get('gcProgressBox').hidden,false);assert.equal(timers.length,0);
 ctx.draw({gc_job:null});assert.equal(get('metrics').hidden,false);
});

test('region filter persists per disk and selected zones meet eligibility',()=>{
 const vm=require('node:vm'),storage=new Map(),filter={value:'invalid'};
 const ctx={document:{getElementById:()=>filter},localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)}};
 vm.createContext(ctx);vm.runInContext(js.slice(0,js.indexOf("$('disks').addEventListener"))+"\nselected='disk1';this.helpers={saveRegionFilter,savedRegionFilter,eligibleZone};",ctx);
 ctx.helpers.saveRegionFilter();assert.equal(ctx.helpers.savedRegionFilter(),'invalid');
 vm.runInContext("selected='disk2'",ctx);assert.equal(ctx.helpers.savedRegionFilter(),'all');
 vm.runInContext("selected='disk1'",ctx);assert.equal(ctx.helpers.savedRegionFilter(),'invalid');
 assert.equal(ctx.helpers.eligibleZone({type:2,cond:14,state:'invalid',current:false}),true);
 assert.equal(ctx.helpers.eligibleZone({type:2,cond:14,state:'invalid',current:true}),false);
});

test('disk names use natural numeric and Chinese pinyin ordering',()=>{
 const vm=require('node:vm'),ctx={};vm.createContext(ctx);
 vm.runInContext(js.slice(0,js.indexOf("$('disks').addEventListener"))+'\nthis.helpers={orderedDisks,mergeDiskOrder};',ctx);
 const disks=[{id:'ten',label:'10-Ext'},{id:'two',label:'2-Ext'},{id:'one',label:'1-Ext'}];
 assert.deepEqual(Array.from(ctx.helpers.orderedDisks(disks).map(d=>d.id)),['one','two','ten']);
 assert.deepEqual(Array.from(ctx.helpers.orderedDisks([{id:'b',label:'波波'},{id:'z',label:'中文'},{id:'a',label:'阿童木'}]).map(d=>d.id)),['a','b','z']);
 assert.deepEqual(Array.from(ctx.helpers.orderedDisks(disks,['two','offline','one']).map(d=>d.id)),['two','one','ten']);
 assert.deepEqual(Array.from(ctx.helpers.mergeDiskOrder(['two','one'],['offline','one','two'])),['two','one','offline']);
});
test('drag order saves immediately and rolls back on persistence failure',async()=>{
 const vm=require('node:vm'),ctx={document:{getElementById(){return {setAttribute(){},removeAttribute(){}};}}};vm.createContext(ctx);
 vm.runInContext(js.slice(0,js.indexOf("$('disks').addEventListener"))+`\nrender=()=>{};toast=()=>{};data={disk_order:['one','two']};this.save=saveDiskOrder;this.snapshot=()=>data.disk_order;`,ctx);
 let body;
 ctx.persist=async(path,options)=>{body=JSON.parse(options.body);return {disk_order:body.disk_order};};
 vm.runInContext('request=persist',ctx);
 await ctx.save(['two','one']);
 assert.deepEqual(body.disk_order,['two','one']);assert.deepEqual(Array.from(ctx.snapshot()),['two','one']);
 vm.runInContext("request=async()=>{throw Error('disk full')}",ctx);
 await ctx.save(['one','two']);assert.deepEqual(Array.from(ctx.snapshot()),['two','one']);
});

test('disk drag preview follows the grab offset and is removed on drop or cancellation',()=>{
 const vm=require('node:vm');
 const handlers={},windowHandlers={};let preview=null,saved=null,renders=0,captured=false;
 const classes=()=>({items:new Set(),add(x){this.items.add(x)},remove(x){this.items.delete(x)}});
 const card={dataset:{disk:'one'},classList:classes(),getBoundingClientRect(){return {left:10,top:20,width:220,height:52}},cloneNode(){return {style:{},classList:classes(),removeAttribute(){},setAttribute(){},remove(){preview=null}}}};
 const second={dataset:{disk:'two'},getBoundingClientRect(){return {left:240,top:20,width:220,height:52}}};
 let cards=[card,second];
 const list={addEventListener(name,fn){handlers[name]=fn},querySelectorAll(){return cards},setPointerCapture(){captured=true},hasPointerCapture(){return captured},releasePointerCapture(){captured=false},getBoundingClientRect(){return {left:0,right:600}},contains(x){return cards.includes(x)},insertBefore(node,target){cards=cards.filter(x=>x!==node);const i=cards.indexOf(target);cards.splice(i<0?cards.length:i,0,node)}};
 const body={classList:classes(),append(node){preview=node}};
 const ctx=vm.createContext({$:()=>list,document:{body,elementFromPoint(){return {closest:()=>second}}},window:{addEventListener(name,fn){windowHandlers[name]=fn}},diskOrderSaving:false,diskDragging:false,draggedDisk:'',orderSnapshot:[],suppressDiskClickUntil:0,saveDiskOrder(order){saved=order},render(){renders++},Date,Math});
 vm.runInContext(js.slice(js.indexOf('let diskPointer = null;')),ctx);
 const down={target:{closest:()=>card},pointerId:1,button:0,clientX:30,clientY:35};
 handlers.pointerdown(down);
 handlers.pointermove({...down,clientX:32,clientY:36,preventDefault(){}});
 assert.equal(preview,null,'a click must not create a preview');
 handlers.pointermove({...down,clientX:400,clientY:65,preventDefault(){}});
 assert.equal(preview.style.transform,'translate3d(380px,50px,0)');
 assert.equal(preview.style.width,'220px');assert.equal(preview.inert,true);
 assert.ok(preview.classList.items.has('disk-drag-preview'));
 handlers.pointerup({pointerId:1});
 assert.equal(preview,null);assert.equal(captured,false);assert.deepEqual(Array.from(saved),['two','one']);
 assert.equal(body.classList.items.has('disk-drag-active'),false);
 saved=null;cards=[card,second];handlers.pointerdown(down);
 handlers.pointermove({...down,clientX:400,clientY:65,preventDefault(){}});
 windowHandlers.keydown({key:'Escape'});
 assert.equal(preview,null);assert.equal(saved,null);assert.equal(renders,1);
});

test('log details explain result and duration without claiming reclaimed bytes',()=>{
 const vm=require('node:vm'),ctx=vm.createContext({fmt:n=>String(n)});
 vm.runInContext(js.slice(js.indexOf('function logSummary('),js.indexOf('async function loadLogs()'))+'this.summary=logSummary;',ctx);
 const value=ctx.summary({title:'手动整理结束',detail:{label:'1-Ext',device:'/dev/sdb',started_at:'2026-12-13T10:00:00Z',finished_at:'2026-12-13T10:01:00Z',result:{label:'未观测到 Zone 重置'},counter_delta:{gc_calls:2,reclaimed_segments:128}}});
 assert.match(value,/1-Ext · \/dev\/sdb/);assert.match(value,/耗时：60.0 秒/);
 assert.match(value,/未观测到 Zone 重置/);assert.match(value,/不等于释放空间/);
});

test('disk log scope reaches API and stale responses cannot replace a new selection',async()=>{
 const vm=require('node:vm'),nodes={disks:{},logFilter:{value:'all'},logList:{},logPage:{},logPrev:{},logNext:{}};
 const pending=[],ctx=vm.createContext({$:id=>nodes[id],data:{disks:[{id:'disk1',label:'1-Ext',device:'/dev/sdb'},{id:'disk2',label:'2-Ext',device:'/dev/sdd'}]},selected:'disk1',logOffset:0,logTotal:0,window:{},diskDragging:false,diskOrderSaving:false,page:'logs',bytes:()=>'',URLSearchParams,escapeHTML:s=>s,clock:s=>s,request:url=>new Promise(resolve=>pending.push({url,resolve}))});
 vm.runInContext(js.slice(js.indexOf('let logScope=null'),js.indexOf("$('reloadLogs').addEventListener")),ctx);
 const first=vm.runInContext('loadLogs()',ctx);
 assert.equal(new URLSearchParams(pending[0].url.split('?')[1]).get('disk_id'),'disk1');
 const second=vm.runInContext("logScope='disk2';loadLogs()",ctx);
 pending[1].resolve({total:1,rows:[{id:2,at:'now',disk:'disk2',title:'second disk result',level:'info'}],disk_options:[{id:'offline',label:'Offline disk'}]});await second;
 pending[0].resolve({total:1,rows:[{id:1,title:'stale first disk',level:'info'}]});await first;
 assert.match(nodes.logList.innerHTML,/second disk result/);assert.doesNotMatch(nodes.logList.innerHTML,/stale first disk/);
 assert.equal(vm.runInContext('logKnownDisks[0].label',ctx),'Offline disk');
 assert.equal(vm.runInContext("new URLSearchParams(logScopeParams('__service__')).toString()",ctx),'disk_id=');
 assert.equal(vm.runInContext("new URLSearchParams(logScopeParams('__all__')).toString()",ctx),'');
});

test('custom picker rebuilds its visible options when disks change',()=>{
 const vm=require('node:vm');
 const source=fs.readFileSync(path.join(root,'select.js'),'utf8');
 class Element {
  constructor(){this.children=[];this.attrs={};this.style={};this.classList={add(){},remove(){}};this.hidden=true;}
  append(...items){this.children.push(...items)} replaceChildren(){this.children=[]}
  setAttribute(k,v){this.attrs[k]=v} getAttribute(k){return this.attrs[k]} removeAttribute(k){delete this.attrs[k]}
  insertAdjacentHTML(){} addEventListener(){} focus(){}
 }
 const ctx=vm.createContext({document:{createElement:()=>new Element()},MutationObserver:class{observe(){}},Event:class{},JSON,Array});
 vm.runInContext(source.slice(source.indexOf('  const controls'),source.indexOf("  document.querySelectorAll('select')"))+'this.Picker=Picker;',ctx);
 const select={id:'disk',selectedIndex:0,options:[{value:'service',textContent:'公共服务'}],get selectedOptions(){return [this.options[this.selectedIndex]]},before(){},getAttribute(){return ''},addEventListener(){},dispatchEvent(){}};
 const picker=new ctx.Picker(select);assert.equal(picker.options.length,1);
 select.options.push({value:'disk1',textContent:'1-Ext'},{value:'disk2',textContent:'2-Ext'});select.selectedIndex=2;picker.sync();
 assert.equal(picker.options.length,3);assert.equal(picker.menu.children.length,3);assert.equal(picker.label.textContent,'2-Ext');
 assert.equal(picker.options[2].attrs['aria-selected'],'true');
 picker.choose(1);assert.equal(select.selectedIndex,1);assert.equal(picker.label.textContent,'1-Ext');
});

test('log scope is controlled only by upper cards, including offline history',()=>{
 const vm=require('node:vm'),nodes={disks:{},logDetail:{close(){}}};
 const ctx=vm.createContext({$:id=>nodes[id],diskDragging:false,diskOrderSaving:false,page:'logs',selected:'live',logScope:'offline',logOffset:50,logKnownDisks:[{id:'offline',label:'旧盘'}],data:{disks:[{id:'live',label:'在线盘',device:'/dev/sda',model:'HC620'}]},escapeHTML:s=>String(s??''),bytes:()=>'',loadLogs:()=>{}});
 vm.runInContext(js.slice(js.indexOf('function renderDiskChoices()'),js.indexOf('function syncLogDisks(')),ctx);
 vm.runInContext('renderDiskChoices()',ctx);
 assert.match(nodes.disks.innerHTML,/data-log-scope="offline" aria-pressed="true"/);
 assert.match(nodes.disks.innerHTML,/data-disk="live"/);
 assert.equal((nodes.disks.innerHTML.match(/aria-pressed="true"/g)||[]).length,1);
 assert.doesNotMatch(html,/logDiskFilter/);
 vm.runInContext("selectLogScope('__service__')",ctx);
 assert.equal(vm.runInContext('logOffset',ctx),0);
 assert.match(nodes.disks.innerHTML,/data-log-scope="__service__" aria-pressed="true"/);
 vm.runInContext("page='overview';renderDiskChoices()",ctx);
 assert.doesNotMatch(nodes.disks.innerHTML,/data-log-scope/);
});
