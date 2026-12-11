// Drives the real Agent view in Chromium (Playwright): Send, Allow, Deny, Stop, and hostile HTML staying inert.
// Run through browser_smoke.py, which starts the server and a scripted fake model.
const { chromium } = require(process.env.PW + '/playwright');
let PAGE = null, OUT_ERRORS = [];
(async () => {
  const [url, ws] = process.argv.slice(2);
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || '/usr/bin/chromium', args: ['--no-sandbox', '--disable-gpu'] });
  const ctx = await browser.newContext({ viewport: { width: 1300, height: 900 } });
  await ctx.addInitScript(() => { try { localStorage.setItem('colibri.local.welcomed', '1'); } catch (e) {} });
  const page = await ctx.newPage();
  PAGE = page;
  const out = { errors: [], steps: {} };
  OUT_ERRORS = out.errors;
  page.on('pageerror', e => { if (!/sandboxed/.test(e.message)) out.errors.push(e.message); });
  await page.goto(url + '#agent');
  await page.waitForFunction(() => window.colibriAgent && document.querySelector('.ag-input'));
  const send = async text => { await page.fill('.ag-input', text); await page.click('.ag-send'); };
  const note = async () => page.locator('.ag-note').allTextContents();

  // the rail: Colibri Code is the second item, right after Chat
  out.steps.railOrder = await page.$$eval('.railbtn[data-view]', els => els.map(e => e.dataset.view));
  out.steps.railTip = await page.getAttribute('.railbtn[data-view="agent"]', 'data-tip');
  out.steps.viewTitle = (await page.textContent('#topTitle')).trim();
  out.steps.emptyShownAtStart = await page.locator('.ag-empty').count();
  out.steps.sendDisabledWhenEmpty = !(await page.isEnabled('.ag-send'));

  // no workspace yet: the page says so
  await send('hello');
  await page.waitForSelector('.ag-note.ag-error');
  out.steps.noWorkspace = (await note()).join('|');

  // type the path, then take a while to press Set: the page re-reads the server's (empty) workspace every 2.5 s and must not wipe the box
  await page.fill('.ag-ws', ws);
  await page.waitForTimeout(6000);
  out.steps.boxKeptWhileTyping = await page.inputValue('.ag-ws');
  await page.press('.ag-ws', 'Enter');
  await page.waitForFunction(w => document.querySelector('.ag-ws').value === w, ws);

  // A: read a hostile file, then an edit that needs approval -> Allow
  await send('flow A');
  await page.waitForSelector('.ag-approve');
  out.steps.xssAtApproval = await page.evaluate(() => ({ flag: window.__xss || null, imgs: document.querySelectorAll('#view-agent img').length, scripts: document.querySelectorAll('#view-agent script').length }));
  out.steps.alwaysButton = await page.locator('.ag-approve .ag-always').count();
  // the Edits dropdown: it opens with three choices, the click changes the policy on the server, and it survives the page's refresh
  out.steps.editsDropdown = { before: (await page.locator('.ag-edits-btn').textContent()).replace(/\s+/g, ' ').trim() };
  await page.click('.ag-edits-btn');
  out.steps.editsDropdown.rows = await page.locator('.ag-edits-menu .ag-em-row').count();
  await page.click('.ag-edits-menu .ag-em-row:has-text("Always approve")');
  await page.waitForTimeout(3200);
  out.steps.editsDropdown.after = (await page.locator('.ag-edits-btn').textContent()).replace(/\s+/g, ' ').trim();
  await page.click('.ag-edits-btn'); await page.click('.ag-edits-menu .ag-em-row:has-text("Manual approve")');
  out.steps.diffShown = (await page.locator('.ag-diff').first().textContent()).trim();
  await page.click('.ag-approve button:has-text("Allow")');
  await page.waitForFunction(() => /Finished A/.test(document.querySelector('.ag-timeline').textContent));
  out.steps.finalText = (await page.locator('.ag-assistant').last().textContent());
  out.steps.xssAtEnd = await page.evaluate(() => ({ flag: window.__xss || null, imgs: document.querySelectorAll('#view-agent img').length, badElements: document.querySelectorAll('#view-agent .ag-msg img, #view-agent .ag-msg script, #view-agent .ag-msg a, #view-agent .ag-msg iframe, #view-agent .ag-msg svg, #view-agent .ag-msg style, #view-agent .ag-msg input, #view-agent .ag-msg form').length }));
  out.steps.undo = { before: await page.locator('.ag-undo').count() };
  await page.click('.ag-undo');
  await page.waitForSelector('.ag-undone');
  out.steps.undo.fileAfter = require('fs').readFileSync(require('path').join(process.argv[3], 'f.txt'), 'utf8');
  out.steps.undo.undone = await page.locator('.ag-undone').count(); out.steps.undo.buttons = await page.locator('.ag-undo').count();
  out.steps.md = await page.evaluate(() => {
    const last = [...document.querySelectorAll('.ag-assistant')].pop();
    return { strong: last.querySelectorAll('strong').length, icode: last.querySelectorAll('.ag-icode').length, heading: (last.querySelector('.ag-h') || {}).textContent,
             li: last.querySelectorAll('li').length, em: last.querySelectorAll('em').length, blocks: last.querySelectorAll('.ag-codeblock').length, copy: last.querySelectorAll('.ag-copy').length,
             code: (last.querySelector('.ag-codeblock pre') || {}).textContent, anchors: last.querySelectorAll('a').length };
  });
  out.steps.meter = await page.evaluate(() => { const m = document.querySelector('.ag-meter'); return { hidden: m.hidden, text: m.textContent }; });
  out.steps.notStopAfterA = (await page.locator('.ag-send.is-stop').count()) === 0;
  await page.fill('.ag-input', 'typing');
  out.steps.sendEnabledWhenTyped = await page.isEnabled('.ag-send');
  await page.fill('.ag-input', '');
  await page.screenshot({ path: process.env.SHOT || '/tmp/agent-smoke.png' });

  // B: new session, edit needs approval -> Deny
  await page.click('.ag-new');
  await page.waitForFunction(() => document.querySelectorAll('.ag-card').length === 0);
  out.steps.emptyShownAfterNew = await page.locator('.ag-empty').count();
  await send('flow B');
  await page.waitForSelector('.ag-approve');
  await page.click('.ag-approve button:has-text("Deny")');
  await page.waitForFunction(() => /Finished B/.test(document.querySelector('.ag-timeline').textContent));
  out.steps.denied = (await page.locator('.ag-approve').allTextContents()).join('|');

  // C: the model hangs -> Stop
  await send('flow C');
  await page.waitForFunction(() => /waiting for the model/.test(document.querySelector('.ag-status').textContent));
  out.steps.stopButtonWhileRunning = { isStop: (await page.locator('.ag-send.is-stop').count()) === 1, title: await page.getAttribute('.ag-send', 'title'), enabled: await page.isEnabled('.ag-send') };
  await page.focus('.ag-input');
  await page.click('.ag-side-select');                       // while selecting, Esc only leaves the selecting mode: the run keeps going
  await page.keyboard.press('Escape');
  await page.waitForTimeout(250);
  out.steps.escWhileSelecting = { selecting: await page.locator('.ag-selbar').isVisible(), stillRunning: (await page.locator('.ag-send.is-stop').count()) === 1 };
  await page.keyboard.press('Escape');                      // Esc stops the run
  await page.waitForFunction(() => /Stopped/.test(document.querySelector('.ag-timeline').textContent));
  out.steps.stoppedNote = (await note()).join('|');
  out.steps.stopStateCleared = (await page.locator('.ag-send.is-stop').count()) === 0;

  // Auto: a plain-words confirmation the first time; Cancel keeps the mode; the second time there is no dialog
  await page.click('.ag-m-auto');
  await page.waitForSelector('.ag-modal');
  out.steps.autoDialogText = await page.textContent('.ag-modal');
  await page.click('.ag-modal button:has-text("Cancel")');
  out.steps.modeAfterCancel = await page.$eval('.ag-mode.on', e => e.dataset.mode);
  await page.click('.ag-m-auto');
  await page.click('.ag-modal button:has-text("Turn on Auto")');
  await page.waitForFunction(() => document.querySelector('.ag-m-auto.on'));
  await page.click('.ag-m-build');
  await page.waitForFunction(() => document.querySelector('.ag-m-build.on'));
  await page.click('.ag-m-auto');
  await page.waitForFunction(() => document.querySelector('.ag-m-auto.on'));
  out.steps.noSecondDialog = (await page.locator('.ag-modal').count()) === 0;
  await page.click('.ag-m-build');

  // reload: the timeline comes back from the server (event replay)
  await page.reload();
  await page.waitForFunction(() => window.colibriAgent && document.querySelectorAll('.ag-msg').length > 0);
  out.steps.replayedMessages = await page.locator('.ag-msg').count();

  // saved sessions: listed, opened (the conversation comes back), deleted (with a confirmation)
  await page.waitForFunction(() => document.querySelectorAll('.ag-sess').length === 2);
  out.steps.sidePanelOpen = await page.locator('.ag-side.is-open').count();
  out.steps.sessionTitles = await page.$$eval('.ag-sess .ag-sess-title', els => els.map(e => e.textContent));
  out.steps.activeBefore = await page.$eval('.ag-sess.is-active .ag-sess-title', e => e.textContent);
  await page.click('.ag-sess:has-text("flow A")');
  await page.waitForFunction(() => /Finished A/.test(document.querySelector('.ag-timeline').textContent));
  out.steps.undo.afterReloadUndone = await page.locator('.ag-undone').count(); out.steps.undo.afterReloadButtons = await page.locator('.ag-undo').count();   // replayed from disk
  out.steps.openedA = {
    active: await page.$eval('.ag-sess.is-active .ag-sess-title', e => e.textContent),
    xss: await page.evaluate(() => ({ flag: window.__xss || null, imgs: document.querySelectorAll('#view-agent img').length, badElements: document.querySelectorAll('#view-agent .ag-msg img, #view-agent .ag-msg script, #view-agent .ag-msg a, #view-agent .ag-msg iframe, #view-agent .ag-msg svg, #view-agent .ag-msg style, #view-agent .ag-msg input, #view-agent .ag-msg form').length })),
    cards: await page.locator('.ag-card').count() };
  // the chat page's conversation sidebar stays out of Colibri Code, even when it was left open in the chat view
  out.steps.chatNav = await page.evaluate(() => {
    const app = document.getElementById('app'); app.dataset.nav = 'open';
    const nav = document.querySelector('.nav'), view = document.getElementById('view-agent');
    const r = { navShown: getComputedStyle(nav).visibility !== 'hidden' && nav.getBoundingClientRect().width > 0, toggleShown: getComputedStyle(document.getElementById('navToggle')).display !== 'none',
                viewLeft: Math.round(view.getBoundingClientRect().left), railW: Math.round(document.querySelector('.rail').getBoundingClientRect().width) };
    app.dataset.nav = 'closed';
    return r;
  });
  // narrow window: shrinking closes the list (it would cover the work); opened by hand it is an overlay with a backdrop, and choosing a session closes it
  await page.setViewportSize({ width: 700, height: 800 });
  await page.waitForTimeout(300);
  out.steps.narrowAutoClosed = await page.locator('.ag-side.is-open').count();
  await page.click('.ag-side-toggle');
  await page.waitForSelector('.ag-side.is-open');
  await page.waitForTimeout(350);                                // the width eases in
  out.steps.scrim = await page.evaluate(() => { const s = document.querySelector('.ag-scrim'); return s ? getComputedStyle(s).display : 'none'; });
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT.replace('.png', '-narrow.png') });
  out.steps.narrow = await page.evaluate(() => {
    const r = e => e.getBoundingClientRect(), side = r(document.querySelector('.ag-side')), wrap = r(document.querySelector('.ag-wrap'));
    const top = document.elementFromPoint(side.left + 20, side.top + 120);
    return { sideW: Math.round(side.width), sideH: Math.round(side.height), wrapW: Math.round(wrap.width), onTop: !!(top && top.closest('.ag-side')) };
  });
  await page.click('.ag-sess:has-text("flow B")');
  await page.waitForFunction(() => /Finished B/.test(document.querySelector(".ag-timeline").textContent));
  await page.waitForTimeout(300);
  out.steps.narrowClosed = await page.locator('.ag-side.is-open').count();
  await page.click('.ag-input');
  out.steps.narrowComposer = await page.evaluate(() => document.activeElement.classList.contains('ag-input'));
  await page.click('.ag-side-toggle');                                  // open it again, then a click outside (the backdrop) closes it
  await page.waitForSelector('.ag-side.is-open');
  await page.mouse.click(660, 400);
  await page.waitForTimeout(200);
  out.steps.scrimClosed = await page.locator('.ag-side.is-open').count();
  await page.setViewportSize({ width: 1300, height: 800 });
  await page.waitForTimeout(300);
  out.steps.wideReopened = await page.locator('.ag-side.is-open').count();      // back to a wide window: the list comes back by itself
  // in between (901 to 1100px) the list sits beside the work: nothing in the header or the composer may spill out of its box
  out.steps.midWidths = {};
  for (const w of [920, 1000, 1080]) {
    await page.setViewportSize({ width: w, height: 800 });
    await page.waitForTimeout(250);
    out.steps.midWidths[w] = await page.evaluate(() => {
      const spill = el => { const box = el.getBoundingClientRect(); return [...el.querySelectorAll('*')].filter(c => { const r = c.getBoundingClientRect(); return r.width > 0 && (r.right > box.right + 1 || r.left < box.left - 1); }).length; };
      const q = sel => document.querySelector(sel);
      return { listOpen: !!q('.ag-side.is-open'), wrap: Math.round(q('.ag-wrap').getBoundingClientRect().width), head: spill(q('.ag-head')), composer: spill(q('.ag-composer')),
               pageX: document.documentElement.scrollWidth > document.documentElement.clientWidth };
    });
    if (w === 1000 && process.env.SHOT) await page.screenshot({ path: process.env.SHOT.replace('.png', '-mid.png') });
  }
  await page.setViewportSize({ width: 1300, height: 800 });
  await page.waitForTimeout(250);
  // the sidebar collapses to a slim strip and opens again from its own button; no clock button, no Set button
  out.steps.noOldButtons = { hist: await page.locator('.ag-hist').count(), set: await page.locator('.ag-head button:has-text("Set")').count() };
  const widths = () => page.evaluate(() => ({ open: !!document.querySelector('.ag-side.is-open'), side: Math.round(document.querySelector('.ag-side').getBoundingClientRect().width),
                                                wrap: Math.round(document.querySelector('.ag-wrap').getBoundingClientRect().width), toggleSeen: !!document.querySelector('.ag-side-toggle').offsetParent }));
  out.steps.sideBefore = await widths();
  await page.click('.ag-side-toggle'); await page.waitForTimeout(350);
  out.steps.sideCollapsed = await widths();
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT.replace('.png', '-collapsed.png') });
  await page.reload(); await page.waitForFunction(() => window.colibriAgent && document.querySelector('.ag-input')); await page.waitForTimeout(500);
  out.steps.sideCollapsedAfterReload = await widths();                           // a wide window remembers the choice
  await page.click('.ag-side-toggle'); await page.waitForTimeout(350);
  out.steps.sideReopened = await widths();
  // a typed path is applied only by Enter: leaving the box (Alt-Tab, clicking Browse or the page) must not move the workspace
  const other = require('fs').mkdtempSync(require('path').join(require('os').tmpdir(), 'agent-blur-'));
  const serverWs = () => page.evaluate(async () => { const r = await fetch('/agent/state', { headers: { 'X-Colibri-UI': '1' } }); return (await r.json()).workspace; });
  await page.fill('.ag-ws', other);
  out.steps.hintShown = await page.locator('.ag-ws-hint').isVisible();
  await page.click('.ag-timeline');
  await page.waitForTimeout(600);
  out.steps.blurLeftItAlone = (await serverWs()) === ws;
  out.steps.typedTextKept = (await page.inputValue('.ag-ws')) === other;
  await page.press('.ag-ws', 'Enter');
  await page.waitForFunction(async o => { const r = await fetch('/agent/state', { headers: { 'X-Colibri-UI': '1' } }); return (await r.json()).workspace === o; }, other);
  out.steps.enterApplied = true;
  await page.waitForFunction(() => document.querySelector('.ag-ws-hint').hidden);
  out.steps.hintGone = !(await page.locator('.ag-ws-hint').isVisible());
  await page.fill('.ag-ws', ws); await page.press('.ag-ws', 'Enter');            // back to the test's folder
  await page.waitForFunction(async o => { const r = await fetch('/agent/state', { headers: { 'X-Colibri-UI': '1' } }); return (await r.json()).workspace === o; }, ws);
  await page.waitForSelector('.ag-side.is-open');
  // select several sessions: tick, group them, fold the group, take them out again, ask to delete them
  const sel = {};
  out.steps.sel = sel;
  sel.total = await page.locator('.ag-sess').count();
  await page.click('.ag-side-select');
  sel.boxes = await page.locator('.ag-sess .ag-sel-box').count();
  sel.trashHidden = await page.locator('.ag-sess .ag-sess-del').count();
  sel.barShown = await page.locator('.ag-selbar').isVisible();
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT.replace('.png', '-select.png') });
  const activeBefore = await page.$eval('.ag-sess.is-active .ag-sess-title', e => e.textContent);
  await page.click('.ag-sess:has-text("flow A")');
  sel.stayedOnSession = (await page.$eval('.ag-sess.is-active .ag-sess-title', e => e.textContent)) === activeBefore;   // a click selects, it does not open
  sel.one = await page.textContent('.ag-selbar-n');
  await page.click('.ag-selbar-btn:has-text("All")');
  sel.all = await page.textContent('.ag-selbar-n');
  await page.click('.ag-selbar-btn:has-text("Group")');
  await page.fill('.ag-group-input', 'Pair');
  await page.click('.ag-modal button:has-text("Move to group")');
  await page.waitForSelector('.ag-group-head');
  sel.afterGroup = { heads: await page.$$eval('.ag-group-head', els => els.map(e => e.textContent.replace(/\s+/g, ' ').trim())), selecting: await page.locator('.ag-selbar').isVisible(), rows: await page.locator('.ag-sess').count() };
  await page.click('.ag-group-head');
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT.replace('.png', '-groups.png') });
  sel.folded = await page.locator('.ag-sess').count();
  await page.click('.ag-group-head');
  sel.unfolded = await page.locator('.ag-sess').count();
  await page.click('.ag-side-select');
  await page.click('.ag-group-head .ag-sel-box');                                // the tick on the heading selects the whole group
  sel.groupTick = await page.textContent('.ag-selbar-n');
  await page.click('.ag-selbar-btn:has-text("Group")');
  await page.click('.ag-modal button:has-text("Remove from group")');
  await page.waitForFunction(() => !document.querySelector('.ag-group-head'));
  sel.afterRemove = await page.locator('.ag-group-head').count();
  await page.click('.ag-side-select');
  await page.click('.ag-selbar-btn:has-text("All")');
  await page.click('.ag-selbar-btn:has-text("Delete")');
  sel.deleteDialog = (await page.textContent('.ag-modal')).replace(/\s+/g, ' ');
  await page.click('.ag-modal button:has-text("Cancel")');
  sel.afterCancel = await page.locator('.ag-sess').count();
  await page.keyboard.press('Escape');                                           // leaves the selecting mode
  await page.waitForTimeout(150);
  sel.escaped = await page.locator('.ag-selbar').isVisible();
  await page.hover('.ag-sess:has-text("flow B")');
  await page.click('.ag-sess:has-text("flow B") .ag-sess-del');
  out.steps.deleteDialog = await page.textContent('.ag-modal');
  await page.click('.ag-modal button:has-text("Cancel")');
  out.steps.afterCancel = await page.locator('.ag-sess').count();
  await page.hover('.ag-sess:has-text("flow B")');
  await page.click('.ag-sess:has-text("flow B") .ag-sess-del');
  await page.click('.ag-modal button:has-text("Delete")');
  await page.waitForFunction(() => document.querySelectorAll('.ag-sess').length === 1);
  out.steps.afterDeleteB = await page.$$eval('.ag-sess .ag-sess-title', els => els.map(e => e.textContent));
  await page.click('.ag-side-select');                       // the one that is open, deleted through the selection bar: the page goes back to the empty state
  await page.click('.ag-selbar-btn:has-text("All")');
  await page.click('.ag-selbar-btn:has-text("Delete")');
  await page.click('.ag-modal button:has-text("Delete 1")');
  await page.waitForFunction(() => document.querySelectorAll('.ag-sess').length === 0 && document.querySelector('.ag-empty'));
  out.steps.afterDeleteAll = { empty: await page.locator('.ag-empty').count(), sideEmpty: await page.locator('.ag-side-empty').count(), cards: await page.locator('.ag-card').count() };
  // changing the model: pick, confirm (Cancel does nothing), watch the progress, then a model that fails to start
  await page.click('.ag-modelbtn');
  await page.waitForSelector('.ag-mrow');
  out.steps.models = { rows: await page.$$eval('.ag-mrow', rows => rows.map(r => ({ name: r.querySelector('.ag-sess-title').textContent, text: r.textContent, disabled: r.disabled }))) };
  await page.click('.ag-mrow:has-text("qwen3-coder-30b")');
  out.steps.models.dialog = await page.textContent('.ag-modal');
  await page.click('.ag-modal button:has-text("Cancel")');
  out.steps.models.usedAfterCancel = await page.evaluate(() => fetch('/models/jobs', { headers: { 'X-Colibri-UI': '1' } }).then(r => r.json()).then(j => j.jobs.length));
  await page.click('.ag-modelbtn');
  await page.click('.ag-mrow:has-text("qwen3-coder-30b")');
  await page.click('.ag-modal button:has-text("Switch")');
  await page.waitForFunction(() => /loading the new model/.test(document.querySelector('.ag-status').textContent));
  out.steps.models.banner = await page.textContent('.ag-status');
  await page.fill('.ag-input', 'a message while switching');
  out.steps.models.sendBlocked = await page.isDisabled('.ag-send');
  await page.fill('.ag-input', '');
  await page.waitForFunction(() => /Now using qwen3-coder-30b/.test(document.querySelector('.ag-timeline').textContent));
  out.steps.models.done = await page.textContent('.ag-timeline');
  await page.click('.ag-modelbtn');
  await page.click('.ag-mrow:has-text("flaky-model")');
  await page.click('.ag-modal button:has-text("Switch")');
  await page.waitForFunction(() => /did not switch/.test(document.querySelector('.ag-timeline').textContent));
  out.steps.models.failed = await page.textContent('.ag-timeline');

  // the folder picker: browse into a sub-folder, use it; hidden folders appear on request; Cancel changes nothing
  const before = await page.inputValue('.ag-ws');
  await page.click('.ag-browse');
  await page.waitForSelector('.ag-folder');
  out.steps.picker = { first: await page.$$eval('.ag-folder-name', els => els.map(e => e.textContent)), msg: await page.textContent('.ag-pick-msg') };
  await page.click('.ag-check input');
  await page.waitForFunction(() => [...document.querySelectorAll('.ag-folder-name')].some(e => e.textContent === '.hid'));
  await page.click('.ag-check input');
  await page.click('.ag-folder:has-text("sub")');
  await page.waitForFunction(() => /\/sub/.test(document.querySelector('.ag-pick-msg').textContent));
  out.steps.picker.inSub = await page.textContent('.ag-pick-msg');
  await page.click('.ag-picker button:has-text("Cancel")');
  out.steps.picker.afterCancel = await page.inputValue('.ag-ws');
  await page.click('.ag-browse');
  await page.waitForSelector('.ag-folder');
  await page.click('.ag-folder:has-text("sub")');
  await page.waitForFunction(() => /\/sub/.test(document.querySelector('.ag-pick-msg').textContent));
  await page.click('.ag-picker button:has-text("Use this folder")');
  await page.waitForFunction(old => document.querySelector('.ag-ws').value !== old, before);
  out.steps.picker.chosen = await page.inputValue('.ag-ws');
  await page.fill('.ag-ws', before);
  await page.press('.ag-ws', 'Enter');                                               // back to the main workspace
  await page.waitForFunction(async old => { const r = await fetch('/agent/state', { headers: { 'X-Colibri-UI': '1' } }); return (await r.json()).workspace === old; }, before);
  await page.waitForTimeout(400);                                                    // the page has handled its own answer too
  await page.click('.ag-browse');
  await page.waitForSelector('.ag-folder');
  await page.click('.ag-picker .ag-modal-title');                                    // focus is in the dialog, as for a person
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.ag-picker'));

  // Plan mode: after the answer a bar offers to carry the plan out (Build mode, then a message)
  await page.click('.ag-m-plan');
  await page.waitForFunction(() => document.querySelector('.ag-m-plan').classList.contains('on'));
  await send('flow P');
  await page.waitForSelector('.ag-planbar');
  out.steps.planBar = (await page.textContent('.ag-planbar')).trim();
  await page.click('.ag-planbar button');
  await page.waitForFunction(() => /Built it/.test(document.querySelector('.ag-timeline').textContent));
  out.steps.afterBuild = { mode: await page.evaluate(() => document.querySelector('.ag-mode.on').dataset.mode), bar: await page.locator('.ag-planbar').count() };
  console.log(JSON.stringify(out));
  await browser.close();
})().catch(async e => {
  let state = null;
  try { state = await PAGE.evaluate(() => ({ status: (document.querySelector('.ag-status') || {}).textContent, timeline: document.querySelector('.ag-timeline').textContent.slice(-300), send: document.querySelector('.ag-send').className, active: document.activeElement && document.activeElement.className })); } catch (x) { /* page gone */ }
  console.log(JSON.stringify({ fatal: String(e), errors: OUT_ERRORS, at: String(e.stack || "").split("\n").filter(l => l.includes("browser_smoke.js")).slice(0, 2).join(" | "), state }));
  process.exit(1);
});
