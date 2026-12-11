// Drives Colibri Code's Think / effort / Search controls and the mode colors in Chromium (Playwright). Run through browser_options.py.
const { chromium } = require(process.env.PW + '/playwright');
let PAGE = null;
(async () => {
  const [url, ws] = process.argv.slice(2);
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || '/usr/bin/chromium', args: ['--no-sandbox', '--disable-gpu'] });
  const ctx = await browser.newContext({ viewport: { width: 1300, height: 900 } });
  await ctx.addInitScript(() => { try { localStorage.setItem('colibri.local.welcomed', '1'); } catch (e) {} });
  const page = await ctx.newPage();
  PAGE = page;
  const out = { errors: [], steps: {} };
  page.on('pageerror', e => { if (!/sandboxed/.test(e.message)) out.errors.push(e.message); });
  await page.goto(url + '#agent');
  await page.waitForFunction(() => window.colibriAgent && document.querySelector('.ag-think-btn'));
  await page.waitForTimeout(500);
  const opts = () => page.evaluate(() => {
    const eff = document.querySelector('.ag-effort'), sp = document.querySelector('.ag-speed');
    return { think: document.querySelector('.ag-think-btn').classList.contains('on'), search: document.querySelector('.ag-search-btn').classList.contains('on'),
             effortHidden: eff.hidden, effortName: document.querySelector('.ag-effort-name').textContent, effortTitle: eff.title,
             speedHidden: sp.hidden, speed: sp.textContent };
  });
  const menu = () => page.evaluate(() => ({
    open: !document.querySelector('.ag-effort-menu:not(.ag-edits-menu)').hidden,
    rows: [...document.querySelectorAll('.ag-effort-menu:not(.ag-edits-menu) .ag-em-row')].map(r => ({ effort: r.dataset.effort, title: r.querySelector('.ag-em-title').textContent,
      desc: r.querySelector('.ag-em-desc').textContent, num: r.querySelector('.ag-em-num').textContent, current: r.classList.contains('is-current') })),
    foot: (document.querySelector('.ag-em-foot') || {}).textContent }));
  const server = () => page.evaluate(() => fetch('/agent/state', { headers: { 'X-Colibri-UI': '1' } }).then(r => r.json()).then(s => ({ thinking: s.thinking, effort: s.effort, search: s.search })));

  out.steps.initial = await opts();
  await page.click('.ag-think-btn');
  await page.waitForFunction(() => !document.querySelector('.ag-effort').hidden);
  out.steps.thinkOn = await opts();
  await page.click('.ag-effort');
  await page.waitForFunction(() => !document.querySelector('.ag-effort-menu:not(.ag-edits-menu)').hidden);
  out.steps.menuBefore = await menu();
  await page.keyboard.press('Escape');                                   // Escape closes the menu (and does not stop anything)
  out.steps.menuAfterEscape = (await menu()).open;
  await page.click('.ag-effort');
  await page.click('.ag-em-row[data-effort="low"]');
  await page.waitForFunction(() => document.querySelector('.ag-effort-name').textContent === 'Low');
  await page.click('.ag-search-btn');
  await page.waitForFunction(() => document.querySelector('.ag-search-btn').classList.contains('on'));
  await page.waitForTimeout(300);
  out.steps.afterClicks = await opts();
  out.steps.serverAfterClicks = await server();
  await page.reload();                                                  // remembered by the server, not the page
  await page.waitForFunction(() => window.colibriAgent && document.querySelector('.ag-think-btn.on'));
  out.steps.afterReload = await opts();

  // a run in Build: the model thinks (hostile text in its reasoning), searches the web (Build: asks), then answers
  await page.fill('.ag-ws', ws);
  await page.press('.ag-ws', 'Enter');
  await page.waitForFunction(w => document.querySelector('.ag-ws').value === w, ws);
  out.steps.wrapMode = await page.$eval('.ag-wrap', e => e.dataset.mode);
  await page.fill('.ag-input', 'what is new in python');
  await page.click('.ag-send');
  await page.waitForSelector('.ag-approve');
  out.steps.approval = (await page.textContent('.ag-approve')).trim();
  out.steps.thinkWhileAsking = await page.locator('.ag-think').count();
  await page.click('.ag-approve button:has-text("Allow")');
  await page.waitForFunction(() => /the answer/.test(document.querySelector('.ag-timeline').textContent) && !document.querySelector('.ag-send.is-stop'));
  await page.waitForTimeout(400);
  out.steps.run = await page.evaluate(() => ({
    thinks: [...document.querySelectorAll('.ag-think')].map(d => ({ sum: d.querySelector('summary').textContent, text: d.querySelector('.ag-think-text').textContent })),
    card: (document.querySelector('.ag-card .ag-sum2') || {}).textContent, state: (document.querySelector('.ag-card .ag-state') || {}).textContent,
    xss: window.__xss || null, imgs: document.querySelectorAll('#view-agent img').length, scripts: document.querySelectorAll('#view-agent .ag-timeline script').length }));
  out.steps.afterRun = await opts();
  await page.click('.ag-effort');
  out.steps.menuAfterRun = await menu();
  await page.keyboard.press('Escape');

  // Plan mode: the composer and the next message take Plan's color; the Build message keeps its own
  await page.click('.ag-m-plan');
  await page.waitForFunction(() => document.querySelector('.ag-wrap').dataset.mode === 'plan');
  await page.fill('.ag-input', 'plan something');
  await page.click('.ag-send');
  await page.waitForFunction(() => document.querySelectorAll('.ag-user').length === 2 && !document.querySelector('.ag-send.is-stop'));
  await page.waitForTimeout(300);
  out.steps.bubbles = await page.evaluate(() => [...document.querySelectorAll('.ag-user')].map(b => ({ cls: b.className, title: b.title,
    bg: getComputedStyle(b).backgroundColor, border: getComputedStyle(b).borderTopColor })));
  out.steps.composer = await page.evaluate(() => { const c = document.querySelector('.ag-composer'); return { border: getComputedStyle(c).borderTopColor }; });
  await page.screenshot({ path: process.env.SHOT_DIR + '/dark-plan.png' });
  await page.evaluate(() => { document.documentElement.dataset.theme = 'light'; });
  await page.waitForTimeout(200);
  await page.click('.ag-effort');
  await page.screenshot({ path: process.env.SHOT_DIR + '/light-plan-menu.png' });
  await page.keyboard.press('Escape');
  await page.setViewportSize({ width: 640, height: 820 });
  await page.waitForTimeout(300);
  out.steps.narrow = await page.evaluate(() => { const f = document.querySelector('.ag-foot').getBoundingClientRect(), c = document.querySelector('.ag-composer').getBoundingClientRect(); return { footRight: Math.round(f.right), composerRight: Math.round(c.right), scrollW: document.documentElement.scrollWidth, w: window.innerWidth }; });
  await page.screenshot({ path: process.env.SHOT_DIR + '/light-narrow.png' });
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await page.setViewportSize({ width: 1300, height: 900 });
  await page.reload();                                                  // the thinking and the bubble colors come back from the saved events
  await page.waitForFunction(() => window.colibriAgent && document.querySelectorAll('.ag-think').length > 0);
  out.steps.replayedThinks = await page.locator('.ag-think').count();
  out.steps.replayedBubbles = await page.$$eval('.ag-user', els => els.map(e => e.dataset.mode));
  console.log(JSON.stringify(out));
  await browser.close();
})().catch(async e => {
  let state = null;
  try { state = await PAGE.evaluate(() => ({ timeline: document.querySelector('.ag-timeline').textContent.slice(-300) })); } catch (x) { /* page gone */ }
  console.log(JSON.stringify({ fatal: String(e), at: String(e.stack || '').split('\n').filter(l => l.includes('browser_options.js')).slice(0, 2).join(' | '), state }));
  process.exit(1);
});
