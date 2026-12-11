/* Colibri Code: the coding-agent view. Everything that comes from the model, a file or a command is
   shown with textContent only (never innerHTML): this page holds the token that can run shell
   commands, so a rendering bug here would be a way to run them. Icons are built with the DOM API. */
(function () {
  'use strict';
  const view = document.getElementById('view-agent');
  if (!view) return;

  const AUTO_READY = true;
  let ctl = null;             // aborts the running event poll (a new session needs a fresh one)
  const S = { undo: {}, sessions: [], beat: 0, sessionId: null, token: '', workspace: '', mode: 'build', running: false, seq: 0, cards: {}, live: null, since: 0, phase: '', model: {} };

  // ---------------------------------------------------------------- small DOM helpers
  const NS = 'http://www.w3.org/2000/svg';
  function h(tag, cls, ...kids) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    for (const k of kids) if (k != null) el.append(k.nodeType ? k : document.createTextNode(String(k)));
    return el;
  }
  function ic(name, cls) {        // an icon from the page's sprite
    const s = document.createElementNS(NS, 'svg'); s.setAttribute('class', 'ic ' + (cls || '')); s.setAttribute('aria-hidden', 'true');
    const u = document.createElementNS(NS, 'use'); u.setAttribute('href', '#i-' + name); s.append(u); return s;
  }
  function drawn(d, cls) {        // an icon of our own, from one path
    const s = document.createElementNS(NS, 'svg'); s.setAttribute('class', 'ic ' + (cls || '')); s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('aria-hidden', 'true');
    const p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); s.append(p); return s;
  }
  const FOLDER = 'M3.5 7.5a2 2 0 0 1 2-2h3.8l2 2.5h7.2a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5.5a2 2 0 0 1-2-2z';
  const WARN = 'M12 4 3 19h18zM12 10v4M12 17h.01';
  const TRASH = 'M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3';
  const sleep = ms => new Promise(res => setTimeout(res, ms));

  async function api(path, body) {
    const opt = { headers: { 'X-Colibri-UI': '1', 'Content-Type': 'application/json', 'X-Colibri-Agent': S.token } };
    if (body !== undefined) { opt.method = 'POST'; opt.body = JSON.stringify(body); }
    const r = await fetch(path, opt);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
    return data;
  }

  // ---------------------------------------------------------------- layout
  const wsInput = h('input', 'ag-ws'); wsInput.placeholder = 'Workspace folder: type a path and press Enter, or Browse'; wsInput.spellcheck = false;
  const wsHint = h('span', 'ag-ws-hint', 'Enter to use'); wsHint.hidden = true; wsHint.title = 'Press Enter to use the typed folder as the workspace (Esc puts the current one back)';
  const browseBtn = h('button', 'ag-ghost ag-browse', drawn(FOLDER, 'ic--xs'), 'Browse'); browseBtn.title = 'Pick the workspace folder from a list';
  const model = h('span', 'ag-model');
  const modelBtn = h('button', 'ag-modelbtn', model, drawn('M6 9l6 6 6-6', 'ic--xs')); modelBtn.title = 'Change the model'; modelBtn.setAttribute('aria-label', 'Change the model');
  const modelPop = h('div', 'ag-models'); modelPop.hidden = true;
  const slowChip = h('span', 'ag-slowchip', 'slow model'); slowChip.hidden = true;
  const remoteChip = h('span', 'ag-remotechip', 'model: remote'); remoteChip.hidden = true;
  const fresh = h('button', 'ag-iconbtn ag-new', ic('plus', 'ic--sm')); fresh.title = 'New session'; fresh.setAttribute('aria-label', 'New session');
  const SIDE_KEY = 'colibri.code.side';
  const narrow = () => window.innerWidth <= 900;           // there the sessions list is an overlay on top of the work
  const wantedOpen = () => { let v = window.innerWidth >= 1100; try { const x = localStorage.getItem(SIDE_KEY); if (x !== null) v = x === '1'; } catch (e) { /* no storage */ } return v; };
  let sideOpen = !narrow() && wantedOpen();               // a narrow window starts with the list closed: open, it would cover the screen
  const PANEL = 'M6 4.5h12A2.5 2.5 0 0 1 20.5 7v10a2.5 2.5 0 0 1-2.5 2.5H6A2.5 2.5 0 0 1 3.5 17V7A2.5 2.5 0 0 1 6 4.5zM9.5 4.5v15';
  const sideToggle = h('button', 'ag-iconbtn ag-side-toggle', drawn(PANEL, 'ic--sm'));
  const sessList = h('div', 'ag-sessions');
  const newBtn = h('button', 'ag-newsess', ic('plus', 'ic--xs'), 'New session');
  // the sessions sidebar collapses to a slim strip that only holds this button (and opens again from it)
  const SELECT = 'M5 3.5h14A1.5 1.5 0 0 1 20.5 5v14a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 19V5A1.5 1.5 0 0 1 5 3.5zM8 12l3 3 5-6';
  const selBtn = h('button', 'ag-iconbtn ag-side-select', drawn(SELECT, 'ic--sm')); selBtn.title = 'Select sessions to group or delete'; selBtn.setAttribute('aria-label', 'Select sessions');
  const selCount = h('span', 'ag-selbar-n', '');
  const selAll = h('button', 'ag-ghost ag-selbar-btn', 'All'), selGroup = h('button', 'ag-ghost ag-selbar-btn', 'Group…'),
        selDelete = h('button', 'ag-ghost ag-selbar-btn ag-selbar-del', drawn(TRASH, 'ic--xs'), 'Delete'), selDone = h('button', 'ag-ghost ag-selbar-btn', 'Done');
  const selBar = h('div', 'ag-selbar', selCount, selAll, selGroup, selDelete, selDone); selBar.hidden = true;
  const side = h('aside', 'ag-side', h('div', 'ag-side-head', h('div', 'ag-side-title', 'Sessions'), selBtn, sideToggle), newBtn, sessList, selBar);
  let onSideClosed = null;
  function applySide() {
    side.classList.toggle('is-open', sideOpen);
    if (!sideOpen && onSideClosed) onSideClosed();                 // a selecting mode nobody can see must not stay on
    const label = sideOpen ? 'Collapse the sessions list' : 'Show the sessions list';
    sideToggle.title = label; sideToggle.setAttribute('aria-label', label); sideToggle.setAttribute('aria-expanded', sideOpen ? 'true' : 'false');
  }
  sideToggle.onclick = () => {
    sideOpen = !sideOpen;
    if (!narrow()) { try { localStorage.setItem(SIDE_KEY, sideOpen ? '1' : '0'); } catch (e) { /* ignore */ } }      // only a wide window's choice is remembered
    applySide();
  };
  const scrim = h('div', 'ag-scrim'); scrim.onclick = () => { sideOpen = false; applySide(); };       // a click outside closes the overlay
  let wasNarrow = narrow();
  window.addEventListener('resize', () => {                 // minimising the window must not leave the list covering the screen
    const n = narrow();
    if (n !== wasNarrow) { sideOpen = n ? false : wantedOpen(); applySide(); }
    wasNarrow = n;
  });
  applySide();
  const grantChip = h('button', 'ag-grants'); grantChip.hidden = true;
  function renderGrants() {
    const n = (S.grants || []).length;
    grantChip.hidden = n === 0;
    grantChip.textContent = n + ' always-allowed  ✕';
    grantChip.title = (S.grants || []).join('\n') + '\n\nClick to ask again for all of these.';
  }
  grantChip.onclick = async () => { try { Object.assign(S, await api('/agent/grants/clear', {})); S.grants = []; renderGrants(); } catch (e) { note('error', e.message); } };
  const SKILL_IC = 'M12 3 3.5 7.5 12 12l8.5-4.5zM3.5 12 12 16.5l8.5-4.5M3.5 16.5 12 21l8.5-4.5';       // stacked layers: used by nothing else on the page
  const skillsCount = h('span', 'ag-lcount');
  const skillsBtn = h('button', 'ag-iconbtn ag-skills-btn', drawn(SKILL_IC, 'ic--sm'), skillsCount);
  skillsBtn.title = 'Skills: what Colibri Code knows for new sessions'; skillsBtn.setAttribute('aria-label', 'Skills');
  function renderSkillsBtn() { const n = S.skillCount || 0; skillsCount.textContent = n ? String(n) : ''; skillsCount.hidden = !n; }
  const head = h('div', 'ag-head', h('div', 'ag-wspill', drawn(FOLDER, 'ic--sm'), wsInput, wsHint, browseBtn), grantChip, slowChip, remoteChip, skillsBtn, modelBtn, fresh);

  const timeline = h('div', 'ag-timeline');
  const jump = h('button', 'ag-jump', 'New activity below ↓'); jump.hidden = true;
  const status = h('div', 'ag-status');

  const box = h('textarea', 'ag-input'); box.rows = 1;
  box.placeholder = 'Ask Colibri Code to work in this folder…  (Enter to send, Shift+Enter for a new line)';
  const modes = {};
  const modeBar = h('div', 'ag-modes');
  for (const [m, label, icon, tip] of [
    ['plan', 'Plan', 'bulb', 'Read-only: investigate and propose a plan'],
    ['build', 'Build', 'edit', 'Asks before every edit and command'],
    ['auto', 'Auto', 'bolt', AUTO_READY ? 'Edits and commands inside the workspace run without asking' : 'Coming next: no prompts inside the workspace']]) {
    const b = h('button', 'ag-mode ag-m-' + m, ic(icon, 'ic--xs'), label); b.title = tip; b.dataset.mode = m;
    if (m === 'auto' && !AUTO_READY) b.disabled = true;
    b.onclick = () => setMode(m);
    modes[m] = b; modeBar.append(b);
  }
  // ---- the toolbar under the box: modes | Think (+ its effort) and Search | quiet status (context, speed) | send
  // The model settings go to the server (/agent/config), change the requests the agent sends from its next step on, and are remembered.
  const BRAIN = 'M9 4a3 3 0 0 0-3 3v.3A3 3 0 0 0 4 10a3 3 0 0 0 1 2.2A3 3 0 0 0 6 17a3 3 0 0 0 3 3h0V4zM15 4a3 3 0 0 1 3 3v.3A3 3 0 0 1 20 10a3 3 0 0 1-1 2.2 3 3 0 0 1-1 4.8 3 3 0 0 1-3 3h0V4z';
  const GLOBE = 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c2.5 2.5 3.5 5.5 3.5 9s-1 6.5-3.5 9c-2.5-2.5-3.5-5.5-3.5-9s1-6.5 3.5-9z';
  const PENCIL = 'M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4';
  const CHEV = 'M7 10l5 5 5-5';
  const TICK = 'M5 12.5l4.5 4.5L19 7.5';
  const SPEED = 'M12 14l4-4M4.6 18a9 9 0 1 1 14.8 0';
  const EFFORTS = [
    { id: 'low', name: 'Low', desc: 'Brief thinking, quicker steps' },
    { id: 'high', name: 'High', desc: 'The model’s own default' },
    { id: 'xhigh', name: 'Max', desc: 'Most careful, slowest steps' }];
  const EFFORT_NAMES = { low: 'Low', high: 'High', xhigh: 'Max' };
  const thinkBtn = h('button', 'ag-opt ag-think-btn', drawn(BRAIN, 'ic--xs'), h('span', 'ag-opt-label', 'Think'));
  const effortName = h('span', 'ag-effort-name', 'High');
  const effortBtn = h('button', 'ag-effort', effortName, drawn(CHEV, 'ic--xs ag-chev'));
  effortBtn.setAttribute('aria-haspopup', 'menu'); effortBtn.setAttribute('aria-expanded', 'false');
  const effortMenu = h('div', 'ag-effort-menu'); effortMenu.hidden = true; effortMenu.setAttribute('role', 'menu');
  const thinkGroup = h('div', 'ag-split', thinkBtn, effortBtn, effortMenu);
  const searchBtn = h('button', 'ag-opt ag-search-btn', drawn(GLOBE, 'ic--xs'), h('span', 'ag-opt-label', 'Search'));
  const NS_ = 'http://www.w3.org/2000/svg';
  const ring = document.createElementNS(NS_, 'svg'); ring.setAttribute('viewBox', '0 0 16 16'); ring.setAttribute('class', 'ag-ring-ic'); ring.setAttribute('aria-hidden', 'true');
  const ringBg = document.createElementNS(NS_, 'circle'), ringFg = document.createElementNS(NS_, 'circle');
  for (const c of [ringBg, ringFg]) { c.setAttribute('cx', '8'); c.setAttribute('cy', '8'); c.setAttribute('r', '6'); }
  ringBg.setAttribute('class', 'ag-ring-bg'); ringFg.setAttribute('class', 'ag-ring-fg'); ring.append(ringBg, ringFg);
  const meterVal = h('span', 'ag-stat-val');
  const meter = h('span', 'ag-stat ag-meter', ring, meterVal); meter.hidden = true;
  const speedVal = h('span', 'ag-stat-val');
  const speedChip = h('span', 'ag-stat ag-speed', drawn(SPEED, 'ic--xs'), speedVal); speedChip.hidden = true;
  const EDIT_CHOICES = [
    { id: 'manual', name: 'Manual approve', short: 'Ask', desc: 'Ask before every edit' },
    { id: 'workspace', name: 'Only outside the workspace', short: 'Ask outside', desc: 'Edit inside the folder freely; ask for anything outside it' },
    { id: 'always', name: 'Always approve', short: 'Always', desc: 'No questions for edits, commands, web or reads, even outside the folder. Commands run with no sandbox. Still asks to delete, sudo, force-push, touch secrets or .git' }];
  const editName = h('span', 'ag-effort-name', 'Ask');
  const editsBtn = h('button', 'ag-opt ag-edits-btn', drawn(PENCIL, 'ic--xs'), h('span', 'ag-opt-label', 'Approve: '), editName, drawn(CHEV, 'ic--xs ag-chev'));
  editsBtn.setAttribute('aria-haspopup', 'menu'); editsBtn.setAttribute('aria-expanded', 'false');
  const editsMenu = h('div', 'ag-effort-menu ag-edits-menu'); editsMenu.hidden = true; editsMenu.setAttribute('role', 'menu');
  const editsGroup = h('div', 'ag-split', editsBtn, editsMenu);
  const curEdit = () => S.editPolicy || (S.mode === 'auto' ? 'workspace' : 'manual');
  function renderEdits() {
    const c = EDIT_CHOICES.find(x => x.id === curEdit()) || EDIT_CHOICES[0];
    editName.textContent = c.short; editsGroup.classList.toggle('is-on', c.id !== 'manual');
    editsBtn.disabled = S.mode === 'plan';
    editsBtn.title = S.mode === 'plan' ? 'Plan never changes files.' : 'Approve: ' + c.name + '. ' + c.desc;
    editsMenu.replaceChildren();
    for (const e of EDIT_CHOICES) {
      const row = h('button', 'ag-em-row' + (e.id === c.id ? ' is-current' : ''), drawn(TICK, 'ic--xs ag-em-tick'), h('div', 'ag-em-main', h('div', 'ag-em-title', e.name), h('div', 'ag-em-desc', e.desc)), h('span', 'ag-em-num', ''));
      row.setAttribute('role', 'menuitemradio'); row.setAttribute('aria-checked', e.id === c.id ? 'true' : 'false');
      row.onclick = async () => { closeEdits(true); try { const st = await api('/agent/edit-policy', { policy: e.id }); S.editPolicy = st.edit_policy || null; S.grants = st.grants || S.grants; renderEdits(); renderGrants(); } catch (err) { note('error', err.message); } };
      editsMenu.append(row);
    }
  }
  function closeEdits(refocus) { if (editsMenu.hidden) return; editsMenu.hidden = true; editsBtn.setAttribute('aria-expanded', 'false'); if (refocus) editsBtn.focus(); }
  editsBtn.onclick = e => { e.stopPropagation(); if (!editsMenu.hidden) return closeEdits(); renderEdits(); editsMenu.hidden = false; editsBtn.setAttribute('aria-expanded', 'true'); (editsMenu.querySelector('.is-current') || editsMenu.querySelector('.ag-em-row')).focus(); };
  editsMenu.addEventListener('keydown', e => {
    const rows = [...editsMenu.querySelectorAll('.ag-em-row')], i = rows.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeEdits(true); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); rows[(i + (e.key === 'ArrowDown' ? 1 : rows.length - 1)) % rows.length].focus(); }
    else if (e.key === 'Tab') closeEdits();
  });
  document.addEventListener('click', e => { if (!editsMenu.hidden && !editsGroup.contains(e.target)) closeEdits(); });
  const opts = h('div', 'ag-opts', thinkGroup, searchBtn, editsGroup);
  const stats = h('div', 'ag-stats', meter, speedChip);
  const send = h('button', 'ag-send', ic('up', 'ag-i-up'), ic('stop', 'ag-i-stop'), h('span', 'ag-ring'));
  // /skills: the user's own on-request skills. The picker opens above the box while the text starts with /skills; a pick becomes a chip and
  // is sent with the next message only (the server puts its text in front of the message; the page never sends skill text).
  const attachBar = h('div', 'ag-attached'); attachBar.hidden = true;
  const slashMenu = h('div', 'ag-slash-menu'); slashMenu.hidden = true; slashMenu.setAttribute('role', 'listbox'); slashMenu.setAttribute('aria-label', 'Skills you can attach');
  const composer = h('div', 'ag-composer', slashMenu, attachBar, box, h('div', 'ag-foot', modeBar, h('span', 'ag-divider'), opts, stats, send));
  const wrap = h('div', 'ag-wrap', head, timeline, jump, status, composer);
  view.append(h('div', 'ag-layout', side, scrim, wrap), modelPop);

  // ---------------------------------------------------------------- the empty state
  const emptyEl = h('div', 'ag-empty', h('div', 'ag-empty-title', 'Colibri Code'),
    h('div', 'ag-empty-sub', 'Work on a folder with your model: it reads files, edits them and runs commands on this computer, and asks before it changes anything.'));
  const chips = h('div', 'ag-chips');
  for (const text of ['Explain what this project does', 'Find and fix the failing tests', 'Add a README with usage instructions']) {
    const c = h('button', 'ag-chip', text); c.onclick = () => { box.value = text; grow(); render(); box.focus(); }; chips.append(c);
  }
  emptyEl.append(chips);
  function showEmpty() { if (!timeline.firstChild) timeline.append(emptyEl); }
  function hideEmpty() { if (emptyEl.isConnected) emptyEl.remove(); }

  // ---------------------------------------------------------------- state
  let wsDirty = false;   // the user has typed in the box: the poll must not put the server's value over it
  function grow() { box.style.height = 'auto'; box.style.height = Math.min(box.scrollHeight, 180) + 'px'; }
  // ---- /skills picker
  const SLASH = /^\/skills?(?:\s+([\s\S]*))?$/i;           // "/skills" or "/skills <part of a title>" and nothing else in the box
  const slashQuery = () => { const m = SLASH.exec(box.value.trim()); return m ? (m[1] || '').trim().toLowerCase() : null; };
  const slash = { items: [], at: 0, loaded: false, error: '' };
  const slashOpen = () => !slashMenu.hidden;
  function closeSlash() { slashMenu.hidden = true; }
  function renderAttached() {
    attachBar.replaceChildren();
    for (const a of S.attached || []) {
      const x = h('button', 'ag-attached-x', drawn('M6 6l12 12M18 6 6 18', 'ic--xs')); x.title = 'Do not attach'; x.setAttribute('aria-label', 'Do not attach ' + a.title);
      x.onclick = () => { S.attached = S.attached.filter(y => y.id !== a.id); renderAttached(); box.focus(); };
      attachBar.append(h('span', 'ag-attached-chip', drawn(SKILL_IC, 'ic--xs ag-skill-ic'), h('span', 'ag-attached-t', a.title), x));
    }
    attachBar.hidden = !(S.attached || []).length;
    attachBar.title = 'Sent with your next message only';
  }
  function slashShown() {
    const q = slashQuery(); if (q === null) return [];
    const taken = new Set((S.attached || []).map(a => a.id));
    return slash.items.filter(x => !taken.has(x.id) && (!q || (x.title || '').toLowerCase().includes(q)));
  }
  function renderSlash() {
    const q = slashQuery();
    if (q === null) return closeSlash();
    const rows = slashShown(); slash.at = Math.min(slash.at, Math.max(0, rows.length - 1));
    slashMenu.replaceChildren();
    if (slash.error) slashMenu.append(h('div', 'ag-em-empty', slash.error));
    else if (!slash.loaded) slashMenu.append(h('div', 'ag-em-empty', 'Loading…'));
    else if (!rows.length) slashMenu.append(h('div', 'ag-em-empty', slash.items.length
      ? 'No on-request skill matches “' + q + '”.'
      : 'No on-request skills yet. Open Skills (the book button) and add one with the type “On request”.'));
    rows.forEach((x, i) => {
      const row = h('button', 'ag-em-row' + (i === slash.at ? ' is-current' : ''), drawn(SKILL_IC, 'ic--xs ag-skill-ic'),
        h('div', 'ag-em-main', h('div', 'ag-em-title', x.title || x.text), h('div', 'ag-em-desc', (x.where || '') + ' · ' + (x.text || '').replace(/\s+/g, ' ').slice(0, 90))), h('span', 'ag-em-num', ''));
      row.setAttribute('role', 'option'); row.setAttribute('aria-selected', i === slash.at ? 'true' : 'false'); row.tabIndex = -1;
      row.onmousedown = ev => ev.preventDefault();           // keep the focus in the box
      row.onclick = () => pickSkill(x);
      slashMenu.append(row);
    });
    slashMenu.hidden = false;
  }
  async function openSlash() {
    renderSlash();
    try {
      const d = await api('/agent/skills');
      slash.items = [...(d.project || []).map(x => ({ ...x, where: 'this project' })), ...(d.everywhere || []).map(x => ({ ...x, where: 'everywhere' }))].filter(x => x.kind === 'request').reverse();
      slash.loaded = true; slash.error = '';
    } catch (e) { slash.error = e.message; }
    renderSlash();
  }
  function pickSkill(x) {
    S.attached = (S.attached || []); if (!S.attached.some(a => a.id === x.id)) S.attached.push({ id: x.id, title: x.title || x.text.slice(0, 40) });
    box.value = ''; grow(); closeSlash(); renderAttached(); render(); box.focus();
  }
  // returns true when the key was for the picker
  function slashKey(e) {
    if (!slashOpen() && slashQuery() === null) return false;
    if (slashQuery() === null) { closeSlash(); return false; }
    const rows = slashShown();
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeSlash(); return true; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); if (rows.length) slash.at = (slash.at + (e.key === 'ArrowDown' ? 1 : rows.length - 1)) % rows.length; renderSlash(); return true; }
    if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
      e.preventDefault();                                       // never send the literal "/skills ..." to the model
      if (rows.length) pickSkill(rows[slash.at]); return true;
    }
    return false;
  }
  function render() {
    if (!wsDirty && document.activeElement !== wsInput) wsInput.value = S.workspace || '';
    wsHint.hidden = !wsDirty;
    for (const m in modes) modes[m].classList.toggle('on', m === S.mode);
    if (editsMenu.hidden) renderEdits();
    wrap.dataset.mode = S.mode || 'build';           // the composer takes the mode's color: you see where you are as you type
    model.textContent = S.switching ? 'switching model…' : S.model && S.model.id ? S.model.id + (S.model.ctx ? ' · ' + Math.round(S.model.ctx / 1024) + 'k' : '') : 'Model';
    const typed = box.value.trim() !== '';
    slowChip.hidden = !(S.speed && S.speed.slow);
    remoteChip.hidden = !S.remote; if (S.remote) { remoteChip.textContent = 'model on ' + S.remote.host; remoteChip.title = 'The model runs on ' + S.remote.host + '. Your files and commands stay on this computer, but every prompt, including the text of files the agent reads, is sent there.'; }
    slowChip.title = !(S.speed && S.speed.slow) ? '' : (S.speed.prefill_tps ? 'This model reads prompts at about ' + Math.round(S.speed.prefill_tps) + ' tokens a second here' : 'This model is treated as slow (set by COLI_AGENT_SLOW)') + ', so Colibri Code uses shorter instructions, fewer tools and shorter tool outputs.';
    send.classList.toggle('is-stop', S.running);
    send.disabled = (!S.running && !typed) || S.switching;
    send.title = S.running ? 'Stop (Esc)' : 'Send (Enter)';
    send.setAttribute('aria-label', S.running ? 'Stop' : 'Send');
    browseBtn.disabled = wsInput.disabled = S.running || S.switching; fresh.disabled = S.running || S.switching;
  }
  // The effort menu: Low / High (Default) / Max, each with what it means and, once that effort has run, how many tokens a step it spent
  // thinking; its footer gives the measured writing speed (the same for every effort: an effort changes how long it thinks, not how fast).
  function speedText(d) {
    return d.decode_tps ? Math.round(d.decode_tps) + ' tok/s' + (d.remembered ? ' (last time)' : '') : 'not measured yet';
  }
  function renderEffortMenu() {
    const d = S.decode || {}, cur = S.effort || S.effortDefault || 'high';
    const known = S.efforts && S.efforts.length ? S.efforts : EFFORTS.map(e => e.id);
    effortMenu.replaceChildren();
    for (const e of EFFORTS.filter(x => known.includes(x.id))) {
      const per = (d.effort || {})[e.id] || {};
      const title = h('div', 'ag-em-title', e.name);
      if (e.id === (S.effortDefault || 'high')) title.append(h('span', 'ag-em-badge', 'Default'));
      const row = h('button', 'ag-em-row' + (e.id === cur ? ' is-current' : ''), drawn(TICK, 'ic--xs ag-em-tick'),
        h('div', 'ag-em-main', title, h('div', 'ag-em-desc', e.desc)),
        h('span', 'ag-em-num', per.think_tokens_per_step != null ? '~' + per.think_tokens_per_step + ' tok/step' : ''));
      row.dataset.effort = e.id; row.setAttribute('role', 'menuitemradio'); row.setAttribute('aria-checked', e.id === cur ? 'true' : 'false');
      if (per.think_tokens_per_step != null) row.title = 'Measured: about ' + per.think_tokens_per_step + ' thinking tokens a step (' + per.steps + ' steps)';
      row.onclick = () => { closeEffort(true); setOpt({ effort: e.id }); };
      effortMenu.append(row);
    }
    effortMenu.append(h('div', 'ag-em-foot', 'Writing speed on this machine: ' + speedText(d)));
  }
  function openEffort() {
    renderEffortMenu(); effortMenu.hidden = false; effortBtn.setAttribute('aria-expanded', 'true');
    (effortMenu.querySelector('.is-current') || effortMenu.querySelector('.ag-em-row')).focus();
  }
  function closeEffort(refocus) {
    if (effortMenu.hidden) return;
    effortMenu.hidden = true; effortBtn.setAttribute('aria-expanded', 'false'); if (refocus) effortBtn.focus();
  }
  effortBtn.onclick = e => { e.stopPropagation(); if (effortMenu.hidden) openEffort(); else closeEffort(); };
  effortMenu.addEventListener('keydown', e => {
    const rows = [...effortMenu.querySelectorAll('.ag-em-row')], i = rows.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeEffort(true); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); rows[(i + (e.key === 'ArrowDown' ? 1 : rows.length - 1)) % rows.length].focus(); }
    else if (e.key === 'Tab') closeEffort();
  });
  document.addEventListener('click', e => { if (!effortMenu.hidden && !thinkGroup.contains(e.target)) closeEffort(); });
  function renderOpts() {
    const d = S.decode || {}, cur = S.effort || S.effortDefault || 'high';
    thinkBtn.classList.toggle('on', !!S.thinking);
    thinkGroup.classList.toggle('is-on', !!S.thinking);
    thinkBtn.setAttribute('aria-pressed', S.thinking ? 'true' : 'false');
    thinkBtn.title = S.thinking ? 'Thinking is on: the model reasons before each step (slower, often better on hard tasks). Click to turn it off.'
                                : 'Thinking is off: the model acts at once (fastest). Click to let it reason before each step.';
    effortBtn.hidden = !S.thinking;
    effortName.textContent = EFFORT_NAMES[cur] || cur;
    effortBtn.title = 'Thinking effort: ' + (EFFORT_NAMES[cur] || cur) + (cur === (S.effortDefault || 'high') ? ' (the default)' : '')
      + ' · writing speed ' + speedText(d) + '. Click to change.';
    effortBtn.setAttribute('aria-label', effortBtn.title);
    if (!S.thinking) closeEffort(); else if (!effortMenu.hidden) renderEffortMenu();
    searchBtn.classList.toggle('on', !!S.search);
    searchBtn.setAttribute('aria-pressed', S.search ? 'true' : 'false');
    const engine = S.web === 'searxng' ? 'your SearXNG server' : 'DuckDuckGo';
    searchBtn.title = S.search ? 'Online search is on: the model can search the web and read pages. The search words go to ' + engine
      + '. Build mode asks before each search; Auto and Plan do not. Click to turn it off.'
      : 'Online search is off: the model works only with your files. Click to let it search the web (the words are sent to ' + engine + ').';
    const shown = d.last_decode_tps || (d.remembered ? d.decode_tps : null);
    speedChip.hidden = !shown;
    speedVal.textContent = shown ? Math.round(shown) + ' tok/s' : '';
    speedChip.title = !shown ? '' : d.last_decode_tps ? 'Writing speed of the last answer: ' + d.last_decode_tps + ' tokens a second (average ' + d.decode_tps + ').'
                                                      : 'Writing speed measured last time this model ran: ' + d.decode_tps + ' tokens a second.';
  }
  async function setOpt(patch) {
    try { touched(); Object.assign(S, optsOf(await api('/agent/config', patch))); touched(); renderOpts(); }
    catch (e) { note('error', e.message); renderOpts(); }
  }
  function optsOf(st) {
    return { thinking: !!st.thinking, effort: st.effort, search: !!st.search, efforts: st.efforts, effortDefault: st.effort_default,
             decode: st.decode || S.decode, web: st.web };
  }
  thinkBtn.onclick = () => setOpt({ thinking: !S.thinking });
  searchBtn.onclick = () => setOpt({ search: !S.search });
  const RING = 2 * Math.PI * 6;
  function renderMeter() {
    const u = S.ctxUse;
    if (!u || !u.ctx) { meter.hidden = true; return; }
    const pct = Math.min(100, Math.round(100 * u.prompt / u.ctx));
    meter.hidden = false;
    meterVal.textContent = pct + '%';
    ringFg.setAttribute('stroke-dasharray', (RING * pct / 100).toFixed(2) + ' ' + RING.toFixed(2));
    meter.className = 'ag-stat ag-meter ' + (pct >= 85 ? 'is-high' : pct >= 60 ? 'is-warn' : '');
    meter.title = 'Context: ' + u.prompt + ' of ' + u.ctx + ' tokens used by the last request. Past 70% the oldest steps are shortened automatically.';
  }
  function tick() {
    const age = S.beat ? Math.round((Date.now() - S.beat) / 1000) : null;
    const link = age === null ? '' : age > 20 ? ' · connection quiet for ' + age + ' s' : '';
    if (S.switching) { status.textContent = S.switchMsg || 'switching the model…'; return; }
    if (!S.running || !S.since) { status.textContent = link ? link.slice(3) : ''; return; }
    const secs = Math.max(0, Math.round(Date.now() / 1000 - S.since));
    let what = S.phase || 'working';
    const e = S.engine;                                   // what the engine reports (polled while the model works): reading the prompt / writing
    if (what === 'waiting for the model' && e && Date.now() - e.at < 6000) {
      what = e.state === 'reading' ? 'reading the prompt (' + e.prompt + ' tokens)' : 'writing (' + e.tokens + ' tokens' + (e.tps ? ', ' + e.tps + ' tok/s' : '') + ')';
    }
    status.textContent = what + '… ' + secs + ' s' + link + ' · Esc to stop';
  }
  setInterval(tick, 500);
  setInterval(async () => {                               // the engine's own view of the request, through the UI server's /health
    if (!S.running || document.hidden) { S.engine = null; return; }
    try {
      const h = await fetch('/health', { headers: { 'X-Colibri-UI': '1' } }).then(r => r.json());
      const l = (h.live || [])[0];
      S.engine = l ? { state: l.state, prompt: l.prompt_tokens || 0, tokens: l.tokens || 0, tps: l.tok_s_now ? Math.round(l.tok_s_now * 10) / 10 : 0, at: Date.now() } : null;
    } catch (e) { S.engine = null; }
  }, 2000);

  function resetTimeline() {
    S.ctxUse = null; renderMeter();
    if (ctl) ctl.abort();
    ctl = null; timeline.replaceChildren(); clearPlanBar(); S.cards = {}; S.undo = {}; S.seq = 0; S.live = null; S.think = null; showEmpty();
  }
  // refresh() can answer late (a slow server, a loaded machine): a state that was read BEFORE the page itself changed `running` or the
  // mode must not overwrite the newer local value (it made the Stop button flip back and Esc do nothing for a moment)
  function touched() { S.local = (S.local || 0) + 1; }
  async function refresh() {
    const mark = S.local || 0;
    const st = await fetch('/agent/state', { headers: { 'X-Colibri-UI': '1' } }).then(r => r.json());
    const fresh = (S.local || 0) === mark;
    S.token = st.token; S.workspace = st.workspace; S.model = st.model || {};
    if (fresh) { S.mode = st.mode; S.running = st.running; } S.sandbox = !!st.sandbox; S.remote = st.remote || null; S.speed = st.speed || null; if (!S.switchJob) S.switching = !!st.switching; if (fresh) { S.grants = st.grants || []; S.editPolicy = st.edit_policy || null; } renderGrants(); renderEdits();
    if (fresh) Object.assign(S, optsOf(st)); else S.decode = st.decode || S.decode;
    S.skillCount = st.skills || 0; renderSkillsBtn();
    renderOpts();
    if (S.sessionId && st.session !== S.sessionId) resetTimeline();     // the server started a new session
    const changed = st.session !== S.sessionId || !S.listed;
    S.sessionId = st.session;
    if (!st.session) showEmpty();
    render();
    if (changed) { S.listed = true; renderSessions(); loadSessions(); }          // the highlight moves at once; the list refreshes behind it
    if (st.session && !ctl) stream();                                    // a run started from elsewhere: follow it
    return st;
  }
  function confirmAuto() {         // Auto asks once per browser profile, in plain words
    try { if (localStorage.getItem('colibri.code.autoOk') === '1') return Promise.resolve(true); } catch (e) { /* no storage: ask every time */ }
    return new Promise(resolve => {
      let overlay;
      const done = ok => { overlay.remove(); if (ok) { try { localStorage.setItem('colibri.code.autoOk', '1'); } catch (e) { /* ignore */ } } resolve(ok); };
      const yes = h('button', 'ag-allow', ic('bolt', 'ic--xs'), 'Turn on Auto'), no = h('button', 'ag-deny', 'Cancel');
      yes.onclick = () => done(true); no.onclick = () => done(false);
      const box = h('div', 'ag-modal', h('div', 'ag-modal-title', ic('bolt', 'ic--sm ag-warn-ic'), 'Turn on Auto mode?'),
        h('p', '', 'Auto edits files and runs commands inside your workspace without asking each time.'),
        h('ul', '', h('li', '', 'It still asks before anything outside the workspace, sudo, deleting broad folders, force-pushing, secrets and shell startup files, and before running a file it just wrote.'),
          h('li', '', S.sandbox ? 'Commands it runs on its own are sandboxed: everything outside the workspace is read-only, your keys are hidden and there is no network.'
                              : 'No sandbox is available on this machine (bubblewrap is missing), so commands it runs on its own are only checked, not contained.'),
          h('li', '', 'Its safety checks are best-effort: a command can still do damage that no check foresees. Use Auto on work you can undo, such as a git repository.')),
        h('div', 'ag-actions', yes, no));
      overlay = h('div', 'ag-overlay', box);
      overlay.onclick = e => { if (e.target === overlay) done(false); };
      overlay.addEventListener('keydown', e => { if (e.key === 'Escape') done(false); });
      view.append(overlay); no.focus();
    });
  }
  async function setMode(m) {
    if (m === 'auto' && S.mode !== 'auto' && !(await confirmAuto())) return;
    try { touched(); Object.assign(S, await api('/agent/config', { mode: m })); S.mode = m; touched(); render(); } catch (e) { note('error', e.message); } }
  async function setWorkspace(p) {
    try { const st = await api('/agent/config', { workspace: p }); S.workspace = st.workspace; wsDirty = false; wsInput.value = st.workspace; render(); if (st.warning) note('info', st.warning); } catch (e) { note('error', e.message); }
  }
  const applyWs = () => setWorkspace(wsInput.value.trim());

  // ---------------------------------------------------------------- the context window: you choose it, per model
  // 8k / 16k / 32k / 64k. A bigger window keeps more of a long conversation but takes RAM from the warm experts (so decoding reads the SSD
  // more); the hints come from `coli plan` on this machine (/models/context: an estimate from sizes, not a speed measurement). The choice is
  // remembered for that model (its entry in the window's config) and needs a restart of the engine, about a minute.
  const CTX_LABEL = c => (c / 1024) + 'k';
  const CTX_LEVEL = { ok: ['fine', 'Plenty of RAM left for fast experts'], some: ['some SSD reads', 'Fewer experts stay in RAM: some reads from the SSD'],
                      slower: ['slower', 'Few experts stay in RAM: decoding reads the SSD more'], no: ['not recommended', 'The RAM budget cannot even hold the minimum experts'],
                      unknown: ['?', 'No estimate available'] };
  function ctxHintText(c) {
    const [word, tip] = CTX_LEVEL[c.level] || CTX_LEVEL.unknown;
    return { word, tip: tip + (c.warm_gb != null ? ' (about ' + c.warm_gb + ' GB of warm experts, ' + (c.slots || 0) + ' per layer, with the conversation taking ' + c.runtime_gb + ' GB)' : '') };
  }
  function confirmCtx(name, c, running) {
    return new Promise(resolve => {
      let overlay;
      const done = ok => { overlay.remove(); resolve(ok); };
      const [word] = [ctxHintText(c).word];
      const yes = h('button', 'ag-allow', ic('check', 'ic--xs'), 'Restart with ' + CTX_LABEL(c.ctx)), no = h('button', 'ag-deny', 'Cancel');
      yes.onclick = () => done(true); no.onclick = () => done(false);
      const box = h('div', 'ag-modal', h('div', 'ag-modal-title', ic('bolt', 'ic--sm ag-warn-ic'), 'Use a ' + CTX_LABEL(c.ctx) + ' context window for ' + name + '?'),
        h('p', '', 'The engine restarts to change it (about a minute, and answers in progress stop). It is remembered for this model, also the next time Colibri opens.'),
        h('p', '', c.warm_gb != null ? 'On this computer the conversation then takes ' + c.runtime_gb + ' GB of RAM and about ' + c.warm_gb + ' GB is left for warm experts (' + word + '). This is an estimate; the real speed is only known after it runs.'
                                    : 'No estimate is available for this size.'));
      if (c.level === 'no') box.append(h('p', 'ag-warn', 'The planner says the RAM budget cannot hold the minimum experts at this size: it may be very slow or fail to start. If it does not start, the previous setting comes back.'));
      box.append(h('div', 'ag-actions', yes, no));
      overlay = h('div', 'ag-overlay', box);
      overlay.onclick = e => { if (e.target === overlay) done(false); };
      overlay.addEventListener('keydown', e => { if (e.key === 'Escape') done(false); });
      document.body.append(overlay); no.focus();
    });
  }
  // restarts the engine on `path` with window `ctx` and follows the job; `say(text)` shows progress, resolves with true when it runs
  async function applyCtx(path, name, c, say) {
    if (S.running) { say('Stop the current run first.'); return false; }
    if (!(await confirmCtx(name, c))) return false;
    S.switching = true; S.switchJob = true; S.switchMsg = 'restarting with a ' + CTX_LABEL(c.ctx) + ' window…'; render(); tick(); say(S.switchMsg);
    let job;
    try { job = await mapi('/models/use', { path, ctx: c.ctx }); }
    catch (e) { S.switching = false; S.switchJob = false; render(); say(e.message); return false; }
    let last = job;
    for (let i = 0; i < 900; i++) {
      await sleep(2000);
      try { last = ((await mapi('/models/jobs')).jobs || []).find(j => j.id === job.id) || last; } catch (e) { /* busy: keep waiting */ }
      S.switchMsg = (SWITCH_WORDS[last.state] || 'restarting') + ' (' + CTX_LABEL(c.ctx) + ')…'; tick(); say(S.switchMsg);
      if (last.state === 'done' || last.state === 'error') break;
    }
    S.switching = false; S.switchJob = false;
    try { await api('/agent/model/changed', {}); } catch (e) { /* learned on the next request */ }
    try { await refresh(); } catch (e) { /* ignore */ }
    render();
    if (last.state === 'done') { say('Now running with a ' + CTX_LABEL(c.ctx) + ' window.'); return true; }
    say('Did not restart: ' + (last.msg || 'timed out') + (last.note ? ' (' + last.note + ')' : ''));
    return false;
  }
  // the card on the Models page
  const mctx = h('div', 'card mctx'); mctx.id = 'mCtx';
  async function renderCtxCard() {
    const host = document.getElementById('mMachine');
    if (!host) return;
    if (!mctx.isConnected) host.after(mctx);
    let data, cat;
    try { cat = await mapi('/models/catalog'); } catch (e) { return; }
    if (!cat.in_use) { mctx.replaceChildren(h('div', 'mctx-title', 'Context window'), h('div', 'ag-side-empty', 'Start a model to choose its context window.')); return; }
    try { data = await mapi('/models/context?path=' + encodeURIComponent(cat.in_use)); }
    catch (e) { mctx.replaceChildren(h('div', 'mctx-title', 'Context window'), h('div', 'ag-side-empty', e.message)); return; }
    const row = (cat.installed || []).find(r => r.path === cat.in_use), name = row ? row.name : data.path.split('/').pop();
    const status = h('div', 'mctx-status');
    const btns = h('div', 'mctx-choices');
    for (const c of data.choices) {
      const { word, tip } = ctxHintText(c), isRun = data.running === c.ctx;
      const b = h('button', 'mctx-btn' + (isRun ? ' is-run' : ''), h('span', 'mctx-size', CTX_LABEL(c.ctx)),
        h('span', 'mctx-sub', isRun ? 'running now' : word));
      b.dataset.ctx = String(c.ctx); b.dataset.level = c.level; b.title = tip; b.disabled = isRun;
      b.onclick = async () => { b.disabled = true; const ok = await applyCtx(cat.in_use, name, c, t => { status.textContent = t; }); if (ok) renderCtxCard(); else b.disabled = isRun; };
      btns.append(b);
    }
    mctx.replaceChildren(h('div', 'mctx-title', 'Context window', h('span', 'mctx-model', name)),
      h('div', 'mctx-note', 'How much of a conversation the model keeps in view. You choose; a bigger window leaves less RAM for fast experts, so it can slow decoding. Hover a size for what it costs on this computer.'),
      btns, status);
  }
  let ctxSeen = false;
  setInterval(() => {                                           // draw it when the Models page is shown (and once per visit)
    const vw = document.getElementById('view-models'), on = !!(vw && vw.classList.contains('is-active'));
    if (on && !ctxSeen && document.getElementById('mMachine')) { ctxSeen = true; renderCtxCard(); }
    if (!on) ctxSeen = false;
  }, 800);

  // ---------------------------------------------------------------- the Skills panel: what new sessions read, by project and everywhere
  function openSkills() {
    let overlay;
    const body = h('div', 'ag-skills');
    const onKey = e => { if (e.key === 'Escape') close(); };          // on the document: a redrawn list drops the focus
    const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey); };
    const KIND_NAME = { always: 'Always on', request: 'On request' };
    const KIND_HELP = { always: 'Every new session reads these before it starts, and they stay available after a long conversation is compacted. The model can read one in full with use_skill.',
                        request: 'Never read on their own and never shown to the model. Type /skills in the message box, pick one, and it goes with that message only.' };
    function group(scope, kind, items, wsOk) {
      const g = h('div', 'ag-lgroup', h('div', 'ag-lgroup-title', KIND_NAME[kind], h('span', 'ag-lsec-n', items.length ? String(items.length) : '')), h('div', 'ag-lgroup-help', KIND_HELP[kind]));
      g.dataset.kind = kind;
      if (!items.length) g.append(h('div', 'ag-side-empty', kind === 'always'
        ? (scope === 'project' ? 'None for this project yet. When something fails and gets fixed, Colibri Code offers to save it as a skill.' : 'None for every project yet.')
        : 'None yet. Add one below with the type “On request”, or move an Always-on skill here.'));
      for (const x of items.slice().reverse()) {
        const del = h('button', 'ag-sess-del', drawn(TRASH, 'ic--sm')); del.title = 'Forget this skill'; del.setAttribute('aria-label', 'Forget this skill');
        del.onclick = async () => { try { render_(await api('/agent/skills/delete', { scope, id: x.id })); } catch (e) { note('error', e.message); } };
        const other = kind === 'always' ? 'request' : 'always';
        const mv = h('button', 'ag-ghost ag-lmove', kind === 'always' ? 'Make on request' : 'Make always on');
        mv.title = kind === 'always' ? 'Stop reading it in every session; use it with /skills instead' : 'Read it in every new session from now on';
        mv.onclick = async () => { try { render_(await api('/agent/skills/kind', { scope, id: x.id, kind: other })); } catch (e) { note('error', e.message); } };
        g.append(h('div', 'ag-lrow', h('div', 'ag-lrow-main', h('div', 'ag-lrow-text', x.title || x.text), x.text !== x.title ? h('div', 'ag-lrow-body', x.text) : '', h('div', 'ag-sess-sub', ago(x.added))), mv, del));
      }
      return g;
    }
    function section(title, scope, items, enabled) {
      const sec = h('div', 'ag-lsec', h('div', 'ag-lsec-title', title, h('span', 'ag-lsec-n', items.length ? String(items.length) : '')));
      if (!enabled) { sec.append(h('div', 'ag-side-empty', 'Choose a workspace folder to keep skills for one project.')); return sec; }
      sec.append(group(scope, 'always', items.filter(x => x.kind !== 'request'), enabled), group(scope, 'request', items.filter(x => x.kind === 'request'), enabled));
      const titleIn = h('input', 'ag-skill-input'); titleIn.placeholder = 'Title (optional)'; titleIn.maxLength = 60;
      const input = h('textarea', 'ag-skill-input ag-skill-body'); input.rows = 2; input.maxLength = 2000;
      input.placeholder = scope === 'project' ? 'Add a skill for this project (a sentence or a few steps)…' : 'Add a skill for every project…';
      let kind = 'always';
      const kinds = h('div', 'ag-modes ag-scope');
      for (const k of ['always', 'request']) {
        const bt = h('button', 'ag-mode' + (k === kind ? ' on' : ''), KIND_NAME[k]); bt.title = KIND_HELP[k]; bt.dataset.kind = k;
        bt.onclick = () => { kind = k; for (const y of kinds.children) y.classList.toggle('on', y.dataset.kind === k); };
        kinds.append(bt);
      }
      const add = h('button', 'ag-ghost', 'Add');
      add.onclick = async () => {
        const t = input.value.trim(); if (!t) { input.focus(); return; }
        try { render_(await api('/agent/skills/add', { scope, text: t, title: titleIn.value.trim(), kind })); } catch (e) { note('error', e.message); }
      };
      input.onkeydown = ev => { if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) add.onclick(); };
      sec.append(h('div', 'ag-ladd', h('div', 'ag-ladd-fields', titleIn, input, kinds), add));
      return sec;
    }
    function render_(d) {
      S.skillCount = (d.project || []).length + (d.everywhere || []).length; renderSkillsBtn();
      body.replaceChildren(section('This project' + (d.workspace ? ' · ' + folderName(d.workspace) : ''), 'project', d.project || [], !!d.workspace),
                           section('Everywhere', 'everywhere', d.everywhere || [], true));
    }
    const done = h('button', 'ag-deny', 'Close'); done.onclick = close;
    overlay = h('div', 'ag-overlay', h('div', 'ag-modal ag-skills-modal', h('div', 'ag-modal-title', drawn(SKILL_IC, 'ic--sm ag-skill-ic'), 'Skills'),
      h('p', '', 'Two kinds. Always-on skills are read by every new session, so the model does not repeat a mistake. On-request skills wait until you call one with /skills in the message box. They come from mistakes the model fixed (you approved each one) or from you.'),
      body, h('div', 'ag-actions', done)));
    overlay.onclick = e => { if (e.target === overlay) close(); };
    document.addEventListener('keydown', onKey);
    view.append(overlay); overlay.tabIndex = -1; overlay.focus();
    body.append(h('div', 'ag-side-empty', 'Loading…'));
    api('/agent/skills').then(render_).catch(e => body.replaceChildren(h('div', 'ag-side-empty', e.message)));
  }
  skillsBtn.onclick = openSkills;

  // ---------------------------------------------------------------- the folder picker (a list of folders; names only, nothing is read)
  function openPicker() {
    let overlay, cur = null, showHidden = false;
    const crumbs = h('div', 'ag-crumbs'), list = h('div', 'ag-folders'), msg = h('div', 'ag-pick-msg');
    const hiddenBox = h('input'); hiddenBox.type = 'checkbox';
    const use = h('button', 'ag-allow', ic('check', 'ic--xs'), 'Use this folder'), cancel = h('button', 'ag-deny', 'Cancel');
    const up = h('button', 'ag-ghost', 'Up'), home = h('button', 'ag-ghost', 'Home');
    const close = () => overlay.remove();
    async function go(path) {
      list.replaceChildren(h('div', 'ag-side-empty', 'Loading…'));
      let d;
      try { d = await api('/agent/browse?path=' + encodeURIComponent(path || '')); } catch (e) { list.replaceChildren(h('div', 'ag-side-empty', e.message)); return; }
      cur = d;
      crumbs.replaceChildren();
      let acc = '';
      const parts = d.path.split('/').filter(Boolean);
      const add = (label, p) => { const b = h('button', 'ag-crumb', label); b.onclick = () => go(p); crumbs.append(b); };
      add('/', '/');
      for (const part of parts) { acc += '/' + part; add(part, acc); }
      list.replaceChildren();
      const rows = d.entries.filter(x => showHidden || !x.hidden);
      for (const x of rows) {
        const row = h('button', 'ag-folder', drawn(FOLDER, 'ic--sm'), h('span', 'ag-folder-name', x.name), x.git ? h('span', 'ag-badge', 'git') : '');
        row.onclick = () => go(x.path);
        row.ondblclick = () => { close(); setWorkspace(x.path); };
        list.append(row);
      }
      if (!rows.length) list.append(h('div', 'ag-side-empty', d.error ? 'Cannot read this folder: ' + d.error : 'No sub-folders here.'));
      if (d.truncated) list.append(h('div', 'ag-side-empty', 'Only the first ' + d.entries.length + ' folders are listed: type the path instead.'));
      up.disabled = !d.parent; use.disabled = !d.allowed;
      msg.textContent = d.allowed ? d.path + (d.git ? '  ·  a git project' : '') : d.path + ' is ' + d.reason + ': pick a project folder inside your home folder.';
    }
    up.onclick = () => cur && cur.parent && go(cur.parent);
    home.onclick = () => go('');
    hiddenBox.onchange = () => { showHidden = hiddenBox.checked; if (cur) go(cur.path); };
    use.onclick = () => { if (cur && cur.allowed) { close(); setWorkspace(cur.path); } };
    cancel.onclick = close;
    overlay = h('div', 'ag-overlay', h('div', 'ag-modal ag-picker', h('div', 'ag-modal-title', drawn(FOLDER, 'ic--sm ag-warn-ic'), 'Choose the workspace folder'),
      h('div', 'ag-pick-bar', up, home, h('label', 'ag-check', hiddenBox, ' Show hidden folders')), crumbs, list, msg, h('div', 'ag-actions', use, cancel)));
    overlay.onclick = e => { if (e.target === overlay) close(); };
    overlay.addEventListener('keydown', e => { if (e.key === 'Escape') close(); if (e.key === 'Enter' && e.target === overlay) use.onclick(); });
    view.append(overlay);
    go(S.workspace || wsInput.value.trim() || '');
    list.tabIndex = -1; overlay.tabIndex = -1; overlay.focus();
  }
  browseBtn.onclick = openPicker;
  wsInput.oninput = () => { wsDirty = true; wsHint.hidden = false; };
  wsInput.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); applyWs(); } else if (e.key === 'Escape') { wsDirty = false; wsInput.value = S.workspace || ''; wsHint.hidden = true; wsInput.blur(); } };

  // ---------------------------------------------------------------- timeline
  function scroll() { timeline.scrollTop = timeline.scrollHeight; }
  jump.onclick = () => { scroll(); jump.hidden = true; };
  timeline.addEventListener('scroll', () => { if (timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 40) jump.hidden = true; });
  function note(kind, text) { hideEmpty(); timeline.append(h('div', 'ag-note ag-' + kind, text)); scroll(); }
  // A small, safe markdown renderer for the assistant's answers: headings, lists, quotes, rules, fenced code (with a Copy button), `code`,
  // **bold**, *italic*. Built from elements and text nodes only (never innerHTML); links and images stay plain text, nothing is clickable.
  function inline(el, text) {
    // `code`, **bold**, *italic*. Underscores are NOT markup here (a coding agent writes __init__.py and snake_case all day), and a
    // star inside a word (2*3*4, glob*patterns*) is not italic.
    const re = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\s][^*\n]*\*)/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      const t = m[0], inWord = m[3] && ((m.index > 0 && /\w/.test(text[m.index - 1])) || /\w/.test(text[m.index + t.length] || ''));
      if (inWord) continue;
      if (m.index > last) el.append(document.createTextNode(text.slice(last, m.index)));
      if (m[1]) el.append(h('code', 'ag-icode', t.slice(1, -1)));
      else if (m[2]) el.append(h('strong', '', t.slice(2, -2)));
      else el.append(h('em', '', t.slice(1, -1)));
      last = m.index + t.length;
    }
    if (last < text.length) el.append(document.createTextNode(text.slice(last)));
    return el;
  }
  function codeBlock(code, lang) {
    const copy = h('button', 'ag-copy', 'Copy'); copy.title = 'Copy to the clipboard';
    copy.onclick = async () => {
      try { await navigator.clipboard.writeText(code); copy.textContent = 'Copied'; } catch (e) { copy.textContent = 'Press Ctrl+C'; }
      setTimeout(() => { copy.textContent = 'Copy'; }, 1500);
    };
    return h('div', 'ag-codeblock', h('div', 'ag-codebar', h('span', '', lang || 'code'), copy), h('pre', 'ag-pre', code));
  }
  function md(el, text) {
    el.replaceChildren(); el.classList.add('ag-md');
    const lines = String(text).replace(/\r\n/g, '\n').split('\n');
    let i = 0, para = [];
    const flush = () => { if (para.length) { el.append(inline(h('p'), para.join(' '))); para = []; } };
    const bullet = /^\s*[-*+]\s+/, numbered = /^\s*\d+[.)]\s+/;
    while (i < lines.length) {
      const line = lines[i]; let m;
      if ((m = /^```\s*([\w+.-]*)\s*$/.exec(line))) {
        flush(); const buf = []; i++;
        while (i < lines.length && !/^```\s*$/.test(lines[i])) buf.push(lines[i++]);
        i++; el.append(codeBlock(buf.join('\n'), m[1])); continue;
      }
      if ((m = /^(#{1,4})\s+(.*)$/.exec(line))) { flush(); el.append(inline(h('div', 'ag-h ag-h' + m[1].length), m[2])); i++; continue; }
      if (bullet.test(line) || numbered.test(line)) {
        flush(); const re = numbered.test(line) ? numbered : bullet, list = h(re === numbered ? 'ol' : 'ul');
        while (i < lines.length && re.test(lines[i])) { list.append(inline(h('li'), lines[i].replace(re, ''))); i++; }
        el.append(list); continue;
      }
      if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) { flush(); el.append(h('hr')); i++; continue; }
      if (/^>\s?/.test(line)) {
        flush(); const buf = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ''));
        el.append(inline(h('blockquote'), buf.join(' '))); continue;
      }
      if (!line.trim()) { flush(); i++; continue; }
      para.push(line.trim()); i++;
    }
    flush();
  }
  function bubble(role, text) { hideEmpty(); const b = h('div', 'ag-msg ag-' + role, text); timeline.append(b); scroll(); return b; }
  // the model's reasoning, folded away above what it did (text nodes only: it is the model's text)
  function thinkBlock(ts) {          // ts: the first streamed piece's time (the server's clock), to say how long it thought
    if (!S.think) {
      hideEmpty();
      const sum = h('summary', '', 'Thinking…'), text = h('div', 'ag-think-text'), root = h('details', 'ag-think', sum, text);
      timeline.append(root); S.think = { root, sum, text, t0: ts || 0 };
    }
    return S.think;
  }
  function pre(text, cls) { return h('pre', 'ag-pre' + (cls ? ' ' + cls : ''), text); }
  function diffBlock(text) {
    const p = h('pre', 'ag-pre ag-diff');
    for (const line of String(text).split('\n')) p.append(h('span', line.startsWith('+') ? 'ag-add' : line.startsWith('-') ? 'ag-del' : '', line + '\n'));
    return p;
  }
  function editLines(args, limit = 60) {
    const lines = String(args.old_string || '').split('\n').map(l => '- ' + l).concat(String(args.new_string || '').split('\n').map(l => '+ ' + l));
    return lines.slice(0, limit).join('\n') + (lines.length > limit ? '\n… ' + (lines.length - limit) + ' more lines' : '');
  }
  const ICONS = { bash: 'term', edit_file: 'edit', write_file: 'edit', read_file: 'file', delete_path: 'x', grep: 'file', glob: 'file',
                  web_search: 'search', web_fetch: 'link', save_skill: 'bulb', remember: 'bulb' };       // (`remember` is the old name: saved sessions still show it)
  function summaryOf(name, a) {
    if (!a || typeof a !== 'object') return '';
    if (name === 'bash') return String(a.command || '').split('\n')[0].slice(0, 90);
    if (name === 'web_search') return '“' + String(a.query || '').slice(0, 80) + '”';
    if (name === 'web_fetch') return String(a.url || '').slice(0, 100);
    if (name === 'save_skill' || name === 'remember') return String(a.skill || a.lesson || '').slice(0, 100);
    if (name === 'grep') return String(a.pattern || '').slice(0, 60) + (a.path ? '  in ' + a.path : '') + (a.include ? '  (' + a.include + ')' : '');
    if (name === 'glob') return String(a.pattern || '').slice(0, 60) + (a.path ? '  in ' + a.path : '');
    return String(a.path || '');
  }
  function argsBlock(name, a) {
    if (name === 'bash' && a && typeof a.command === 'string') return pre('$ ' + a.command);
    if (name === 'edit_file' && a) return diffBlock(editLines(a));
    if (name === 'write_file' && a && typeof a.content === 'string') {
      const lines = a.content.split('\n').map(l => '+ ' + l);
      return diffBlock(lines.slice(0, 40).join('\n') + (lines.length > 40 ? '\n… ' + (lines.length - 40) + ' more lines' : ''));
    }
    if (name === 'read_file' || name === 'delete_path' || name === 'grep' || name === 'glob' || name === 'web_search' || name === 'web_fetch' || name === 'save_skill' || name === 'remember') return null;   // the header says it
    return pre(JSON.stringify(a, null, 2));
  }
  function card(id, name) {
    let c = S.cards[id];
    if (!c) {
      hideEmpty();
      c = { root: h('div', 'ag-card'), head: h('div', 'ag-card-head'), body: h('div', 'ag-card-body'), sum: h('span', 'ag-sum2') };
      c.head.append(name === 'save_skill' || name === 'use_skill' || name === 'remember' ? drawn(SKILL_IC, 'ic--sm ag-tool-ic') : ic(ICONS[name] || 'cont', 'ic--sm ag-tool-ic'), h('b', '', name || 'tool'), c.sum, h('span', 'ag-state', 'waiting'));
      c.root.append(c.head, c.body); timeline.append(c.root); S.cards[id] = c;
    }
    return c;
  }
  function setState(c, text, cls) { const el = c.head.querySelector('.ag-state'); el.textContent = text; el.className = 'ag-state ' + (cls || ''); }

  function handle(e) {
    // stay at the bottom while the user is there; an approval request always scrolls into view (its buttons are below the card)
    const stick = timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 120;
    handleOne(e);
    if (stick || e.type === 'approval_request') { scroll(); jump.hidden = true; } else if (e.type !== 'usage' && e.type !== 'status') jump.hidden = false;
  }
  function handleOne(e) {
    if (S.sessionId && e.session && e.session !== S.sessionId) return;
    S.seq = Math.max(S.seq, e.seq);
    switch (e.type) {
      case 'user_message': {           // colored by the mode it was sent in (older saved events have none: Build)
        const m = ['plan', 'build', 'auto'].includes(e.mode) ? e.mode : 'build', b = bubble('user', e.text);
        const label = m[0].toUpperCase() + m.slice(1);
        b.classList.add('ag-user--' + m); b.dataset.mode = m; b.title = 'Sent in ' + label + ' mode';
        if (Array.isArray(e.skills) && e.skills.length) {            // skills chosen with /skills: shown as chips, never as their long text
          const row = h('div', 'ag-user-skills');
          for (const a of e.skills) row.append(h('span', 'ag-attached-chip ag-attached-chip--sent', drawn(SKILL_IC, 'ic--xs ag-skill-ic'), h('span', 'ag-attached-t', a.title || 'skill')));
          b.prepend(row);
        }
        S.live = null; soon(); S.hist = (S.hist || []).concat([e.text]).slice(-50); break;
      }
      case 'assistant_delta':
        if (e.channel === 'thinking') { const t = thinkBlock(e.ts); t.text.textContent += e.text; scroll(); }
        else if (e.channel === 'text') { if (!S.live) S.live = bubble('assistant', ''); S.live.textContent += e.text; scroll(); }
        break;
      case 'assistant_message':
        if (e.reasoning) { const t = thinkBlock(); t.text.textContent = e.reasoning; }      // also after a reload (deltas are not saved)
        if (S.think) S.think.sum.textContent = 'Thought' + (S.think.t0 && e.ts ? ' for ' + Math.max(1, Math.round(e.ts - S.think.t0)) + ' s' : '')
          + ' · ' + S.think.text.textContent.length + ' characters';
        S.think = null;
        if (e.text) { if (!S.live) S.live = bubble('assistant', ''); md(S.live, e.text); }
        S.live = null; break;
      case 'options_changed': touched(); Object.assign(S, { thinking: e.thinking, effort: e.effort, search: e.search }); renderOpts(); break;
      case 'status': touched(); S.running = true; S.since = e.since; S.phase = e.phase === 'tool' ? 'running ' + (e.tool || 'tool') : e.phase === 'probe' ? 'checking that the model can call tools (first time only)' : e.phase === 'speed' ? 'measuring how fast the model reads prompts (first time only)' : e.phase === 'skill' ? 'something failed on the way: checking whether there is a skill worth keeping' : e.phase === 'notes' ? 'updating the project notes (.colibri/PROJECT.md)' : 'waiting for the model'; render(); break;
      case 'usage':
        if (e.prompt) { model.title = 'last request: ' + e.prompt + ' prompt tokens'; S.ctxUse = { prompt: e.prompt, ctx: e.ctx || (S.model && S.model.ctx) || 0 }; renderMeter(); }
        if (e.speed) { S.decode = e.speed; renderOpts(); }
        break;
      case 'compacted':
        S.ctxUse = null; renderMeter();
        note('info', (e.action === 'summarized' ? 'The oldest part of this session was replaced by a short digest' : 'Old tool outputs were shortened')
          + ' to keep it inside the model\'s context window (about ' + Math.round((e.before || 0) / 100) / 10 + 'k to ' + Math.round((e.after || 0) / 100) / 10 + 'k tokens).');
        break;
      case 'tool_call': {
        const c = card(e.id, e.name); c.sum.textContent = summaryOf(e.name, e.args);
        const blk = argsBlock(e.name, e.args); if (blk) c.body.append(blk);
        setState(c, 'pending'); break;
      }
      case 'approval_request': {
        const c = card(e.tool_call_id, e.kind); setState(c, 'needs approval', 'ag-warn');
        if (e.kind === 'save_skill' || e.kind === 'remember') { skillCard(c, e); break; }
        const box2 = h('div', 'ag-approve'); box2.dataset.id = e.approval_id;
        const top = h('div', 'ag-ask', drawn(WARN, 'ic--sm ag-warn-ic'), h('span', 'ag-sum', e.summary || 'Approval needed'));
        for (const r of e.risk || []) top.append(h('span', 'ag-badge', String(r).replace(/_/g, ' ')));
        box2.append(top);
        if (e.command && !c.body.querySelector('pre')) box2.append(pre('$ ' + e.command));
        if (e.diff && !c.body.querySelector('pre')) box2.append(diffBlock(e.diff));
        const yes = h('button', 'ag-allow', ic('check', 'ic--xs'), 'Allow'), no = h('button', 'ag-deny', ic('x', 'ic--xs'), 'Deny');
        yes.onclick = () => decide(e.approval_id, 'allow'); no.onclick = () => decide(e.approval_id, 'deny');
        const acts = h('div', 'ag-actions', yes, no);
        if (e.can_always && e.always_label) {
          const al = h('button', 'ag-always', e.always_label); al.title = 'Stop asking for this in the current session (you can clear it from the header)';
          al.onclick = () => decide(e.approval_id, 'allow_always'); acts.append(al);
        }
        box2.append(acts); c.body.append(box2); break;
      }
      case 'approval_resolved': {
        const el = view.querySelector('.ag-approve[data-id="' + CSS.escape(e.approval_id) + '"]');
        if (el) {
          const skill = el.classList.contains('ag-skill-card');
          el.classList.add('ag-done');
          el.replaceChildren(h('div', 'ag-resolved ' + (e.decision === 'deny' ? 'ag-bad' : 'ag-ok'),
            skill ? (e.decision === 'deny' ? 'Skipped' : 'Saved for future sessions')
                   : e.decision === 'deny' ? 'Denied' : e.decision === 'allow_always' ? 'Allowed (always, this session)' : 'Allowed'));
          if (skill && e.decision !== 'deny') { S.skillCount = (S.skillCount || 0) + 1; renderSkillsBtn(); }
        }
        break;
      }
      case 'tool_result': {
        const c = card(e.id, '');
        const m = e.meta || {};
        setState(c, e.ok ? (Number.isInteger(m.results) ? m.results + ' result' + (m.results === 1 ? '' : 's') : m.chars != null ? 'read' : 'done') : 'failed', e.ok ? 'ag-ok' : 'ag-bad');
        c.body.append(h('details', '', h('summary', '', 'output'), pre(e.content || '')));
        c.body.querySelector('details').open = !e.ok;
        if (e.ok && e.meta && Number.isInteger(e.meta.change) && e.meta.undoable !== false) addUndo(c, e.meta.change);
        break;
      }
      case 'change_undone': {
        const u = S.undo[e.change];
        if (u) u.replaceWith(h('span', 'ag-undone', 'Undone'));
        break;
      }
      case 'mode_changed': touched(); S.mode = e.mode; clearPlanBar(); render(); break;
      case 'grants_changed': touched(); S.grants = e.grants || []; renderGrants(); renderEdits(); break;
      case 'edit_policy_changed': touched(); S.editPolicy = e.policy || null; renderEdits(); break;
      case 'workspace_changed': S.workspace = e.path; render(); break;
      case 'error': note('error', e.text); break;
      case 'notice': note('info', e.text); break;
      case 'done':
        touched(); S.running = false; S.since = 0; S.live = null; render(); tick(); soon();
        if (S.think) { S.think.sum.textContent = 'Thinking (stopped)'; S.think = null; }
        if (S.mode === 'plan' && e.reason === 'end_turn' && timeline.querySelector('.ag-assistant')) planBar(); else clearPlanBar();
        if (e.reason === 'stopped') note('info', 'Stopped.'); else if (e.reason === 'max_steps') note('info', 'Stopped: step limit reached.');
        break;
    }
  }

  function addUndo(c, change) {
    const b = h('button', 'ag-undo', ic('x', 'ic--xs'), 'Undo'); b.title = 'Put the file back as it was';
    b.onclick = async () => { b.disabled = true; try { await api('/agent/undo', { change }); } catch (err) { b.disabled = false; note('error', err.message); } };
    S.undo[change] = b; c.body.append(h('div', 'ag-actions', b));
  }

  async function decide(id, decision, edit) {
    try { await api('/agent/approve', edit ? { approval_id: id, decision, edit } : { approval_id: id, decision }); }
    catch (e) { note('error', edit ? 'The skill could not be saved: ' + e.message + ' (it must be at most 2000 characters and 40 lines).' : e.message); }
  }
  // the `save_skill` card: the skill in an editable box, where it applies, Save / Skip (a skill is read by every new session: you decide)
  function skillCard(c, e) {
    const box2 = h('div', 'ag-approve ag-skill-card'); box2.dataset.id = e.approval_id;
    const titleIn = h('input', 'ag-skill-input ag-skill-title'); titleIn.value = e.title || ''; titleIn.maxLength = 60; titleIn.placeholder = 'Short title (optional)';
    titleIn.setAttribute('aria-label', 'The skill title');
    const input = h('textarea', 'ag-skill-input ag-skill-body'); input.value = e.skill || e.lesson || ''; input.maxLength = 2000; input.rows = Math.min(10, Math.max(3, (e.skill || e.lesson || '').split('\n').length + 1)); input.spellcheck = true;
    input.setAttribute('aria-label', 'The skill');
    let scope = e.scope === 'everywhere' ? 'everywhere' : 'project';
    const scopes = h('div', 'ag-modes ag-scope');
    for (const [v, label, tip] of [['project', 'This project', 'Read by new sessions in this folder'], ['everywhere', 'Everywhere', 'Read by new sessions in every folder']]) {
      const b = h('button', 'ag-mode' + (v === scope ? ' on' : ''), label); b.title = tip; b.dataset.scope = v;
      b.onclick = () => { scope = v; for (const x of scopes.children) x.classList.toggle('on', x.dataset.scope === v); };
      scopes.append(b);
    }
    let kind = e.skill_kind === 'request' ? 'request' : 'always';
    const kinds = h('div', 'ag-modes ag-scope');
    for (const [v, label, tip] of [['always', 'Always on', 'Every new session reads it, also after a long conversation is compacted'], ['request', 'On request', 'Only when you pick it with /skills in the message box']]) {
      const b = h('button', 'ag-mode' + (v === kind ? ' on' : ''), label); b.title = tip; b.dataset.kind = v;
      b.onclick = () => { kind = v; for (const x of kinds.children) x.classList.toggle('on', x.dataset.kind === v); };
      kinds.append(b);
    }
    const save = h('button', 'ag-allow', ic('check', 'ic--xs'), 'Save'), skip = h('button', 'ag-deny', 'Skip');
    save.onclick = () => { const t = input.value.trim(); if (!t) { input.focus(); return; } decide(e.approval_id, 'allow', { skill: t, scope, title: titleIn.value.trim(), kind }); };
    skip.onclick = () => decide(e.approval_id, 'deny');
    input.onkeydown = ev => { if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); save.onclick(); } };
    box2.append(h('div', 'ag-ask', drawn(SKILL_IC, 'ic--sm ag-skill-ic'), h('span', 'ag-sum', 'Save this skill for future sessions?')),
      titleIn, input, h('div', 'ag-skill-row', scopes, kinds), h('div', 'ag-skill-note', 'Always on: new sessions read it from now on (a long one by its title, loaded when needed). On request: only when you pick it with /skills. You can edit it. Ctrl+Enter saves.'),
      h('div', 'ag-actions', save, skip));
    c.body.append(box2);
  }

  // ---------------------------------------------------------------- choosing another model
  // The list comes from the Models page's service (/models/catalog) and the switch is its /models/use: it restarts the engine on the
  // other model and brings the old one back if the new one does not start. Here: pick, confirm, show progress, then tell the agent.
  const SWITCH_WORDS = { stopping: 'stopping the current model', building: 'building the engine for this model (first time only)',
                         starting: 'loading the new model (a minute or two)' };
  const gb = b => (b / 1e9).toFixed(b > 1e10 ? 0 : 1) + ' GB';
  function closeModels() { modelPop.hidden = true; }
  async function mapi(path, body) {
    const opt = { headers: { 'X-Colibri-UI': '1', 'Content-Type': 'application/json' } };
    if (body !== undefined) { opt.method = 'POST'; opt.body = JSON.stringify(body); }
    const r = await fetch(path, opt);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error((data.error && data.error.message) || data.error || ('HTTP ' + r.status));
    return data;
  }
  async function openModels() {
    if (!modelPop.hidden) { closeModels(); return; }
    modelPop.replaceChildren(h('div', 'ag-side-empty', 'Looking for models on this computer…')); modelPop.hidden = false;
    let cat;
    try { cat = await mapi('/models/catalog'); }
    catch (e) { modelPop.replaceChildren(h('div', 'ag-side-empty', 'The model service is not available here: ' + e.message)); return; }
    const rows = (cat.installed || []).filter(r => r.kind === 'text');
    modelPop.replaceChildren(h('div', 'ag-side-title', 'Models on this computer'));
    if (!rows.length) modelPop.append(h('div', 'ag-side-empty', 'No models found yet.'));
    for (const r of rows) {
      const usable = !r.error && r.status !== 'incomplete';
      const item = h('button', 'ag-mrow' + (r.in_use ? ' is-active' : ''), h('div', 'ag-mrow-main', h('div', 'ag-sess-title', r.name),
        h('div', 'ag-sess-sub', [r.bytes ? gb(r.bytes) : '', r.family || '', r.in_use ? 'in use' : '', usable ? '' : (r.summary || 'incomplete')].filter(Boolean).join(' · '))));
      item.disabled = !usable || r.in_use || !cat.can_switch;
      item.onclick = () => { closeModels(); confirmSwitch(r); };
      modelPop.append(item);
    }
    if (cat.in_use) {
      const cur = rows.find(r => r.in_use);
      const ctxRow = h('div', 'ag-mctx'), lab = h('div', 'ag-sess-sub', 'Context window of the model in use');
      ctxRow.append(lab);
      const bar = h('div', 'ag-mctx-bar');
      ctxRow.append(bar);
      modelPop.append(ctxRow);
      mapi('/models/context?path=' + encodeURIComponent(cat.in_use)).then(d => {
        for (const c of d.choices) {
          const { word, tip } = ctxHintText(c), isRun = d.running === c.ctx;
          const b = h('button', 'ag-mctx-btn' + (isRun ? ' is-run' : ''), CTX_LABEL(c.ctx)); b.title = (isRun ? 'Running now. ' : '') + word + ': ' + tip; b.disabled = isRun;
          b.onclick = () => { closeModels(); applyCtx(cat.in_use, cur ? cur.name : 'this model', c, t => note('info', t)); };
          bar.append(b);
        }
      }).catch(() => lab.textContent = 'Context window: not available');
    }
    const more = h('button', 'ag-mmore', 'Download or compare more models…');
    more.onclick = () => { closeModels(); const rail = document.querySelector('[data-view="models"]'); if (rail) rail.click(); };
    modelPop.append(more);
  }
  modelBtn.onclick = e => { e.stopPropagation(); openModels(); };
  document.addEventListener('click', e => { if (!modelPop.hidden && !modelPop.contains(e.target)) closeModels(); });
  modelPop.addEventListener('keydown', e => { if (e.key === 'Escape') closeModels(); });

  function confirmSwitch(row) {
    if (S.running) { note('info', 'Stop the current run before changing the model.'); return; }
    let overlay;
    const remember = h('input'); remember.type = 'checkbox'; remember.checked = true;
    const done = ok => { overlay.remove(); if (ok) switchTo(row, remember.checked); };
    const yes = h('button', 'ag-allow', ic('check', 'ic--xs'), 'Switch'), no = h('button', 'ag-deny', 'Cancel');
    yes.onclick = () => done(true); no.onclick = () => done(false);
    overlay = h('div', 'ag-overlay', h('div', 'ag-modal', h('div', 'ag-modal-title', ic('bolt', 'ic--sm ag-warn-ic'), 'Switch to ' + row.name + '?'),
      h('p', '', 'The engine restarts and loads this model; that takes a minute or two, and nothing can run meanwhile. Your sessions are kept. If the new model does not start, the previous one comes back.'),
      h('label', 'ag-check', remember, ' Use it next time colibri opens too'),
      h('div', 'ag-actions', yes, no)));
    overlay.onclick = e => { if (e.target === overlay) done(false); };
    overlay.addEventListener('keydown', e => { if (e.key === 'Escape') done(false); });
    view.append(overlay); no.focus();
  }
  async function switchTo(row, remember) {
    S.switching = true; S.switchJob = true; S.switchMsg = 'switching to ' + row.name + '…'; render(); tick();
    let job;
    try { job = await mapi('/models/use', { path: row.path }); }
    catch (e) { S.switching = false; S.switchJob = false; render(); note('error', e.message); return; }
    let last = job;
    for (let i = 0; i < 1800; i++) {                                   // up to an hour: a first build of the engine can be long
      await new Promise(r => setTimeout(r, 2000));
      try { last = ((await mapi('/models/jobs')).jobs || []).find(j => j.id === job.id) || last; } catch (e) { /* the service is busy: keep waiting */ }
      S.switchMsg = (SWITCH_WORDS[last.state] || 'switching') + ' (' + row.name + ')…'; tick();
      if (last.state === 'done' || last.state === 'error') break;
    }
    S.switching = false; S.switchJob = false;
    try { await api('/agent/model/changed', {}); } catch (e) { /* learned on the next request */ }
    if (last.state === 'done') {
      if (remember) { try { await api('/agent/model/default', { path: row.path }); } catch (e) { note('info', 'Could not save it as the next start\'s model: ' + e.message); } }
      note('info', 'Now using ' + row.name + '. (The first message takes a little longer while the new model reads the conversation.)');
    } else {
      note('error', 'The model did not switch: ' + (last.msg || 'timed out')); if (last.note) note('info', last.note);
    }
    try { await refresh(); } catch (e) { /* ignore */ }
    render();
  }

  // ---------------------------------------------------------------- saved sessions
  function ago(t) {
    if (!t) return '';
    const m = Math.max(0, Math.round((Date.now() / 1000 - t) / 60));
    if (m < 1) return 'just now';
    if (m < 60) return m + ' min ago';
    if (m < 60 * 24) return Math.round(m / 60) + ' h ago';
    if (m < 60 * 24 * 7) return Math.round(m / 60 / 24) + ' d ago';
    return new Date(t * 1000).toLocaleDateString();
  }
  const folderName = p => String(p || '').split('/').filter(Boolean).pop() || '';
  // ---- selecting sessions: tick several, then group them or delete them in one go
  let selecting = false;
  const selected = new Set();
  let collapsedGroups = [];
  try { collapsedGroups = JSON.parse(localStorage.getItem('colibri.code.groups') || '[]'); } catch (e) { /* no storage */ }
  function saveCollapsed() { try { localStorage.setItem('colibri.code.groups', JSON.stringify(collapsedGroups)); } catch (e) { /* ignore */ } }
  function setSelecting(on) {
    selecting = on; selected.clear(); selBtn.classList.toggle('on', on); selBar.hidden = !on; side.classList.toggle('is-selecting', on); renderSessions();
  }
  function updateSelBar() {
    selCount.textContent = selected.size ? selected.size + ' selected' : 'Select sessions';
    selGroup.disabled = selDelete.disabled = !selected.size;
    selAll.textContent = selected.size === S.sessions.length && selected.size ? 'None' : 'All';
  }
  onSideClosed = () => { if (selecting) setSelecting(false); };
  selBtn.onclick = () => setSelecting(!selecting);
  selDone.onclick = () => setSelecting(false);
  selAll.onclick = () => { if (selected.size === S.sessions.length) selected.clear(); else for (const x of S.sessions) selected.add(x.id); renderSessions(); };
  document.addEventListener('keydown', ev => {                                        // Esc leaves the selecting mode (a dialog on top gets its own Esc first)
    if (ev.key === 'Escape' && selecting && !view.querySelector('.ag-overlay') && view.offsetParent !== null) setSelecting(false);
  });
  selDelete.onclick = () => { if (selected.size) confirmDeleteMany([...selected]); };
  selGroup.onclick = () => { if (selected.size) openGroupDialog([...selected]); };
  function toggleSelected(id) { if (selected.has(id)) selected.delete(id); else selected.add(id); renderSessions(); }
  function sessionRow(x) {
    const del = h('button', 'ag-sess-del', drawn(TRASH, 'ic--sm')); del.title = 'Delete this session'; del.setAttribute('aria-label', 'Delete session');
    del.onclick = ev => { ev.stopPropagation(); confirmDelete(x); };
    const box = h('span', 'ag-sel-box' + (selected.has(x.id) ? ' is-on' : ''), drawn(TICK, 'ic--xs'));
    const item = h('div', 'ag-sess' + (x.id === S.sessionId ? ' is-active' : '') + (selected.has(x.id) ? ' is-selected' : ''),
      selecting ? box : '', h('div', 'ag-sess-main', h('div', 'ag-sess-title', x.title), h('div', 'ag-sess-sub', [folderName(x.workspace), ago(x.updated)].filter(Boolean).join(' · '))), selecting ? '' : del);
    item.dataset.id = x.id; item.tabIndex = 0;
    if (selecting) { item.setAttribute('role', 'checkbox'); item.setAttribute('aria-checked', selected.has(x.id) ? 'true' : 'false'); }
    const act = () => (selecting ? toggleSelected(x.id) : openSession(x.id));
    item.onclick = act;
    item.onkeydown = ev => { if (ev.key === 'Enter' || (selecting && ev.key === ' ')) { ev.preventDefault(); act(); } };
    return item;
  }
  function renderSessions() {
    sessList.replaceChildren();
    for (const id of [...selected]) if (!S.sessions.some(x => x.id === id)) selected.delete(id);          // one that was deleted elsewhere
    if (!S.sessions.length) { sessList.append(h('div', 'ag-side-empty', 'No saved sessions yet. Your conversations appear here and stay until you delete them.')); updateSelBar(); return; }
    const groups = new Map(), loose = [];
    for (const x of S.sessions) { if (x.group) { if (!groups.has(x.group)) groups.set(x.group, []); groups.get(x.group).push(x); } else loose.push(x); }
    for (const x of loose) sessList.append(sessionRow(x));
    for (const [name, items] of groups) {                                              // newest first (the list is already sorted that way)
      const closed = collapsedGroups.includes(name) && !selecting;
      const head = h('div', 'ag-group-head' + (closed ? ' is-closed' : ''), drawn(CHEV, 'ic--xs ag-chev'), h('span', 'ag-group-name', name), h('span', 'ag-group-n', String(items.length)));
      head.tabIndex = 0; head.setAttribute('role', 'button'); head.setAttribute('aria-expanded', closed ? 'false' : 'true');
      const all = items.every(x => selected.has(x.id));
      if (selecting) {                                                                 // a tick on the heading selects the whole group
        const gb = h('span', 'ag-sel-box' + (all ? ' is-on' : ''), drawn(TICK, 'ic--xs')); gb.title = 'Select this group';
        gb.onclick = ev => { ev.stopPropagation(); for (const x of items) { if (all) selected.delete(x.id); else selected.add(x.id); } renderSessions(); };
        head.prepend(gb);
      }
      const flip = () => { collapsedGroups = collapsedGroups.includes(name) ? collapsedGroups.filter(g => g !== name) : collapsedGroups.concat(name); saveCollapsed(); renderSessions(); };
      head.onclick = flip; head.onkeydown = ev => { if (ev.key === 'Enter') { ev.preventDefault(); flip(); } };
      sessList.append(head);
      if (!closed) for (const x of items) sessList.append(sessionRow(x));
    }
    updateSelBar();
  }
  async function loadSessions() {
    if (!S.token) return;
    try { S.sessions = (await api('/agent/sessions')).sessions || []; renderSessions(); } catch (e) { /* the list is a convenience */ }
  }
  let listTimer = null;
  function soon() { clearTimeout(listTimer); listTimer = setTimeout(loadSessions, 400); }
  async function openSession(id) {
    if (id === S.sessionId) return;
    if (S.running) { note('info', 'Stop the current run before opening another session.'); return; }
    try {
      await api('/agent/sessions/open', { id }); resetTimeline(); S.sessionId = null; await refresh();
      if (narrow() && sideOpen) { sideOpen = false; applySide(); }          // a narrow window: the list is an overlay, get out of the way
    }
    catch (e) { note('error', e.message); }
  }
  function confirmDelete(x) {
    let overlay;
    const done = ok => { overlay.remove(); if (ok) removeSession(x); };
    const yes = h('button', 'ag-allow ag-dangerbtn', drawn(TRASH, 'ic--xs'), 'Delete'), no = h('button', 'ag-deny', 'Cancel');
    yes.onclick = () => done(true); no.onclick = () => done(false);
    overlay = h('div', 'ag-overlay', h('div', 'ag-modal', h('div', 'ag-modal-title', drawn(TRASH, 'ic--sm ag-warn-ic'), 'Delete this session?'),
      h('p', '', '“' + x.title + '” and its saved history will be deleted for good. Files it changed stay as they are, but files it deleted can no longer be restored with Undo.'),
      h('div', 'ag-actions', yes, no)));
    overlay.onclick = e => { if (e.target === overlay) done(false); };
    overlay.addEventListener('keydown', e => { if (e.key === 'Escape') done(false); });
    view.append(overlay); no.focus();
  }
  function confirmDeleteMany(ids) {
    let overlay;
    const rows = S.sessions.filter(x => ids.includes(x.id));
    const done = ok => { overlay.remove(); if (ok) removeMany(ids); };
    const yes = h('button', 'ag-allow ag-dangerbtn', drawn(TRASH, 'ic--xs'), 'Delete ' + ids.length), no = h('button', 'ag-deny', 'Cancel');
    yes.onclick = () => done(true); no.onclick = () => done(false);
    const list = h('ul', 'ag-del-list', ...rows.slice(0, 6).map(x => h('li', '', x.title)), rows.length > 6 ? h('li', '', '… and ' + (rows.length - 6) + ' more') : '');
    overlay = h('div', 'ag-overlay', h('div', 'ag-modal', h('div', 'ag-modal-title', drawn(TRASH, 'ic--sm ag-warn-ic'), 'Delete ' + ids.length + ' sessions?'), list,
      h('p', '', 'Their saved history is deleted for good. Files they changed stay as they are, but files they deleted can no longer be restored with Undo.'),
      h('div', 'ag-actions', yes, no)));
    overlay.onclick = e => { if (e.target === overlay) done(false); };
    overlay.addEventListener('keydown', e => { if (e.key === 'Escape') done(false); });
    view.append(overlay); no.focus();
  }
  async function removeMany(ids) {
    try {
      const r = await api('/agent/sessions/delete-many', { ids });
      setSelecting(false); await refresh(); await loadSessions();
      if (r.deleted !== ids.length) note('info', r.deleted + ' of ' + ids.length + ' sessions were deleted (the others were already gone).');
    } catch (e) { note('error', e.message); }
  }
  // group the ticked sessions: type a name or pick an existing group; "Remove from group" empties it
  function openGroupDialog(ids) {
    let overlay;
    const existing = [...new Set(S.sessions.map(x => x.group).filter(Boolean))];
    const inAny = S.sessions.some(x => ids.includes(x.id) && x.group);
    const input = h('input', 'ag-skill-input ag-group-input'); input.placeholder = 'Group name, e.g. Port scanner'; input.maxLength = 40; input.setAttribute('aria-label', 'Group name');
    const chips = h('div', 'ag-group-chips', ...existing.map(g => { const c = h('button', 'ag-chip', g); c.onclick = () => { input.value = g; input.focus(); }; return c; }));
    const close = () => overlay.remove();
    const apply = async name => {
      try { await api('/agent/sessions/group', { ids, group: name }); close(); setSelecting(false); await loadSessions(); } catch (e) { note('error', e.message); }
    };
    const go = h('button', 'ag-allow', ic('check', 'ic--xs'), 'Move to group'), out = h('button', 'ag-ghost', 'Remove from group'), cancel = h('button', 'ag-deny', 'Cancel');
    go.onclick = () => { const n = input.value.trim(); if (!n) { input.focus(); return; } apply(n); };
    out.onclick = () => apply(''); out.hidden = !inAny; cancel.onclick = close;
    input.onkeydown = ev => { if (ev.key === 'Enter') go.onclick(); };
    overlay = h('div', 'ag-overlay', h('div', 'ag-modal', h('div', 'ag-modal-title', 'Group ' + ids.length + (ids.length === 1 ? ' session' : ' sessions')),
      input, existing.length ? h('div', 'ag-sess-sub', 'Or add them to a group you made:') : '', chips, h('div', 'ag-actions', go, out, cancel)));
    overlay.onclick = e => { if (e.target === overlay) close(); };
    overlay.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } });
    view.append(overlay); input.focus();
  }
  async function removeSession(x) {
    try { await api('/agent/sessions/delete', { id: x.id }); await refresh(); await loadSessions(); }
    catch (e) { note('error', e.message); }
  }

  // ---------------------------------------------------------------- events (long poll, resumable)
  // Not a streamed response: WebKit (the colibri window) holds the newest chunk of a stream back until
  // another arrives, so events showed up one keepalive late. A long poll returns complete responses.
  async function stream() {
    if (ctl) return;
    const mine = ctl = new AbortController();
    try {
      while (!mine.signal.aborted) {
        let r;
        try { r = await fetch('/agent/poll?wait=15&after=' + S.seq, { signal: mine.signal, headers: { 'X-Colibri-UI': '1', 'X-Colibri-Agent': S.token } }); }
        catch (e) { if (mine.signal.aborted) break; await sleep(1500); continue; }
        if (r.status === 409) break;                       // no session: refresh() starts us again when one appears
        if (!r.ok) { await sleep(1500); continue; }
        let data; try { data = await r.json(); } catch (e) { await sleep(1000); continue; }
        S.beat = Date.now();
        for (const e of data.events) { try { handle(e); } catch (err) { /* a bad event must not stop the loop */ } }
      }
    } finally { if (ctl === mine) ctl = null; }
  }

  // ---------------------------------------------------------------- actions
  async function submit(override) {
    const text = typeof override === 'string' ? override : box.value.trim(); if (!text || S.running) return;
    clearPlanBar(); S.histAt = undefined;
    if (typeof override !== 'string' && slashQuery() !== null) return;          // the picker is open on a "/skills ..." line: nothing is sent
    const attached = typeof override === 'string' ? [] : (S.attached || []).map(a => a.id);
    try {
      await api('/agent/message', attached.length ? { text, skills: attached } : { text });
      if (typeof override !== 'string') { box.value = ''; grow(); S.attached = []; renderAttached(); closeSlash(); }
      touched(); S.running = true; render(); stream();
    }
    catch (e) { note('error', e.message); }
  }
  function stopRun() { api('/agent/stop', {}).catch(e => note('error', e.message)); }
  send.onclick = () => (S.running ? stopRun() : submit());
  // after a Plan-mode answer: one click to carry the plan out
  function clearPlanBar() { if (S.planbar) { S.planbar.remove(); S.planbar = null; } }
  function planBar() {
    clearPlanBar();
    const go = h('button', 'ag-allow', ic('check', 'ic--xs'), 'Build this plan');
    go.title = 'Switch to Build mode (it asks before each edit and command) and carry out the plan';
    go.onclick = async () => { await setMode('build'); if (S.mode === 'build') submit('Go ahead and carry out the plan you just described.'); };
    S.planbar = h('div', 'ag-planbar', h('span', '', 'Plan ready?'), go);
    timeline.append(S.planbar); scroll();
  }
  box.oninput = () => { grow(); render(); if (slashQuery() === null) closeSlash(); else if (!slashOpen() || !slash.loaded) openSlash(); else { slash.at = 0; renderSlash(); } };
  document.addEventListener('click', e => { if (slashOpen() && !composer.contains(e.target)) closeSlash(); });
  box.onkeydown = e => {
    if (slashKey(e)) return;
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); if (!S.running) submit(); return; }
    // Up / Down walk through the messages sent before (only from an empty box or while already walking, so cursor keys keep working)
    const hist = S.hist || [];
    if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && hist.length && (box.value === '' || S.histAt !== undefined) && !e.shiftKey) {
      e.preventDefault();
      let at = S.histAt === undefined ? hist.length : S.histAt;
      at = e.key === 'ArrowUp' ? Math.max(0, at - 1) : at + 1;
      if (at >= hist.length) { S.histAt = undefined; box.value = ''; } else { S.histAt = at; box.value = hist[at]; }
      grow(); render();
    }
  };
  view.addEventListener('keydown', e => { if (e.key === 'Escape' && S.running && !selecting) { e.preventDefault(); stopRun(); } });      // (while selecting, Esc only leaves that mode)
  fresh.onclick = async () => {
    try { await api('/agent/sessions/new', {}); resetTimeline(); S.sessionId = null; loadSessions(); } catch (e) { note('error', e.message); }
  };
  newBtn.onclick = () => { if (!fresh.disabled) fresh.onclick(); if (narrow() && sideOpen) { sideOpen = false; applySide(); } };

  // for the native window (title-bar workspace picker and mode switch)
  window.colibriAgent = { setWorkspace, setMode, state: () => ({ workspace: S.workspace, mode: S.mode, running: S.running }) };

  showEmpty();
  renderOpts();
  refresh().catch(() => {});
  setInterval(() => { if (!document.hidden) refresh().catch(() => {}); }, 2500);
})();
