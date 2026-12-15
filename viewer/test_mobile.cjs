// Run with node test_mobile.cjs and Chrome installed.
// Only synthetic fixtures are loaded. Use a temporary Chrome profile and no live API.
const os = require('node:os'), path = require('node:path');
const {pathToFileURL} = require('node:url');
const {spawn} = require('node:child_process'),fs=require('fs'),assert=require('node:assert/strict');
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'graph-quest-mobile-'));
process.on('exit',()=>fs.rmSync(temp,{recursive:true,force:true}));
const chrome=spawn(process.env.CHROME || 'google-chrome',['--headless','--disable-background-networking','--no-first-run','--disable-extensions','--disable-sync','--disable-gpu','--remote-debugging-pipe','--user-data-dir='+path.join(temp,'profile'),'about:blank'],{stdio:['ignore','ignore','ignore','pipe','pipe']});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
let buf='',id=0,sessionId, tasks=new Map,errors=[];
chrome.stdio[4].on('data',b=>{
 buf+=b;
 let pos;
 while((pos=buf.indexOf('\0'))>=0){
  const m=JSON.parse(buf.slice(0,pos));buf=buf.slice(pos+1);
  if(m.id){tasks.get(m.id)?.(m);tasks.delete(m.id)}
  if(m.method==='Runtime.exceptionThrown')errors.push(m.params.exceptionDetails.exception?.description);
 }
});
function c(method,params={}){return new Promise((res,rej)=>{
 tasks.set(++id,m=>m.error?rej(Error(JSON.stringify(m.error))):res(m.result));
 chrome.stdio[3].write(JSON.stringify({id,method,params,sessionId})+'\0');
})}
async function js(expression){
 const r=await c('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
 if(r.exceptionDetails) throw Error(r.exceptionDetails.exception.description);
 return r.result.value;
}
async function shot(name){if (process.env.GQ_SCREENSHOTS) { const r=await c('Page.captureScreenshot',{});fs.writeFileSync(path.join(process.env.GQ_SCREENSHOTS,name+'.png'),Buffer.from(r.data,'base64')); }}
async function tap(sel){
 const hit=await js(`(()=>{const el=document.querySelector(${JSON.stringify(sel)});if(!el)return 'missing';el.scrollIntoView({block:'nearest'});const r=el.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;const top=document.elementFromPoint(x,y);return el.contains(top)&&r.height?[{x,y}]:('covered by '+top?.outerHTML.slice(0,120))})()`);
 assert.ok(Array.isArray(hit),sel+' '+hit);
 await c('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:hit});
 await c('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
 await sleep(120);
}
const visible=sel=>js(`!!document.querySelector(${JSON.stringify(sel)})?.getClientRects().length`);
const resize=async(width,height,mobile=true)=>{await c('Emulation.setDeviceMetricsOverride',{width,height,mobile,deviceScaleFactor:1});await sleep(150)};
async function main(){
 const {targetId}=await c('Target.createTarget',{url:'about:blank'});
 sessionId=(await c('Target.attachToTarget',{targetId,flatten:true})).sessionId;
 await c('Page.enable');await c('Runtime.enable');
 await c('Emulation.setTouchEmulationEnabled',{enabled:true});
 await resize(360,780);
 const src=fs.readFileSync(path.join(__dirname,'index.html'),'utf8').replace(/<link[^>]+href="\/static[^>]+>|<script type="module" src="\/static[^>]+><\/script>/g,'').replace('<head>',`<head><script>
window.EventSource=class { addEventListener(name,cb){if(name==='backfill')setTimeout(()=>cb({data:'[]'}),40)} };
window.testSessions={};
for(const [sessionId,name,status,readOnly] of [['a','Graph Quest redesign','waiting',false],['b','Calendar integration','busy',true],['c','Jira automation','idle',false]]){
testSessions[sessionId]={sessionId,name,status,readOnly,canSend:!readOnly,engine:readOnly?'codex':'claude',cwd:'/sample/project',terminal:'tmux'}
}
window.sent=[];
window.fetch=async (path,opt={})=>{
 if(path.startsWith('/decide/')) window.decided=JSON.parse(opt.body);
 if(path.startsWith('/send/') && window.rejectSend) return new Response(JSON.stringify({error:'Session busy'}),{status:409});
 if(path.startsWith('/send/')) sent.push([path,opt.body]);
 const payload=path==='/config'?{tabs:[{id:'demo',label:'Sample addon'}],models:[{id:'claude'},{id:'codex',engine:'codex'}]}:path==='/inventory'?{sessions:testSessions,failed:[]}:path==='/chat/b'?(window.codexHistory || {items:[],linked:false}):path.startsWith('/chat/')?{items:Array.from({length:20},(_,i)=>({who:path.endsWith("/b")?"codex":"claude",ts:i,text:'Example message '+i}))}:path==='/sprites/packs.json'?{packs:[]}:[];
 return new Response(JSON.stringify(payload))
}
</script>`);
 const fixture=path.join(temp,'fixture.html'); fs.writeFileSync(fixture,src);
 await c('Page.navigate',{url:pathToFileURL(fixture).href});
 await sleep(1350);
 assert.deepEqual(errors,[]);
 await shot('inbox');

 await run();
}
const timeout=setTimeout(()=>{console.error('test timeout');chrome.kill();process.exitCode=1},30000);
main().catch(async e=>{console.error(e,errors);process.exitCode=1;await shot('failure')}).finally(()=>{clearTimeout(timeout);chrome.kill()});
async function run(){
 const page=async p=>assert.equal(await js('app.dataset.page'),p);
 await page('agents');
 await tap('#inbox summary');assert(await visible('#inbox [data-sid=c]'));
 await tap('#inbox [data-sid=a]');await page('chat');await sleep(1100);await shot('chat');
 await tap('#reply');await c('Input.insertText',{text:'Example draft'});
 await resize(360,386);await shot('keyboard');
 assert(await js('bSend.getBoundingClientRect().bottom <= innerHeight'));
 await resize(360,780);await tap('#phoneInfo');await page('details');await shot('details');
 await tap('#phoneInfo');await page('chat');
 await tap('#phoneBack');await page('agents');
 await tap('#inbox [data-sid=b]');await page('chat');await sleep(1100);await shot('readonly');
 assert(await visible('#reply'));assert(!await visible('#bAttach'));assert(!await visible('#bStop'));
 await tap('#reply'); await c('Input.insertText',{text:'Test Codex reply'});
 assert(await js('bSend.disabled')); await shot('draft');
 await js("Object.assign(testSessions.b,{status:'unknown',canSend:true,readOnly:false});pollLive().then(()=>{renderSide();renderBottom()})");
 assert.equal(await js('replyBox.value'),'Test Codex reply');
 await shot('codex');
 await js('window.rejectSend=true');await tap('#bSend');
 assert.equal(await js('replyBox.value'),'Test Codex reply');
 assert.equal(await js('document.querySelector("#chatnote").textContent'),'Session busy');
 await js('window.rejectSend=false');await tap('#bSend');assert.deepEqual(await js('sent.shift()'),['/send/b',JSON.stringify({text:'Test Codex reply'})]);
 await js("window.codexHistory={linked:true,working:true,items:[{who:'you',text:'Test Codex reply',ts:1}]}; loadChat('b',true)");
 await sleep(150);
 assert(await js('bSend.disabled'));
 await tap('#reply');await c('Input.insertText',{text:'Next draft'});
 await js("codexHistory.working=false;codexHistory.items.push({who:'codex',text:'**Final response**',ts:2});loadChat('b',true)");
 await sleep(150);
 assert.equal(await js("chatlog.querySelector('.msg.codex b').textContent"),'Final response');
 assert.equal(await js("chatlog.querySelector('.msg.codex .who').textContent"),'Codex');
 assert.equal(await js('replyBox.value'),'Next draft');
 assert(!await js('bSend.disabled'));
 await js("codexHistory.items=Array.from({length:30},(_,i)=>({who:'codex',ts:i+3,text:'Answer '+i}));loadChat('b',true)");
 await sleep(150);await js('chatlog.scrollTop=25');await sleep(150);
 await js("codexHistory.items.push({who:'codex',text:'New reply',ts:40});loadChat('b',true)");
 await sleep(150);
 assert.equal(await js('chatlog.scrollTop'),25);
 assert(await visible('#chatnew'));
 await tap('#chatnew');assert(await js('atBottom()'));
 await js("window.confirm=()=>true;codexHistory.attention='approval';codexHistory.pending={token:'single-use',name:'Run command',input:'echo hello'};loadChat('b',true)");
 await sleep(300);
 assert(await js('bSend.disabled'));
 await tap('[data-choice=accept]');
 assert.deepEqual(await js('window.decided'),{token:'single-use',decision:'accept'});
 await js("codexHistory.attention='usage';codexHistory.pending=null;loadChat('b',true)");
 await sleep(200);
 assert(!await visible('[data-choice=accept]'));
 assert(!await js('bSend.disabled'));

 await js(`window.originalFetch=fetch; window.fetch=async(path,opt)=>{
   if(path==='/resume/b'){
     testSessions.resumed={...testSessions.b,sessionId:'resumed',historyKey:'b',terminal:'kitty',canFocus:true,canResume:false,canSend:true};
     window.savedB=testSessions.b;delete testSessions.b;return new Response('{}');
   }
   if(path==='/focus/resumed'){window.focusedHost=true;return new Response('{}')}
   return originalFetch(path,opt)
 };Object.assign(testSessions.b,{terminal:'history',canResume:true,canSend:false,status:'idle'});
 codexHistory.attention='inactive';codexHistory.quietSeconds=3960;loadChat('b',true);pollLive().then(()=>renderBottom())`);
 await sleep(250);
 assert.equal(await js('document.querySelector("#codexAction").textContent'),'Resume on this host');
 await tap('#codexAction');await sleep(1500);
 assert.equal(await js('chatSid'),'resumed');
 assert.equal(await js('replyBox.value'),'Next draft');
 assert(!await js('bSend.disabled'));
 await tap('#codexAction');assert(await js('window.focusedHost'));
 await js("fetch=originalFetch;testSessions.b=savedB;delete testSessions.resumed;pollLive().then(()=>selectNode(sessions.get('b')))");
 await tap('#phoneInfo');assert(!await visible('#bCompact'));assert(!await visible('#bOpen'));await tap('#phoneInfo');await js('history.back()'); await sleep(160);await page('agents');
 await tap('#inbox [data-sid=a]');assert.equal(await js('replyBox.value'),'Example draft');
 await tap('#bSend');assert.equal(await js('sent[0][0]'),'/send/a');
 await tap('#phoneBack');await page('agents');
 await tap('#phoneNew'); await shot('sheet');await tap('#newCancel');assert(!await visible('#newpop'));
 await tap('[data-page=more]');await page('agents');assert(await visible('#phoneMenu'));await shot('menu');
 await tap('#phoneMenu button:first-child');await page('extra');assert(await visible('#demo'));
 for(const p of ['activity','map','agents']){
  await tap('#phoneNav button[data-page='+p+']');await page(p);await shot(p);
  await tap('[data-page=more]');await page(p);await c('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:12,y:90}]});
  await c('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await sleep(140);
  assert(!await visible('#phoneMenu'));await page(p);
 }
 await resize(320,560);assert.equal(await js('document.body.scrollWidth'),320);
 await resize(1366,810,false);await shot('desktop');
 await js("Object.assign(testSessions.b,{terminal:'kitty',status:'idle',canLogEnd:true,canSend:true});pollLive().then(()=>selectNode(sessions.get('b')))");
 assert.equal(await js("document.querySelector('#bEnd').textContent"),'End session, then close');
 await js("document.querySelector('#bEnd').click()");
 assert.equal(await js("document.querySelector('#bEnd').textContent"),'Confirm save and close');
 await js("Object.assign(testSessions.b,{canLogEnd:false,terminal:'history',status:'idle',canSend:false});pollLive().then(()=>selectNode(sessions.get('b')))");
 await js("window.confirm=()=>true;window.origFetch=window.fetch;window.fetch=(path,opt)=>{if(path==='/close/b'||path==='/restore/b'){testSessions.b.closed=path==='/close/b';return Promise.resolve(new Response('{}'))}return origFetch(path,opt)}");
 assert.equal(await js("document.querySelector('#quickClose').disabled"),false);
 await js("document.querySelector('#quickClose').click()");await sleep(350);
 assert.equal(await js("visibleSessions().some(s=>s.id==='b')"),false);
 await js("archives.click();selectNode(sessions.get('b'))");
 assert.equal(await js("document.querySelector('#quickClose').textContent"),'Restore to map');
 await js("document.querySelector('#quickClose').click()");await sleep(350);
 assert.equal(await js("sessions.get('b').live.closed"),false);
 assert(await visible('#side'));assert(await visible('#mapcard'));assert(!await visible('#phoneNav'));assert.deepEqual(errors,[]);
 console.log('Mobile navigation, drafts, reply routing, and desktop layout passed.');
}
