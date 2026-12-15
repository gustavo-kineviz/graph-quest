// Exercise the shipped poller with promises in place of real HTTP.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const page = fs.readFileSync(__dirname + '/index.html', 'utf8');
const badge = {querySelector() { return this; }};
const sessions = new Map();
const env = vm.createContext({sessions, archives:{}, hiddenChats:new Set(), document: {getElementById: () => badge},
  now: Date.now, hhmm: String, AbortSignal, DROP_SESSION_MS: 60000,
  newSession: e => ({id:e.session, state:'idle', last:0}), layoutDirty:false,
  recs: [], live:null, selected:null, drafts:new Map(), sending:new Set(), renderSide() {}});
vm.runInContext(page.slice(page.indexOf('let streamReady ='), page.indexOf('const peerName =')) +
  '\nstreamReady=true;', env);
const snapshot = (sessions, failed=[]) => ({ok:true,json:async()=>({sessions,failed})});
(async () => {
  let resolve, requests = 0;
  env.fetch = path => path === '/cards' ? new Promise(()=>{}) :
    new Promise(done=>{ requests++; resolve=done; });
  const p = env.pollLive();
  assert.equal(env.pollLive(), p);
  assert.equal(requests,1);
  const a = {sessionId:'a',engine:'codex',status:'busy',canSend:false};
  const b = {sessionId:'b',engine:'claude',status:'idle',canSend:true};
  resolve(snapshot({a,b})); await p;
  assert.equal(sessions.size,2);
  assert.equal(sessions.get('a').state,'work');
  env.fetch = async()=>snapshot({a},['claude']);
  await env.pollLive();
  assert.equal(sessions.get('b').live.stale,true);
  assert.equal(sessions.get('b').live.canSend,false);
  assert.match(badge.textContent,/Stale/);
  env.fetch = async()=>snapshot({bad:null});
  await env.pollLive();
  assert.equal(sessions.size,2);
  env.fetch = async()=>snapshot({b});
  await env.pollLive();
  assert.equal(sessions.size,1);
  assert.match(badge.textContent,/Live/);
  const launch = {sessionId:'launch',engine:'codex',pid:42,startedAt:100,status:'unknown'};
  env.fetch = async()=>snapshot({launch});
  await env.pollLive();
  env.selected = {kind:'session',sid:'launch'};
  env.drafts.set('launch','example');
  const thread = {...launch,sessionId:'thread',status:'idle'};
  env.fetch = async()=>snapshot({thread});
  await env.pollLive();
  assert.equal(env.selected.sid,'thread');
  assert.equal(env.drafts.get('thread'),'example');
  assert(!env.drafts.has('launch'));
  env.fetch = async()=>snapshot({replacement:{...thread,sessionId:'replacement',startedAt:101}});
  await env.pollLive();
  assert(!env.drafts.has('replacement'));
  console.log('Polling passed: slow cards, overlapping calls, stale provider, invalid snapshot, recovery.');
})().catch(e=>{console.error(e);process.exitCode=1;});
