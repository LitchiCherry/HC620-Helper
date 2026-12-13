const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { test } = require('node:test');
function context(cards = []) {
  const ctx = vm.createContext({document: {addEventListener(){},querySelectorAll(){return cards;}},window:{},console,URL,AbortController,setTimeout});
  vm.runInContext(fs.readFileSync(require('node:path').join(__dirname,'../app/www/app.js'),'utf8'),ctx);
  vm.runInContext('originalLoadAbout=loadAbout; loadAbout=async()=>{}',ctx);
  return ctx;
}
test('refresh preserves a dirty draft without reviving cleared saved/reset drafts', () => {
  const card={dataset:{serial:'SN01'},querySelector(selector){return selector.includes('name-')?{value:'unsaved'}:selector.includes('target-')?{value:'/vol1/1000/Media'}:{checked:true};}};
  const ctx=context([card]);
  vm.runInContext('state.cardState.SN01="dirty"; captureDrafts()',ctx);
  assert.equal(vm.runInContext('state.draft.SN01.mountName',ctx),'unsaved');
  vm.runInContext('delete state.draft.SN01; state.cardState.SN01="saved"; captureDrafts()',ctx);
  assert.equal(vm.runInContext('state.draft.SN01',ctx),undefined);
  vm.runInContext('state.cardState.SN01="initial"; captureDrafts()',ctx);
  assert.equal(vm.runInContext('state.draft.SN01',ctx),undefined);
});
test('saved configuration can be reset and activated configuration can be retried',()=>{
  const buttons={'.rule-save':{},'.rule-apply':{},'.rule-reset':{}};
  const card={dataset:{serial:'SN01'},querySelector(s){return buttons[s];}};
  const ctx=context();ctx.card=card;
  vm.runInContext('state.cardState.SN01="saved"; updateCardButtons(card)',ctx);
  assert.equal(buttons['.rule-reset'].disabled,false);
  assert.equal(buttons['.rule-apply'].disabled,false);
  vm.runInContext('state.cardState.SN01="applied"; updateCardButtons(card)',ctx);
  assert.equal(buttons['.rule-apply'].disabled,false);
  vm.runInContext('state.cardState.SN01="dirty"; updateCardButtons(card)',ctx);
  assert.equal(buttons['.rule-apply'].disabled,false);
});

test('rename and mapping labels reflect active settings, not unsaved toggles',()=>{
 const ctx=context();
 let html=vm.runInContext('ruleStatusChips({enabled:true,mapEnabled:true,updatedAt:"new"},{enabled:false,mapEnabled:true,updatedAt:"old"},{updatedAt:"old",mapComplete:true})',ctx);
 assert.match(html,/改名未启用/);
 assert.match(html,/映射已启用/);
 assert.match(html,/待应用/);
 assert.doesNotMatch(html,/改名已启用/);
 html=vm.runInContext('ruleStatusChips({updatedAt:"one"},{enabled:true,mapEnabled:false,updatedAt:"one"},{updatedAt:"one",renameComplete:true})',ctx);
 assert.match(html,/改名已启用/);
 assert.match(html,/映射未启用/);
 assert.doesNotMatch(html,/待应用/);
 html=vm.runInContext('ruleStatusChips({enabled:true,updatedAt:"one"},null)',ctx);
 assert.match(html,/待应用/);
 assert.doesNotMatch(html,/改名已启用/);
});
test('theme falls back to system when embedded storage is denied',()=>{
 const ctx=context();ctx.window={localStorage:{getItem(){throw new Error('blocked');}},matchMedia(){return {matches:true};}};
 let mode='';ctx.document.body={setAttribute(key,value){mode=value;}};
 vm.runInContext('syncTheme()',ctx);
 assert.equal(mode,'dark');
 ctx.window.localStorage={getItem(){return '10';}};
 vm.runInContext('syncTheme()',ctx);
 assert.equal(mode,'light');
});

test('linked name requires both features and follows directory changes',()=>{
 const controls={".rule-name-linked":{checked:true},".rule-input[id^='name-']":{value:'Old'},".rule-input[id^='target-']":{value:'/vol1/1000/Movies/'},".rule-enabled":{checked:true},".rule-map-enabled":{checked:true}};
 const ctx=context();ctx.card={dataset:{serial:'SN'},querySelector(s){return controls[s];}};
 vm.runInContext('syncNameLink(card)',ctx);
 assert.equal(controls[".rule-input[id^='name-']"].value,'Movies');
 assert.equal(controls[".rule-input[id^='name-']"].readOnly,true);
 controls[".rule-input[id^='target-']"].value='/vol1/1000/Photos';
 vm.runInContext('syncNameLink(card)',ctx);
 assert.equal(controls[".rule-input[id^='name-']"].value,'Photos');
 controls['.rule-map-enabled'].checked=false;
 vm.runInContext('syncNameLink(card)',ctx);
 assert.equal(controls['.rule-name-linked'].disabled,true);
 assert.equal(controls['.rule-name-linked'].checked,false);
 assert.equal(controls[".rule-input[id^='name-']"].readOnly,false);
});
test('green statuses require observed matching revision and show mapping first',()=>{
 const ctx=context();
 const html=vm.runInContext('ruleStatusChips(null,{enabled:true,mapEnabled:true,updatedAt:"v1"},{updatedAt:"v1",mapComplete:true,renameComplete:false})',ctx);
 assert.match(html,/success">映射已启用/);
 assert.match(html,/pending">改名待生效/);
 assert.ok(html.indexOf('映射')<html.indexOf('改名'));
 const stale=vm.runInContext('ruleStatusChips(null,{enabled:true,mapEnabled:true,updatedAt:"v2"},{updatedAt:"v1",mapComplete:true,renameComplete:true})',ctx);
 assert.doesNotMatch(stale,/class="status-chip success"/);
});
test('direct apply saves dirty inputs before activating that exact revision',async()=>{
 const ctx=context();ctx.calls=[];ctx.card={dataset:{serial:'SN'},querySelector(){return {};}};
 vm.runInContext(`state.cardState.SN='dirty'; readRuleFromCard=()=>({serial:'SN',enabled:true,mountName:'Media'}); setCardBusy=()=>{}; setBusy=()=>{}; toast=()=>{}; loadAll=async()=>{}; request=async(path,opts)=>{calls.push([path,opts.body]);return {config:{rules:{SN:{updatedAt:'revision'}}}};};`,ctx);
 await vm.runInContext('applyRule(card)',ctx);
 assert.equal(ctx.calls[0][0],'/rules');assert.equal(ctx.calls[1][0],'/apply');
 assert.equal(ctx.calls[1][1].expectedUpdatedAt,'revision');
 assert.equal(vm.runInContext('state.cardState.SN',ctx),'applied');
});

test('module navigation retains mount tab and initializes disk workspace only once',()=>{
 const ctx=context();const nodes={};let initializations=0;
 for(const id of ['#mountTabs','#diskTabs','#diskView','#aboutView','#aboutHeading','#refreshButton','#exportLogsBtn','#lastRefresh'])nodes[id]={};
 nodes['#diskFrame']={dataset:{src:'/app/hc620bind/disk/'},getAttribute(){return this._src;},set src(value){this._src=value;initializations++;},contentWindow:{postMessage(){}}};
 const views=['devices','activity','logs'].map(name=>({id:name+'View',classList:{toggle(_,active){this.active=active;}}}));
 ctx.document.querySelector=s=>nodes[s];ctx.document.querySelectorAll=s=>s==='.view'?views:[];ctx.location={origin:'https://nas.test'};
 vm.runInContext("mountPage='activity'; switchModule('disk'); switchModule('mount')",ctx);
 assert.equal(views[1].classList.active,true);assert.equal(nodes['#diskView'].hidden,true);
 vm.runInContext("switchModule('disk')",ctx);
 assert.equal(initializations,1);assert.equal(nodes['#mountTabs'].hidden,true);
});

test('about is an explicit view and returning preserves the prior module page',()=>{
 const ctx=context();const nodes={};
 for(const id of ['#mountTabs','#diskTabs','#diskView','#aboutView','#aboutHeading','#refreshButton','#exportLogsBtn','#lastRefresh'])nodes[id]={};
 ctx.document.querySelector=s=>nodes[s];ctx.document.querySelectorAll=()=>[];
 vm.runInContext("mountPage='activity';switchModule('about')",ctx);
 assert.equal(nodes['#aboutView'].hidden,false);assert.equal(nodes['#refreshButton'].hidden,true);
 assert.equal(nodes['#diskView'].hidden,true);assert.equal(nodes['#mountTabs'].hidden,true);
 vm.runInContext("switchModule('mount')",ctx);
 assert.equal(nodes['#aboutView'].hidden,true);assert.equal(nodes['#refreshButton'].hidden,false);
 assert.equal(vm.runInContext('mountPage',ctx),'activity');
});


test('about shows independent local and GitHub versions without comparing them',async()=>{
 const ctx=context();const nodes={'#currentVersion':{},'#latestVersion':{}};
 ctx.document.querySelector=s=>nodes[s];
 vm.runInContext(`request=async path=>path==='/version'?{version:'1.0.7'}:{latestVersion:'1.0.10'}`,ctx);
 await vm.runInContext('originalLoadAbout()',ctx);
 assert.equal(nodes['#currentVersion'].textContent,'1.0.7');
 assert.equal(nodes['#latestVersion'].textContent,'1.0.10');
 vm.runInContext(`request=async path=>{if(path==='/version')return {version:'1.0.7'};throw new Error('GitHub unavailable')}`,ctx);
 await vm.runInContext('originalLoadAbout()',ctx);
 assert.equal(nodes['#currentVersion'].textContent,'1.0.7');
 assert.equal(nodes['#latestVersion'].textContent,'GitHub unavailable');
});

test('mount refresh timestamp survives navigation and failed refreshes',async()=>{
 const ctx=context(),nodes={};
 for(const id of ['#mountTabs','#diskTabs','#diskView','#aboutView','#aboutHeading','#refreshButton','#exportLogsBtn','#lastRefresh'])nodes[id]={};
 nodes['#diskFrame']={dataset:{src:'/disk/'},getAttribute(){return 'loaded'},contentWindow:{postMessage(){}}};
 ctx.document.querySelector=s=>nodes[s];ctx.document.querySelectorAll=()=>[];ctx.location={origin:'https://nas.test'};
 vm.runInContext(`renderDevices=()=>{};renderEvents=()=>{};captureDrafts=()=>{};toast=()=>{};
 request=async path=>path==='/status'?{uid:'1000',config:{rules:{}}}:path==='/devices'?{devices:[]}:{events:[]};`,ctx);
 await vm.runInContext('loadAll()',ctx);
 const first=nodes['#lastRefresh'].textContent;
 assert.match(first,/^更新于 /,'initial automatic load must show a timestamp even with no disks');
 vm.runInContext("diskStatus='磁盘状态'; switchModule('disk')",ctx);
 assert.equal(nodes['#lastRefresh'].textContent,'磁盘状态');
 vm.runInContext("switchModule('mount');switchModule('about');switchModule('mount')",ctx);
 assert.equal(nodes['#lastRefresh'].textContent,first);
 vm.runInContext("request=async()=>{throw Error('offline')}",ctx);
 await vm.runInContext('loadAll(false)',ctx);
 assert.equal(nodes['#lastRefresh'].textContent,first+' · 刷新失败');
 assert.equal(nodes['#lastRefresh'].title,'offline');
 vm.runInContext("switchModule('disk')",ctx);
 assert.equal(nodes['#lastRefresh'].textContent,'磁盘状态');assert.equal(nodes['#lastRefresh'].title,'');
 vm.runInContext("switchModule('mount')",ctx);
 assert.equal(nodes['#lastRefresh'].textContent,first+' · 刷新失败');
});

test('background mount refresh cannot overwrite disk status and is restored on return',async()=>{
 const ctx=context(),nodes={};
 for(const id of ['#mountTabs','#diskTabs','#diskView','#aboutView','#aboutHeading','#refreshButton','#exportLogsBtn','#lastRefresh'])nodes[id]={};
 nodes['#diskFrame']={getAttribute(){return 'loaded'},contentWindow:{postMessage(){}}};
 ctx.document.querySelector=s=>nodes[s];ctx.document.querySelectorAll=()=>[];ctx.location={origin:'https://nas.test'};
 vm.runInContext(`renderDevices=()=>{};renderEvents=()=>{};captureDrafts=()=>{};
 diskStatus='磁盘状态';switchModule('disk');request=async path=>path==='/status'?{config:{rules:{}}}:path==='/devices'?{devices:[]}:{events:[]};`,ctx);
 await vm.runInContext('loadAll()',ctx);
 assert.equal(nodes['#lastRefresh'].textContent,'磁盘状态');
 vm.runInContext("switchModule('mount')",ctx);
 assert.match(nodes['#lastRefresh'].textContent,/^更新于 /);
});
