// Graph Quest map, rendered with kineviz.gl (@kineviz/gl).
//
// Built on the pattern of the official example "A thousand AI agents ship a
// release" (gl.kineviz.com, scenario-agent-dev-team), fed by live events
// instead of a script. State and panels live in index.html; this file reads
// them through window.swarm and hears every live event.
//
//   nodes      you, each session, the tools it used lately, its live subagents
//              (+ agents defined in .claude/agents when "Available agents" is on)
//   groups     a ring round each session and everything that belongs to it
//   TripLayer  an envelope flies you -> session on a prompt and back on a reply;
//              a comet flies to a tool on every call
//   NodeEffectLayer  working = orbit, your turn = pulse, a message lands = ripple
//   TextLayer  name and what it is doing now
//
// Layout is layered by distance (you on top, sessions in a row, subagents
// below), never a loose force layout.
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { GraphCanvas, TripLayer, NodeEffectLayer, TextLayer, ImageAtlasManager } from '@kineviz/gl';
import '@kineviz/gl/dist/index.css';

// kineviz.gl 0.11.1 gives a node a NEW 128px atlas cell every time its image URL changes and never
// frees one. Sprite frames swap every 170 ms, so the 4096px atlas (1024 cells) filled in about a minute:
// animation froze and nodes went blank. Patch: one cell per URL, shared by every node showing it.
// Each node keeps its own copy of the UVs because expandTexture() rescales every cache entry in place.
{
  const P = ImageAtlasManager.prototype, orig = P.setImage;
  if (!P.__perUrl) {
    P.__perUrl = true;
    P.setImage = async function (id, url) {
      const byUrl = (this.__byUrl ||= new Map());
      let p = byUrl.get(url);
      if (!p) {
        p = orig.call(this, '\u0000url:' + url, url).then((r) => { if (!r) byUrl.delete(url); return r; });
        byUrl.set(url, p);
      }
      await p;
      const r = this.cache.get('\u0000url:' + url);   // the canonical entry, already rescaled if the atlas grew
      if (!r) return null;
      const mine = { ...r };
      this.cache.set(id, mine);
      return mine;
    };
  }
}

const S = window.swarm;

const ICON_FONTS = [{
  name: 'mi',
  url: 'https://cdn.jsdelivr.net/npm/material-icons@1.13.12/iconfont/material-icons.woff2',
  fontFamily: 'MaterialIconsAgentSwarm',
  glyphMap: {
    person: 0xe7fd, terminal: 0xeb8e, bot: 0xf06c, public: 0xe80b, search: 0xe8b6, money: 0xe227,
    hub: 0xe9f4, work: 0xe8f9, music: 0xe405, edit: 0xe3c9, doc: 0xe873, build: 0xe869,
    web: 0xe894, folder: 0xe2c7, mail: 0xe158, task: 0xe2e6, book: 0xe865,
  },
}];

// Kineviz purple on the dark canvas; yellow is the one highlight (your turn).
const C = {
  you: '#ECECF0', work: '#8B7DFF', turn: '#FFD640', fail: '#FF8C26', idle: '#85878F',
  tool: '#5B5D68', toolHot: '#B9AEFF', avail: '#4A4B55', brand: '#4A36EC', shared: '#3FC1C9',
};
const SIZE = { you: 34, session: 44, agent: 32, tool: 9, avail: 10, item: 24 };
// Characters (you, sessions, agents) are drawn as the sprite alone: their disc takes the canvas
// colour so it disappears, and state shows only in the moving ring round them.
const BG = '#1C1C1C';   // the dark theme's canvas colour (sampled)
const SPRITE_ROLES = new Set(['you', 'session', 'agent']);
const SPR_SCALE = 0.16;
const SPR_REF_H = 34;      // typical character strip height (px); the scale is computed from this
const FONT = 'system-ui, "Noto Sans", sans-serif';   // the viewer's UI font
const MARK_C = { work: '#8B7DFF', turn: '#FFD640', fail: '#FF8C26', bg: '#7FA7B8' };   // = C.work / C.turn / C.fail
// Subagents hang this far below their session (clear of its 2-line name + status) and this far apart.
const AG_DOWN = 18, AG_GAP = 11;
const ITEM_UP = 6.5;      // a project item sits this far above its sessions
const NODE_R = 0.07;      // node radius per unit of size, world units (measured; kineviz.gl has no getter)   // sprite height per unit of node size, in world units (calibrated by eye)

// A session block you moved or pinned keeps its spot: anchor = where its session node sits.
// Saved in localStorage so a reload keeps the arrangement.
const anchors = new Map(Object.entries(JSON.parse(localStorage.getItem('swarmAnchors') || '{}')));
const saveAnchors = () => localStorage.setItem('swarmAnchors', JSON.stringify(Object.fromEntries(anchors)));

const agentIcon = (type) => {
  const t = (type || '').toLowerCase();
  if (/web|fetch|browser/.test(t)) return 'public';
  if (/explore|search|research/.test(t)) return 'search';
  if (/financ|money|price/.test(t)) return 'money';
  if (/kineviz|graph|data/.test(t)) return 'hub';
  if (/ops|jira|work|ticket/.test(t)) return 'work';
  if (/hobb|music|game/.test(t)) return 'music';
  if (/guide|doc/.test(t)) return 'book';
  return 'bot';
};
const toolIcon = (tool) => {
  if (tool === 'Bash') return 'terminal';
  if (tool === 'Read') return 'doc';
  if (tool === 'Edit' || tool === 'Write' || tool === 'NotebookEdit') return 'edit';
  if (tool === 'Grep' || tool === 'Glob' || tool === 'ToolSearch') return 'search';
  if (/^Web/.test(tool)) return 'public';
  if (/chrome/i.test(tool)) return 'web';
  if (tool === 'Agent' || tool === 'Task') return 'bot';
  if (tool === 'Skill') return 'book';
  return 'build';
};
const toolName = (tool) => tool.replace(/^mcp__/, '').replace(/^claude-in-chrome__/, 'chrome: ').replace(/__/g, ': ');
const toolGroup = (tool) => (/^mcp__claude-in-chrome__/.test(tool) ? 'Chrome' : /^mcp__([^_]+)/.test(tool) ? toolName(tool).split(':')[0] : tool);

const TOOLS_PER_SESSION = 6;
const TOOL_WINDOW_MS = 30 * 60e3;
const FLIGHT_S = 0.9;          // seconds a message or a call takes to land
const KEEP_TRIPS_S = 20;
const RADIUS = 0.11;            // world radius per unit of node size, for where trips start and land       // trips older than this are dropped from the layer

// ---------------------------------------------------------------- the model
// What should be on the canvas now: nodes with role, layer position, colour,
// labels; edges; groups. Pure, from window.swarm.
// Layouts. Every mode keeps the hierarchy (you -> sessions -> their tools and agents) and
// computes positions here, so trips, labels, drag and pin read one source. Kineviz edge shapes
// do the rest: orthogonal elbows for the tree, straight spokes for the radial.
//   tree    you on top, sessions in one row, agents under each (pin / move only here)
//   radial  you in the centre, sessions on a ring, agents outward; spokes never cross
//   grid    sessions wrapped in rows; you -> session lines dropped (they would cross rows)
// Auto picks by session count: a row stays readable to ~6, a ring to ~16, past that rows.
const LAYOUTS = { tree: 'Tree', radial: 'Radial', grid: 'Grid' };
const suggestLayout = (n) => (n <= 6 ? 'tree' : n <= 16 ? 'radial' : 'grid');
let layoutPick = localStorage.getItem('swarmLayout') || 'auto';
const layoutNow = () => (layoutPick === 'auto' ? suggestLayout(S.visibleSessions().length) : (LAYOUTS[layoutPick] ? layoutPick : 'tree'));

// Sessions that talk to each other, or work in the same folder, sit next to each other, so their peer line is short
// and does not run through other blocks.
function orderByPeers(list) {
  const idx = new Map(list.map((s, i) => [s.id, i])), adj = new Map();
  const link = (a, b) => { if (!adj.has(a)) adj.set(a, new Set()); adj.get(a).add(b); };
  for (const p of S.peerLinks) if (idx.has(p.from) && idx.has(p.to) && p.from !== p.to) { link(p.from, p.to); link(p.to, p.from); }
  for (const l of S.sharedLinks?.() || []) if (idx.has(l.a) && idx.has(l.b)) { link(l.a, l.b); link(l.b, l.a); }
  const byPlace = new Map();                      // same main folder = same item: keep them side by side
  for (const s of list) { const pl = S.placeOf?.(s.id)?.place; if (pl) { if (!byPlace.has(pl)) byPlace.set(pl, []); byPlace.get(pl).push(s.id); } }
  for (const ids of byPlace.values()) for (let i = 1; i < ids.length; i++) { link(ids[i - 1], ids[i]); link(ids[i], ids[i - 1]); }
  if (!adj.size) return list;
  const by = new Map(list.map((s) => [s.id, s])), seen = new Set(), out = [];
  for (const s of list) {
    if (seen.has(s.id)) continue;
    const q = [s.id]; seen.add(s.id);
    while (q.length) {
      const id = q.shift(); out.push(by.get(id));
      for (const t of [...(adj.get(id) || [])].sort((x, y) => idx.get(x) - idx.get(y))) if (!seen.has(t)) { seen.add(t); q.push(t); }
    }
  }
  return out;
}

// What should be on the canvas now: nodes with role, layer position, colour,
// labels; edges; groups. Pure, from window.swarm.
function buildModel() {
  const nodes = [], edges = [], groups = [];
  const now = Date.now();
  const mode = layoutNow();
  const list = orderByPeers(S.visibleSessions());
  const blockW = (s) => Math.max(26, Math.max(1, s.agents.size) * AG_GAP);

  // Where each session sits, plus its local frame: t = sideways, d = "down" (toward its agents).
  const place = new Map();
  let you = { x: 0, y: 11 };
  if (mode === 'radial') {
    const arc = list.map(blockW), total = arc.reduce((a, b) => a + b, 0) || 1;
    const R = Math.max(16, total / (2 * Math.PI));
    let acc = 0;
    list.forEach((s, i) => {
      const ang = Math.PI / 2 - ((acc + arc[i] / 2) / total) * 2 * Math.PI; acc += arc[i];
      const dx = Math.cos(ang), dy = Math.sin(ang);
      place.set(s.id, { cx: R * dx, cy: R * dy, t: [dy, -dx], d: [dx, dy] });
    });
    you = { x: 0, y: 0 };
  } else if (mode === 'grid') {
    const cols = Math.max(1, Math.ceil(Math.sqrt(list.length * 1.8)));
    let y = 0;
    for (let r = 0; r * cols < list.length; r++) {
      const row = list.slice(r * cols, r * cols + cols);
      const W = row.reduce((a, s) => a + blockW(s), 0);
      let left = -W / 2;
      for (const s of row) { const w = blockW(s); place.set(s.id, { cx: left + w / 2, cy: y, t: [1, 0], d: [0, -1] }); left += w; }
      y -= 16 + (row.some((s) => s.agents.size) ? AG_DOWN : 0);
    }
  } else {
    const total = list.reduce((a, s) => a + blockW(s), 0);
    let left = -total / 2;
    for (const s of list) {
      const w = blockW(s), anc = anchors.get(s.id);
      place.set(s.id, { cx: anc ? anc.x : left + w / 2, cy: anc ? anc.y : 0, t: [1, 0], d: [0, -1] });
      left += w;
    }
  }
  nodes.push({ id: 'you', role: 'you', icon: 'person', name: 'You', state: '', x: you.x, y: you.y, color: BG });

  for (const s of list) {
    const { cx, cy, t, d } = place.get(s.id);
    const at = (side, down) => ({ x: cx + t[0] * side + d[0] * down, y: cy + t[1] * side + d[1] * down });
    const sid = 's:' + s.id, st = S.stateOf(s);
    const sub = st === 'work' ? (s.doing || 'Working') : S.statusText(s);
    const pl = S.placeOf?.(s.id);
    nodes.push({ id: sid, role: 'session', icon: 'terminal', name: clip(noEmoji(S.title(s)), 64), state: mark(st) + (s.live?.host ? s.live.host + ' · ' : '') + clip(tidy(sub), 38),
                 proj: pl?.project ? pl.place : '', projName: pl?.project || '', x: cx, y: cy, color: BG, st, ref: s });
    if (mode !== 'grid') edges.push({ id: 'you|' + sid, source: 'you', target: sid, relationship: st === 'work' ? 'live' : 'org' });
    const members = [sid];

    // The tools this session (and its agents) used in the last 30 minutes, most used first.
    const counts = new Map();
    const evs = [...s.events, ...[...s.agents.values()].flatMap((a) => a.events)];
    for (const e of evs) if (e.ev === 'PreToolUse' && e.tool && e.tool !== 'SubagentHandback' && now - e.t < TOOL_WINDOW_MS) {
      const g = toolGroup(e.tool);
      const c = counts.get(g) || { n: 0, last: 0, tool: e.tool };
      c.n++; c.last = Math.max(c.last, e.t); counts.set(g, c);
    }
    const tools = [...counts.entries()].sort((a, b) => b[1].n - a[1].n).slice(0, TOOLS_PER_SESSION);
    tools.forEach(([g, c], i) => {
      const id = `t:${s.id}:${g}`;
      const hot = now - c.last < 6e3;
      const p = at(i % 2 ? 9 : -9, Math.floor(i / 2) * 2.6 - 1.2);   // two columns beside the session, label stays clear
      nodes.push({ id, role: 'tool', icon: toolIcon(c.tool), name: clip(g, 14), state: '', tool: g, calls: c.n,
                   x: p.x, y: p.y, color: hot ? C.toolHot : C.tool, sid: s.id });
      edges.push({ id: sid + '|' + id, source: sid, target: id, relationship: 'tool' });
      members.push(id);
    });

    const agents = [...s.agents.values()].sort((a, b) => a.start - b.start);
    agents.forEach((a, j) => {
      const id = 'a:' + a.id, ast = S.stateOf(a);
      const p = at((j - (agents.length - 1) / 2) * AG_GAP, AG_DOWN);
      nodes.push({ id, role: 'agent', icon: agentIcon(a.type), name: a.type,
                   state: mark(ast) + clip(tidy(a.done ? 'Done' : (a.doing || 'Starting')), 34),
                   x: p.x, y: p.y, color: BG, st: ast, ref: a, sid: s.id });
      edges.push({ id: sid + '|' + id, source: sid, target: id, relationship: a.done ? 'org' : 'live' });
      members.push(id);
    });
    groups.push({ key: s.id, members, color: st === 'work' ? C.brand : '#3A3B44' });
  }
  // Sessions that messaged each other in the last 15 minutes.
  const shownIds = new Set(nodes.map((n) => n.id)), pairs = new Set();
  for (const p of S.peerLinks) {
    const a = 's:' + p.from, b = 's:' + p.to, key = [a, b].sort().join('~');
    if (shownIds.has(a) && shownIds.has(b) && !pairs.has(key)) {
      pairs.add(key);
      edges.push({ id: 'p:' + key, source: a, target: b, relationship: 'peer' });
    }
  }
  // Project items: one per folder sessions work in, each session hangs from its folder's item (an icon
  // from /items). Sessions in the same folder meet at one item instead of a line per pair.
  const itemSids = new Map();                     // place -> Set of session ids
  const addItem = (pl, sid) => { if (!pl) return; if (!itemSids.has(pl)) itemSids.set(pl, new Set()); itemSids.get(pl).add(sid); };
  for (const s of list) { const pl = S.placeOf?.(s.id); if (pl?.project) addItem(pl.place, s.id); }
  for (const l of S.sharedLinks?.() || []) if (place.has(l.a) && place.has(l.b)) { addItem(l.place, l.a); addItem(l.place, l.b); }
  const taken = [];
  for (const [pl, sids] of [...itemSids.entries()].sort((a, b) => b[1].size - a[1].size)) {
    // Above its sessions (away from their agents), centred over them; nudged sideways off another item.
    let x = 0, y = 0;
    for (const sid of sids) { const q = place.get(sid); x += q.cx - q.d[0] * ITEM_UP; y += q.cy - q.d[1] * ITEM_UP; }
    x /= sids.size; y /= sids.size;
    const t = place.get([...sids][0]).t;
    for (let k = 1; taken.some((o) => Math.hypot(o.x - x, o.y - y) < 5) && k < 12; k++) { x += t[0] * 6 * (k % 2 ? k : -k); y += t[1] * 6 * (k % 2 ? k : -k); }
    taken.push({ x, y });
    const id = 'i:' + pl;
    nodes.push({ id, role: 'item', icon: 'folder', name: pl.split('/').pop() || pl, place: pl, state: '', x, y, color: BG, sids: [...sids] });
    for (const sid of sids) edges.push({ id: 's:' + sid + '|' + id, source: 's:' + sid, target: id, relationship: 'item' });
  }
  if (S.opts.avail) {
    // A row under everything, so they never sit on a line.
    const av = S.availableAgents(), floor = Math.min(-11, ...nodes.map((n) => n.y)) - 8;
    av.forEach((d, i) => nodes.push({ id: 'd:' + d.name, role: 'avail', icon: agentIcon(d.name), name: '+ ' + d.name, state: '',
      x: (i - (av.length - 1) / 2) * 7, y: floor, color: C.avail, ref: d }));
  }
  return { nodes, edges, groups, mode };
}
// The canvas text font has no emoji (they render as boxes), so drop them.
const noEmoji = (s) => (s || '').replace(/[\u{1F000}-\u{1FFFF}\u{2600}-\u{27BF}\u{FE0F}\u{200D}]/gu, '').trim();
const tidy = (s) => noEmoji(s).replace(/mcp__claude-in-chrome__/g, 'chrome: ').replace(/mcp__/g, '');
const clip = (s, n) => (s && s.length > n ? s.slice(0, n - 1) + '…' : s || '');
const mark = (st) => (st === 'work' ? '● ' : st === 'turn' ? '◌ ' : st === 'fail' ? '✕ ' : st === 'bg' ? '◷ ' : '');
// Sessions and agents get their label from the sprite overlay (always above the sprite, halo,
// minimum pixel size); kineviz.gl's TextLayer keeps the small nodes. Logged in kineviz-gl-notes.
const OWN_LABEL = new Set(['session', 'agent', 'item']);
const props = (n) => ({ name: n.name, state: n.state, cap: OWN_LABEL.has(n.role) ? '' : n.name, capState: OWN_LABEL.has(n.role) ? '' : n.state });
const rgb = (hex) => [1, 3, 5].map((p) => parseInt(hex.slice(p, p + 2), 16));

// --------------------------------------------------------------- the canvas
function SwarmMap({ container }) {
  const apiRef = useRef(null);
  const screenFn = useRef(null);                  // world -> page px, refreshed every overlay frame
  const [ready, setReady] = useState(false);
  const [rev, setRev] = useState(0);              // bump: effect layers re-read their filters
  const [trips, setTrips] = useState([]);         // {from, to, begin, kind}
  const shown = useRef({ nodes: new Map(), edges: new Set(), groups: new Map(), cats: new Set() });
  const model = useRef({ nodes: [], edges: [], groups: [] });
  const byId = useRef(new Map());
  const arrived = useRef(new Map());              // node id -> ms when a message landed
  const clock = useRef({ t: 0, at: performance.now() });
  // Nodes you dragged keep their spot: layout updates and trips use it.
  const dragged = useRef(new Map());              // node id -> {x, y}
  const [dragRev, setDragRev] = useState(0);
  const posOf = (n) => dragged.current.get(n.id) || n;
  const tripNow = () => clock.current.t + (performance.now() - clock.current.at) / 1000;

  // Wait for the engine, then style the relationship types once.
  useEffect(() => {
    let off = false;
    (async () => {
      while (!apiRef.current && !off) await new Promise((r) => setTimeout(r, 50));
      if (off) return;
      const api = apiRef.current;
      await api.style.setEdgeArrowVisible(false);
      await api.style.setRelationshipColor('org', '#3A3B44');
      await api.style.setRelationshipColor('live', C.work);
      await api.style.setRelationshipColor('tool', '#2E2F37');
      await api.style.setRelationshipColor('peer', '#9EA0A8');
      await api.style.setRelationshipColor('item', C.shared);
      setReady(true);
    })();
    return () => { off = true; };
  }, []);

  // Keep the canvas in step with the state: add, remove, recolour, relabel, move.
  const sync = useRef(null);
  const forceMove = useRef(false), instant = useRef(false);
  const shapeMode = useRef('');
  sync.current = async (fit) => {
    const api = apiRef.current;
    if (!api) return;
    const m = buildModel();
    model.current = m;
    if (m.mode !== shapeMode.current) {
      // A new layout: drop per-node drags from the old one, set the edge shapes, move with a tween.
      if (shapeMode.current) { dragged.current.clear(); forceMove.current = true; setDragRev((r) => r + 1); }
      shapeMode.current = m.mode;
      const hier = m.mode === 'radial' ? 'straight' : 'orthogonal';
      api.style.setEdgeRouting?.({ axis: 'vertical', cornerRadius: 0.5 });
      await api.style.setRelationshipShape('org', hier);
      await api.style.setRelationshipShape('live', hier);
      await api.style.setRelationshipShape('tool', 'straight');
      await api.style.setRelationshipShape('peer', 'curve');
      await api.style.setRelationshipShape('item', 'straight');
    }
    byId.current = new Map(m.nodes.map((n) => [n.id, n]));
    const sh = shown.current;
    const want = new Set(m.nodes.map((n) => n.id));
    const gone = [...sh.nodes.keys()].filter((id) => !want.has(id));
    if (gone.length) { await api.nodes.remove(gone); gone.forEach((id) => sh.nodes.delete(id)); }
    const fresh = m.nodes.filter((n) => !sh.nodes.has(n.id));
    if (fresh.length) {
      await api.nodes.add(fresh.map((n) => ({ id: n.id, category: `${n.role}:${n.icon}`, properties: props(n) })));
      for (const n of fresh) {
        const cat = `${n.role}:${n.icon}`;
        if (!sh.cats.has(cat)) { sh.cats.add(cat); await api.style.setCategoryIcon(cat, `mi:${n.icon}`); }
      }
      await api.style.setNodeSizes(fresh.map((n) => ({ id: n.id, size: SIZE[n.role] })));
    }
    const wantE = new Set(m.edges.map((e) => e.id + '#' + e.relationship));
    const goneE = [...sh.edges].filter((k) => !wantE.has(k));
    if (goneE.length) { await api.edges.remove(goneE.map((k) => k.split('#')[0])); goneE.forEach((k) => sh.edges.delete(k)); }
    const freshE = m.edges.filter((e) => !sh.edges.has(e.id + '#' + e.relationship));
    if (freshE.length) {
      await api.edges.add(freshE.map((e) => ({ ...e, properties: {} })));
      freshE.forEach((e) => sh.edges.add(e.id + '#' + e.relationship));
    }
    const recolour = [], relabel = [];
    let moved = fresh.length > 0 || gone.length > 0;
    for (const n of m.nodes) {
      const was = sh.nodes.get(n.id);
      if (!was || was.color !== n.color) recolour.push({ id: n.id, color: n.color });
      if (was && (was.name !== n.name || was.state !== n.state)) relabel.push({ id: n.id, properties: props(n) });
      if (was && (was.x !== n.x || was.y !== n.y)) moved = true;
      sh.nodes.set(n.id, { color: n.color, name: n.name, state: n.state, x: n.x, y: n.y });
    }
    if (recolour.length) await api.style.setNodeColors(recolour);
    if (relabel.length) await api.nodes.updateBatch(relabel);
    if (moved || forceMove.current) {
      api.layout.setTweenDuration(fresh.length === m.nodes.length || instant.current ? 0 : 700);
      forceMove.current = false;
      api.layout.setPositions(m.nodes.map((n) => { const p = posOf(n); return { id: n.id, x: p.x, y: p.y, z: 0 }; }));
    }
    // Groups: rebuild a session's ring when its members change.
    const wantG = new Map(m.groups.map((g) => [g.key, g]));
    for (const [key, g] of sh.groups) {
      const w = wantG.get(key);
      if (!w || w.members.join() !== g.members.join() || w.color !== g.color) { api.groups.dissolve(g.id); sh.groups.delete(key); }
    }
    for (const g of m.groups) if (!sh.groups.has(g.key)) {
      const id = api.groups.create(g.members, { name: g.key, color: g.color, opacity: 0.35, padding: 0.8, strokeWidth: 0.06, labelVisible: false });
      sh.groups.set(g.key, { id, members: g.members, color: g.color });
    }
    setRev((r) => r + 1);
    if (fit || (moved && fresh.length === m.nodes.length)) {
      await new Promise((r) => setTimeout(r, 300));
      await api.camera.flyToAll({ duration: fit ? 600 : 0, scale: 1.9 });
    }
  };

  // Hear the page: state ticks, toggles, selection and every live event.
  useEffect(() => {
    if (!ready) return;
    let busy = false, again = false;
    const run = async (fit) => {
      if (busy) { again = true; return; }
      busy = true;
      try { await sync.current(fit); } catch (e) { console.error('[graph-quest] sync', e); }
      busy = false;
      if (again) { again = false; run(false); }
    };
    run(true);
    const off = S.on((kind, p) => {
      if (kind === 'reset') run(true);
      else if (kind === 'tick' || kind === 'change') run(false);
      else if (kind === 'event') onEvent(p, run);
      else if (kind === 'select') focusSelected(false);
    });
    window.swarmMap = {
      api: () => apiRef.current,
      fit: () => apiRef.current?.camera.flyToAll({ duration: 600, scale: 1.9 }),
      focus: () => focusSelected(true),
      // Layout menu: 'auto' or a key of LAYOUTS. Returns what is drawn now and what Auto would pick.
      layout: () => ({ pick: layoutPick, now: layoutNow(), suggested: suggestLayout(S.visibleSessions().length), all: LAYOUTS }),
      setLayout: (pick) => { layoutPick = pick; localStorage.setItem('swarmLayout', pick); run(false); },
      pinned: (sid) => anchors.has(sid),
      // Page coordinates of a session node (scripted demos and tests drive real pointer events there).
      screenOf: (sid) => { const n = byId.current.get('s:' + sid), p = n && apiRef.current?.layout.getPosition(n.id); return p ? screenFn.current?.(p.x, p.y) : null; },
      // Pin: freeze the block where it is now. Unpin: back to the automatic row.
      pin: (sid, on) => {
        const n = byId.current.get('s:' + sid);
        if (on && n) { const p = posOf(n); anchors.set(sid, { x: p.x, y: p.y }); }
        if (!on) { anchors.delete(sid); for (const id of groupIds(sid)) dragged.current.delete(id); }
        saveAnchors(); forceMove.current = true; run(false); setDragRev((r) => r + 1);
      },
      // Move the whole block (session, its tools and agents) by a screen-pixel delta.
      moveGroup: (sid, dxPx, dyPx, done) => {
        const api = apiRef.current, n = byId.current.get('s:' + sid);
        if (!api || !n) return;
        const a = api.camera.worldToScreen({ x: 0, y: 0, z: 0 }), b = api.camera.worldToScreen({ x: 1, y: 1, z: 0 });
        if (!a || !b || a.x === b.x) return;
        const dx = dxPx / (b.x - a.x), dy = dyPx / (b.y - a.y);
        const p = anchors.get(sid) || { x: n.x, y: n.y };
        anchors.set(sid, { x: p.x + dx, y: p.y + dy });
        for (const id of groupIds(sid)) { const q = dragged.current.get(id); if (q) dragged.current.set(id, { x: q.x + dx, y: q.y + dy }); }
        instant.current = !done; forceMove.current = true; run(false);
        if (done) { saveAnchors(); setDragRev((r) => r + 1); }
      },
    };
    return off;
  }, [ready]);

  const groupIds = (sid) => model.current.nodes.filter((n) => n.id === 's:' + sid || n.sid === sid).map((n) => n.id);
  const sidOf = (id) => (id.startsWith('s:') ? id.slice(2) : byId.current.get(id)?.sid);

  // Pinned block = locked. kineviz.gl has no per-node drag lock (its pin only stops the layout),
  // so on press over a pinned node we switch the engine's drag handler off until release.
  // Window capture phase runs before the engine's own mousedown on its container.
  useEffect(() => {
    if (!ready) return;
    const ia = () => apiRef.current?.camera.interaction;
    let locked = false;
    const down = (e) => {
      const i = ia();
      if (!i?.container?.contains(e.target) || e.button !== 0) return;
      const r = i.container.getBoundingClientRect();
      const hit = i.picker?.pickNodes(e.clientX - r.left, e.clientY - r.top);
      if (hit?.type === 'node' && anchors.has(sidOf(hit.nodeId))) { i.drag.enabled = false; locked = true; }
    };
    const up = () => { if (locked) { const i = ia(); if (i) i.drag.enabled = true; locked = false; } };
    window.addEventListener('mousedown', down, true);
    window.addEventListener('mouseup', up, true);
    return () => { window.removeEventListener('mousedown', down, true); window.removeEventListener('mouseup', up, true); up(); };
  }, [ready]);
  // kineviz.gl's flyToNodes frames the nodes' centre points only: one node is a 0-size box and the
  // camera dives into the sprite. Keep the camera at least ZOOM_MIN of the fit-all distance away (~2.2x the Fit zoom).
  const ZOOM_MIN = 0.45;
  function zoomTo(ids) {
    const api = apiRef.current;
    if (!api || !ids.length) return;
    const box = api.camera.computeBBox?.(ids, 1.9);
    const all = api.camera.computeBBox?.(model.current.nodes.map((n) => n.id), 1.9);
    // offset = where the graph group sits on z (2D: camera fixed at camZ, bigger offset = closer).
    const camZ = api.camera.interaction?.graphControl?.getCamera?.()?.position.z ?? 3;
    const offset = box && all ? Math.min(box.offset, camZ - ZOOM_MIN * (camZ - all.offset)) : undefined;
    api.camera.flyToNodes(ids, { duration: 600, scale: 1.9, ...(offset ? { offset } : {}) });
  }
  function focusSelected(force) {
    const api = apiRef.current, sel = S.selected;
    if (!api || !sel) return force && api?.camera.flyToAll({ duration: 600, scale: 1.9 });
    if (!force) return;
    const ids = sel.kind === 'session' ? groupIds(sel.sid)
      : sel.kind === 'agent' ? ['a:' + sel.aid] : ['d:' + sel.name];
    zoomTo(ids);
  }

  // One live event -> maybe a trip, maybe a ripple.
  function onEvent(e, run) {
    const sid = 's:' + e.sid, aid = e.aid ? 'a:' + e.aid : null;
    const add = (from, to, kind) => setTrips((list) => {
      const t = tripNow();
      return [...list.filter((x) => t - x.begin < KEEP_TRIPS_S), { from, to, kind, begin: t }];
    });
    const land = (id) => { arrived.current.set(id, Date.now()); setTimeout(() => setRev((r) => r + 1), FLIGHT_S * 1000); };
    // Structure may change first (a new tool, a new agent); let sync run, then fly.
    run(false);
    setTimeout(() => {
      const has = (id) => byId.current.has(id);
      if (e.ev === 'PeerMessage') { const to = 's:' + e.to; if (has(sid) && has(to)) { add(sid, to, 'peer'); land(to); } }
      else if (e.ev === 'UserPromptSubmit' && has(sid)) { add('you', sid, 'prompt'); land(sid); }
      else if (e.ev === 'Stop' && has(sid)) { add(sid, 'you', 'reply'); land('you'); }
      else if (e.ev === 'PreToolUse' && e.tool && e.tool !== 'SubagentHandback') {
        const from = aid && has(aid) ? aid : sid;
        const to = `t:${e.sid}:${toolGroup(e.tool)}`;
        if (has(from) && has(to)) add(from, to, 'call');
      } else if (e.ev === 'PostToolUseFailure' && e.tool) {
        const to = aid && has(aid) ? aid : sid, from = `t:${e.sid}:${toolGroup(e.tool)}`;
        if (has(from) && has(to)) add(from, to, 'fail');
      } else if ((e.ev === 'SubagentStart' || (aid && e.ev === 'PreToolUse')) && aid && has(aid) && !seenAgent.has(aid)) {
        seenAgent.add(aid); add(sid, aid, 'prompt'); land(aid);
      } else if (e.ev === 'SubagentStop' && aid && has(aid)) { add(aid, sid, 'reply'); land(sid); }
    }, 250);
  }
  const seenAgent = useRef(new Set()).current;

  // Trips as straight paths between the two nodes' layer positions.
  const tripSpec = useMemo(() => {
    const live = trips.filter((x) => byId.current.has(x.from) && byId.current.has(x.to));
    const n = Math.max(1, live.length);
    const points = new Float32Array(n * 6), distance = new Float32Array(n * 2), start = new Uint32Array(n + 1);
    const pPath = new Uint32Array(n), pStart = new Uint32Array(n + 1), time = new Float32Array(n * 2), at = new Float32Array(n * 2);
    const pattern = new Uint32Array(n), begin = new Float64Array(n), icon = new Uint8Array(n), color = new Uint8Array(n * 3);
    const size = new Float32Array(n), orient = new Uint8Array(n), trail = new Float32Array(n);
    live.forEach((x, i) => {
      const a = byId.current.get(x.from), b = byId.current.get(x.to), pa = posOf(a), pb = posOf(b);
      const len = Math.hypot(pb.x - pa.x, pb.y - pa.y) || 0.01;
      const ux = (pb.x - pa.x) / len, uy = (pb.y - pa.y) / len;
      const ga = RADIUS * SIZE[a.role], gb = RADIUS * SIZE[b.role];
      points.set([pa.x + ux * ga, pa.y + uy * ga, 0, pb.x - ux * gb, pb.y - uy * gb, 0], i * 6);
      const d = Math.max(0.01, len - ga - gb);
      distance.set([0, d], i * 2);
      start[i + 1] = pStart[i + 1] = (i + 1) * 2;
      pPath[i] = i; pattern[i] = i; begin[i] = x.begin;
      time.set([0, x.kind === 'call' || x.kind === 'fail' ? FLIGHT_S * 0.6 : FLIGHT_S], i * 2);
      at.set([0, d], i * 2);
      const tool = x.kind === 'call' || x.kind === 'fail';
      icon[i] = tool ? 1 : 0;
      color.set(rgb(x.kind === 'reply' ? C.turn : x.kind === 'fail' ? C.fail : x.kind === 'peer' ? '#FFFFFF' : tool ? C.toolHot : C.work), i * 3);
      size[i] = tool ? 10 : 18;
      orient[i] = 1;
      trail[i] = tool ? d * 0.5 : d * 0.25;
    });
    if (!live.length) begin[0] = -1e9;  // an empty layer: one trip long gone
    else start[0] = 0;
    return {
      paths: { points, start, distance },
      patterns: { path: pPath, start: pStart, time, at },
      trips: { pattern, begin, icon, color, size, orient, trail },
      icons: ['mi:mail', { shape: 'comet' }],
    };
  }, [trips, dragRev]);

  // Optional sprites (sprites folder), drawn on our own canvas over the map (like the picker preview):
  // pixel-crisp, 60 fps positioning, frames switch on time with no engine round trip.
  // Standing when idle, battle stance while working, walk while you drag the node.
  // The engine node keeps a transparent image (hides its icon) and stays the click/drag target.
  // "You" shows you.png from the sprites folder as a normal node image, if there is one.
  const dragging = useRef(new Set());
  const youImg = useRef(false);
  useEffect(() => { fetch('/sprites/you.png').then((r) => { youImg.current = r.ok; }).catch(() => {}); }, []);
  const itemList = useRef([]);                    // item icons (/items/list.json), picked per folder
  useEffect(() => { fetch('/items/list.json').then((r) => (r.ok ? r.json() : [])).then((l) => { itemList.current = l; }).catch(() => {}); }, []);
  useEffect(() => {
    if (!ready) return;
    const BLANK = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYGBgAAAABQABDQottAAAAABJRU5ErkJggg==';
    const WALK_MS = 110, BATTLE_MS = 150;
    const FX_MS = 110, RISE_MS = 120, CAST_MS = 100, SUMMON_MS = 2600;
    const ATK_EVERY = 5200, ATK_MS = 110;                                // occasional attack while working   // summon circle, skeleton rising, parent casting
    const cv = document.createElement('canvas');
    cv.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:5';
    container.appendChild(cv);
    const ctx = cv.getContext('2d');
    const strips = new Map();                       // strip url -> HTMLImageElement
    const born = new Map();                         // node id -> first time drawn (summon / cast animations)
    const strip = (name) => {                       // by url: packs can share character names
      const url = S.sprites[name]?.url || `/sprites/${encodeURIComponent(name)}.png`;
      let im = strips.get(url);
      if (!im) { im = new Image(); im.src = url; strips.set(url, im); }
      return im.complete && im.naturalWidth ? im : null;
    };
    const imgSet = new Map();                       // node id -> url last given to the engine
    const setImg = (api, id, url) => {
      if (imgSet.get(id) === url) return;
      imgSet.set(id, url);
      api.style.setNodeImage(id, url).catch(() => {});
    };
    let raf = 0;
    const draw = () => {
      raf = requestAnimationFrame(draw);
      const api = apiRef.current, SPR = S.sprites;
      const dpr = window.devicePixelRatio || 1, W = container.clientWidth, H = container.clientHeight;
      if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, cv.width, cv.height);
      if (!api) return;
      const haveSpr = SPR && Object.keys(SPR).length > 0;
      // api.camera.worldToScreen ignores the pan/zoom group (camera sits fixed at z=3, the graph
      // group moves), so project through graphControl.object ourselves. Logged in kineviz-gl-notes.
      const gc = api.camera.interaction?.graphControl, cam = gc?.getCamera?.(), grp = gc?.object, gcv = gc?.getCanvas?.();
      if (!cam || !grp || !gcv) return;
      grp.updateMatrixWorld();
      const cr = gcv.getBoundingClientRect(), hr = container.getBoundingClientRect();
      const ox = cr.left - hr.left, oy = cr.top - hr.top, cw = gcv.clientWidth, ch = gcv.clientHeight;
      const v = cam.position.clone();
      const toScreen = (x, y) => { v.set(x, y, 0).applyMatrix4(grp.matrixWorld).project(cam); return { x: ox + (v.x + 1) / 2 * cw, y: oy + (1 - v.y) / 2 * ch }; };
      screenFn.current = (x, y) => { const q = toScreen(x, y); return { x: hr.left + q.x, y: hr.top + q.y }; };
      const o = toScreen(0, 0), u = toScreen(1, 0);
      const ppw = Math.hypot(u.x - o.x, u.y - o.y);  // screen px per world unit
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.imageSmoothingEnabled = false;
      const now = performance.now();
      for (const n of model.current.nodes) {
        if (n.role === 'you') { if (youImg.current) setImg(api, n.id, '/sprites/you.png'); continue; }
        if (n.role === 'item') {
          const L = itemList.current, p = L.length && shown.current.nodes.has(n.id) && api.layout.getPosition(n.id);
          if (!p) continue;
          setImg(api, n.id, BLANK);
          const nm = L[[...n.place].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) >>> 0, 7) % L.length];   // same folder, same item
          let im = strips.get('/items/' + nm);
          if (!im) { im = new Image(); im.src = '/items/' + encodeURIComponent(nm); strips.set('/items/' + nm, im); }
          if (!im.complete || !im.naturalWidth) continue;
          const c = toScreen(p.x, p.y), want = SIZE.item * NODE_R * 2 * ppw / Math.max(im.naturalWidth, im.naturalHeight);
          const z = want >= 1 ? Math.round(want) : want, w = im.naturalWidth * z, h = im.naturalHeight * z;
          ctx.drawImage(im, Math.round(c.x - w / 2), Math.round(c.y - h / 2), w, h);
          continue;
        }
        if ((n.role !== 'session' && n.role !== 'agent') || !n.ref || !haveSpr) continue;
        const name = S.spriteFor(n.ref, n.role === 'agent'), e = name && SPR[name];
        if (!e) continue;
        setImg(api, n.id, BLANK);
        const im = strip(name);
        if (!im) continue;
        const walking = dragging.current.has(n.id), working = n.st === 'work';
        const loop = walking ? e.walk : working ? e.battle : null;
        const k = loop ? loop[Math.floor(now / (walking ? WALK_MS : BATTLE_MS)) % loop.length] : (e.idle ?? 0);  // standing frame, default 0
        // Only what the engine is drawing right now: a node still in our model but not (or no longer)
        // on the canvas would otherwise leave a sprite with no label or ring.
        const p = shown.current.nodes.has(n.id) && api.layout.getPosition(n.id);
        if (!p) continue;
        const c = toScreen(p.x, p.y);
        // One pixel scale for every character (from a reference height, not each strip's own), so they keep
        // their native relative sizes; rounding per sprite made a 37px strip 1x and a 34px strip 2x side by side.
        // Whole-number scale when big enough so pixels stay square.
        const want = SIZE[n.role] * SPR_SCALE * ppw / SPR_REF_H;
        const z = want >= 1 ? Math.max(1, Math.round(want)) : want;
        const w = e.w * z, h = e.h * z;
        const foot = c.y + SIZE[n.role] * NODE_R * ppw - 2;   // node's bottom edge: the label starts below it
        const x = Math.round(c.x - w / 2), y = Math.round(foot - h + (walking ? -Math.abs(Math.sin(now / WALK_MS * Math.PI / 2)) * z : 0));
        // Summoning (only for manifest entries that have 'summon' / 'cast' frames, e.g. a summoner character):
        // a new subagent rises from a magic circle while its parent session plays its cast animation.
        if (!born.has(n.id)) born.set(n.id, now);
        const age = now - born.get(n.id);
        let kk = k, hide = false;
        if (working && !walking && e.atk) {          // mostly idle while working, one attack now and then (own phase per node)
          const ph = [...n.id].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) >>> 0, 7) % ATK_EVERY;
          const cyc = (now + ph) % ATK_EVERY;
          if (cyc < e.atk.length * ATK_MS) kk = e.atk[Math.floor(cyc / ATK_MS)];
        }
        if (n.role === 'agent' && e.summon && age < SUMMON_MS) {
          const FX = SPR.SummonFx, fim = FX && strip('SummonFx'), rise = FX ? FX.f * FX_MS * 0.6 : 0;
          if (fim) {
            const fk = Math.min(FX.f - 1, Math.floor(age / FX_MS)), fw = FX.w * z, fh = FX.h * z;
            ctx.save();
            ctx.globalAlpha = Math.max(0, Math.min(1, (SUMMON_MS - age) / 500));
            ctx.drawImage(fim, fk * FX.w, 0, FX.w, FX.h, Math.round(c.x - fw / 2), Math.round(foot - FX.base * z), fw, fh);
            ctx.restore();
          }
          if (age < rise) hide = true;
          else kk = e.summon[Math.min(e.summon.length - 1, Math.floor((age - rise) / RISE_MS))];
        }
        if (n.role === 'session' && e.cast) {
          for (const a of model.current.nodes) {
            const b = a.role === 'agent' && a.sid === n.ref.id && born.get(a.id);
            if (b && now - b < e.cast.length * CAST_MS) { kk = e.cast[Math.floor((now - b) / CAST_MS)]; break; }
          }
        }
        if (n.role === 'agent' && e.rise && !e.summon && age < SUMMON_MS) {
          // no rise frames in the pack: same circle, and the sprite comes up out of the ground
          const FX = SPR.SummonFx, fim = FX && strip('SummonFx'), rise = FX ? FX.f * FX_MS * 0.6 : 0;
          if (fim) {
            const fk = Math.min(FX.f - 1, Math.floor(age / FX_MS)), fw = FX.w * z, fh = FX.h * z;
            ctx.save();
            ctx.globalAlpha = Math.max(0, Math.min(1, (SUMMON_MS - age) / 500));
            ctx.drawImage(fim, fk * FX.w, 0, FX.w, FX.h, Math.round(c.x - fw / 2), Math.round(foot - FX.base * z), fw, fh);
            ctx.restore();
          }
          const p = Math.max(0, Math.min(1, (age - rise) / 600));
          if (p < 1) {
            hide = true;
            if (p > 0) {
              ctx.save(); ctx.beginPath(); ctx.rect(x - w, y - h, w * 3, foot - (y - h)); ctx.clip();
              ctx.drawImage(im, kk * e.w, 0, e.w, e.h, x, Math.round(y + h * (1 - p)), w, h);
              ctx.restore();
            }
          }
        }
        if (!hide) ctx.drawImage(im, kk * e.w, 0, e.w, e.h, x, y, w, h);
      }
      // Labels after the sprites, so no sprite ever covers them.
      const fs = Math.max(14, Math.min(22, ppw * 1.4));
      ctx.textAlign = 'center'; ctx.textBaseline = 'top'; ctx.lineJoin = 'round';
      ctx.strokeStyle = BG;
      for (const n of model.current.nodes) {
        if (!OWN_LABEL.has(n.role)) continue;
        const p = shown.current.nodes.has(n.id) && api.layout.getPosition(n.id);
        if (!p) continue;
        const c = toScreen(p.x, p.y);
        const top = c.y + SIZE[n.role] * NODE_R * ppw + 3;
        if (n.role === 'item') {                     // the folder's name under its item
          if (ppw >= 2.5) line(n.name, c.x, top, Math.max(80, 14 * ppw), `600 ${Math.max(12, fs - 4)}px ${FONT}`, C.shared, null);
          continue;
        }
        // session: the gap between its tool columns, wider when it has no tools beside it
        const hasTools = n.role === 'session' && model.current.nodes.some((t) => t.role === 'tool' && t.sid === n.ref.id);
        const maxW = Math.max(80, (n.role === 'session' ? (hasTools ? 13 : 20) : AG_GAP - 1.5) * ppw);
        const big = n.role === 'session' ? fs : fs - 1, small = big - 2;
        ctx.font = `600 ${big}px ${FONT}`;
        const rows = wrap2(n.name, maxW);
        rows.forEach((r, i) => line(r, c.x, top + i * big * 1.2, maxW, `600 ${big}px ${FONT}`, '#ECECF0', null));
        if (n.state && ppw >= 5) line(n.state, c.x, top + rows.length * big * 1.2 + 2, maxW, `${small}px ${FONT}`, '#A9ABB5', MARK_C[n.st]);
        // Context gauge under a session: bar fills toward ctxRed, grey -> amber -> red. Every turn re-reads
        // this much, so a long bar is the cost to watch (Compact in the panel shrinks it).
        const cx = n.role === 'session' && n.ref?.ctx, lvl = cx && S.ctxLevel?.(cx);
        if (lvl && ppw >= 1.5) {   // the bar shows from far out; its number only when zoomed in
          const by = top + rows.length * big * 1.2 + (n.state ? small * 1.2 + 6 : 4);
          const bw = Math.max(44, Math.min(maxW, 12 * ppw)), bh = Math.max(4, ppw * 0.35), bx = c.x - bw / 2;
          const red = n.ref.live?.ctxLimit || S.config?.ctxRed || 250e3, f = Math.min(1, cx / red);
          ctx.fillStyle = '#34353D'; ctx.fillRect(bx, by, bw, bh);
          ctx.fillStyle = S.CTX_COL[lvl]; ctx.fillRect(bx, by, bw * f, bh);
          if (ppw >= 5) line(n.ref.live?.percent != null ? `${n.ref.live.percent}% used` : `ctx ${cx >= 1e3 ? Math.round(cx / 1e3) + 'k' : cx}`, c.x, by + bh + 3, maxW, `${small - 1}px ${FONT}`, lvl === 'ok' ? '#A9ABB5' : S.CTX_COL[lvl], null);
        }
      }
    };
    // Up to two lines by words in the current font; line() puts the ellipsis on what is left over.
    const wrap2 = (text, maxW) => {
      const words = (text || '').split(/\s+/);
      let first = '';
      while (words.length && ctx.measureText(first ? first + ' ' + words[0] : words[0]).width <= maxW) first = first ? first + ' ' + words.shift() : words.shift();
      if (!first) return [text];                    // one long word: clip it
      return words.length ? [first, words.join(' ')] : [first];
    };
    // One centred line with a dark halo, clipped to maxW px; a leading state mark takes its state colour.
    const line = (text, x, y, maxW, font, color, markColor) => {
      ctx.font = font;
      let t = text;
      if (ctx.measureText(t).width > maxW) {
        while (t.length > 1 && ctx.measureText(t + '…').width > maxW) t = t.slice(0, -1);
        t = t.trimEnd() + '…';
      }
      ctx.lineWidth = 4;
      ctx.strokeText(t, x, y);
      const m = /^[●◌✕] /.test(t) && markColor ? t.slice(0, 2) : '';
      if (!m) { ctx.fillStyle = color; ctx.fillText(t, x, y); return; }
      const full = ctx.measureText(t).width, mw = ctx.measureText(m).width, left = x - full / 2;
      ctx.textAlign = 'left';
      ctx.fillStyle = markColor; ctx.fillText(m, left, y);
      ctx.fillStyle = color; ctx.fillText(t.slice(2), left + mw, y);
      ctx.textAlign = 'center';
    };
    draw();
    return () => { cancelAnimationFrame(raf); cv.remove(); };
  }, [ready]);

  // Right-click menu: kineviz.gl's menu, trimmed to Zoom to Node / Fit to Screen (no Delete or Hide:
  // the map mirrors live sessions, removing a node here means nothing), plus the session's own actions.
  const zoomRef = useRef(null);                   // latest zoomTo, for the memoised menu
  zoomRef.current = zoomTo;
  const menuAt = useRef(null);                    // pointer of the last right-click, for the rename box
  const contextMenu = useMemo(() => {
    const ses = (ctx) => { const n = ctx.type === 'node' && byId.current.get(ctx.nodeId); return n?.role === 'session' ? n.ref : null; };
    const isSes = (ctx) => !!ses(ctx);
    return {
      defaults: ['core.fitToScreen'],
      items: [
        { id: 'swarm.zoom', label: (ctx) => (ctx.selectedNodeIds?.length > 1 ? 'Zoom to Selection' : 'Zoom to Node'), icon: 'center-focus-strong',
          group: 'navigate', order: 0, visible: (ctx) => ctx.type === 'node',
          action: (ctx) => zoomRef.current?.(ctx.selectedNodeIds?.length ? ctx.selectedNodeIds : [ctx.nodeId]) },
        { id: 'swarm.rename', label: 'Rename', icon: 'tag', group: 'swarm', order: 0, visible: isSes,
          action: (ctx) => { const p = menuAt.current || ctx.screenPosition; S.renameAt(ses(ctx).id, p.x, p.y); } },
        { id: 'swarm.open', label: 'Open chat', icon: 'open-in-full', group: 'swarm', order: 1, visible: isSes,
          enabled: (ctx) => ses(ctx)?.live?.terminal === 'kitty', action: (ctx) => S.openChat(ses(ctx).id) },
        { id: 'swarm.focus', label: 'Focus chat and its tools', icon: 'center-focus-strong', group: 'swarm', order: 2, visible: isSes,
          action: (ctx) => { S.selectNode(ses(ctx)); window.swarmMap?.focus(); } },
        { id: 'swarm.end', label: () => 'End session (' + (S.endCommand || '') + ', then close)…', icon: 'close-fullscreen', group: 'swarm', order: 4,
          visible: (ctx) => isSes(ctx) && !!S.endCommand && !!ses(ctx)?.live?.canSend,
          action: (ctx) => S.armEnd(ses(ctx).id) },
        { id: 'swarm.pin', label: (ctx) => (ses(ctx) && anchors.has(ses(ctx).id) ? 'Unpin' : 'Pin here'), icon: 'push-pin', group: 'swarm', order: 3,
          visible: (ctx) => isSes(ctx) && layoutNow() === 'tree',
          action: (ctx) => { const id = ses(ctx).id; window.swarmMap?.pin(id, !anchors.has(id)); } },
      ],
    };
  }, []);

  const isSt = (n, st) => byId.current.get(n.id)?.st === st;
  const landed = (n) => Date.now() - (arrived.current.get(n.id) || 0) < 1200;

  return (
    <GraphCanvas
      container={container} apiRef={apiRef} theme="dark" is3D={false}
      nodeCloud={{ hidePin: true }} edgeCloud minimap={false} contextMenu={contextMenu} iconFonts={ICON_FONTS} pinOnDrag
      onNodeClick={(ev) => {
        const n = byId.current.get(ev.nodeId);
        if (!n) return;
        if (n.role === 'tool') return S.selectNode(n.sid && S.sessions.get(n.sid));
        S.selectNode(n.role === 'you' ? null : n.ref ? { ...n.ref, kind: n.role === 'avail' ? 'avail' : n.ref.kind } : null);
      }}
      onBackgroundClick={() => S.selectNode(null)}
      onNodeContextMenu={(ev) => { menuAt.current = { x: ev.originalEvent.clientX, y: ev.originalEvent.clientY }; }}
      onNodeDragStart={(ev) => { for (const id of ev.draggedNodeIds || [ev.nodeId]) dragging.current.add(id); }}
      onNodeDragEnd={(ev) => {
        const api = apiRef.current;
        for (const id of ev.draggedNodeIds || [ev.nodeId]) dragging.current.delete(id);
        for (const id of ev.draggedNodeIds || [ev.nodeId]) {
          if (anchors.has(sidOf(id))) continue;   // safety net: pinned nodes never record a drag
          const p = api?.layout.getPosition(id);
          if (p) dragged.current.set(id, { x: p.x, y: p.y });
        }
        setDragRev((r) => r + 1);
      }}
    >
      <TextLayer properties={['cap', 'capState']} position="bottom" scale={17} maxLength={40} />
      {ready && (
        <>
          <TripLayer {...tripSpec} band="top" onTime={(t, active) => { clock.current = { t, at: performance.now() }; window.swarmMap && (window.swarmMap.flying = active); }} />
          <NodeEffectLayer name="working" effect="orbit" radius={1.35} speed={1.1} revision={rev}
            filter={(n) => isSt(n, 'work')} color={C.work} />
          <NodeEffectLayer name="turn" effect="pulse" radius={1.45} speed={0.45} revision={rev}
            filter={(n) => isSt(n, 'turn')} color={C.turn} />
          <NodeEffectLayer name="failed" effect="pulse" radius={1.45} speed={1.4} revision={rev}
            filter={(n) => isSt(n, 'fail')} color={C.fail} />
          <NodeEffectLayer name="arrived" effect="ripple" radius={1.8} cycles={1} revision={rev}
            filter={landed} color="#ffffff" />
        </>
      )}
    </GraphCanvas>
  );
}

function App() {
  const [host, setHost] = useState(null);
  return <div ref={setHost} style={{ position: 'absolute', inset: 0 }}>{host && <SwarmMap container={host} />}</div>;
}

createRoot(document.getElementById('gl')).render(<App />);
