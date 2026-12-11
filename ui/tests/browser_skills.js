// Drives the skill card (`save_skill`) and the Skills panel in Chromium (Playwright). Run through browser_skills.py.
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
  await page.waitForFunction(() => window.colibriAgent && document.querySelector('.ag-skills-btn'));
  out.steps.badgeAtStart = await page.$eval('.ag-lcount', e => ({ hidden: e.hidden, text: e.textContent }));
  await page.fill('.ag-ws', ws);
  await page.press('.ag-ws', 'Enter');
  await page.waitForFunction(w => document.querySelector('.ag-ws').value === w, ws);

  // a run where a command fails, gets fixed, and the model offers a skill (with hostile markup in it)
  await page.fill('.ag-input', 'list the data folder');
  await page.click('.ag-send');
  await page.waitForSelector('.ag-skill-card');
  out.steps.card = await page.evaluate(() => {
    const c = document.querySelector('.ag-skill-card');
    return { text: c.textContent, input: c.querySelector('textarea.ag-skill-input').value, hasTitle: !!c.querySelector('input.ag-skill-title'), scopes: [...c.querySelectorAll('.ag-scope:nth-of-type(1) .ag-mode')].map(b => b.textContent + (b.classList.contains('on') ? '*' : '')),
             kinds: [...c.querySelectorAll('.ag-skill-row .ag-scope:last-child .ag-mode')].map(b => b.textContent + (b.classList.contains('on') ? '*' : '')),
             xss: window.__xss || null, imgs: document.querySelectorAll('#view-agent img').length };
  });
  await page.screenshot({ path: process.env.SHOT_DIR + '/skill-card.png' });
  await page.fill('.ag-skill-card textarea.ag-skill-input', 'Check that a folder exists before listing it');
  await page.click('.ag-skill-card .ag-mode:has-text("Everywhere")');
  await page.click('.ag-skill-card button:has-text("Save")');
  await page.waitForFunction(() => /Saved for future sessions/.test(document.querySelector('.ag-timeline').textContent));
  await page.waitForFunction(() => !document.querySelector('.ag-send.is-stop'));
  out.steps.badgeAfterSave = await page.$eval('.ag-lcount', e => ({ hidden: e.hidden, text: e.textContent }));

  // the panel: the saved skill is under Everywhere; forget it; add one for the project
  await page.click('.ag-skills-btn');
  await page.waitForSelector('.ag-lrow');
  const sections = () => page.$$eval('.ag-lsec', secs => secs.slice(0, 2).map(s => ({ title: s.querySelector('.ag-lsec-title').textContent, rows: [...s.querySelectorAll('.ag-lrow-text')].map(r => r.textContent) })));
  out.steps.panel = await sections();
  await page.screenshot({ path: process.env.SHOT_DIR + '/skills-panel.png' });
  await page.hover('.ag-lrow');
  await page.click('.ag-lrow .ag-sess-del');
  await page.waitForFunction(() => document.querySelectorAll('.ag-lrow').length === 0);
  await page.fill('.ag-lsec:first-child input.ag-skill-input', 'Run the tests');
  await page.fill('.ag-lsec:first-child textarea.ag-skill-input', '<img src=x onerror="window.__xss=9"> Run the tests with make test\nthen lint');
  await page.click('.ag-lsec:first-child button:has-text("Add")');
  await page.waitForFunction(() => document.querySelectorAll('.ag-lrow').length === 1);
  out.steps.panelAfter = await sections();
  out.steps.panelBody = await page.$eval('.ag-lrow-body', e => e.textContent);
  out.steps.sectionTitles = await page.$$eval('.ag-skills .ag-lsec-title', els => els.map(e => e.textContent.replace(/\d+$/, '')));     // no Project-notes box any more
  out.steps.panelXss = await page.evaluate(() => ({ xss: window.__xss || null, imgs: document.querySelectorAll('.ag-skills img').length }));
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.ag-skills-modal'));
  out.steps.badgeEnd = await page.$eval('.ag-lcount', e => e.textContent);

  // the second kind: an on-request skill added in the panel, moved between the groups, then used with /skills
  await page.click('.ag-skills-btn');
  await page.waitForSelector('.ag-lrow');
  out.steps.groups = await page.$$eval('.ag-lsec:first-child .ag-lgroup-title', els => els.map(e => e.textContent.replace(/\d+$/, '')));
  await page.fill('.ag-lsec:first-child input.ag-skill-input', 'Deploy');
  await page.fill('.ag-lsec:first-child textarea.ag-skill-input', 'SECRET-RECIPE: run ./deploy.sh --prod');
  await page.click('.ag-lsec:first-child .ag-ladd .ag-mode:has-text("On request")');
  await page.click('.ag-lsec:first-child button:has-text("Add")');
  await page.waitForFunction(() => document.querySelectorAll('.ag-lsec:first-child .ag-lgroup')[1].querySelectorAll('.ag-lrow').length === 1);
  const rowsByGroup = () => page.$$eval('.ag-lsec:first-child .ag-lgroup', gs => gs.map(g => [...g.querySelectorAll('.ag-lrow-text')].map(r => r.textContent)));
  out.steps.afterAddRequest = await rowsByGroup();
  await page.screenshot({ path: process.env.SHOT_DIR + '/skills-panel-kinds.png' });
  // move it to always-on and back: the title and text stay
  await page.hover('.ag-lsec:first-child .ag-lgroup[data-kind="request"] .ag-lrow');
  await page.click('.ag-lsec:first-child .ag-lgroup[data-kind="request"] .ag-lmove');
  await page.waitForFunction(() => document.querySelectorAll('.ag-lsec:first-child .ag-lgroup')[1].querySelectorAll('.ag-lrow').length === 0);
  out.steps.afterMoveUp = await rowsByGroup();
  await page.hover('.ag-lsec:first-child .ag-lgroup[data-kind="always"] .ag-lrow');
  await page.click('.ag-lsec:first-child .ag-lgroup[data-kind="always"] .ag-lrow:has-text("Deploy") .ag-lmove');
  await page.waitForFunction(() => document.querySelectorAll('.ag-lsec:first-child .ag-lgroup')[1].querySelectorAll('.ag-lrow').length === 1);
  out.steps.afterMoveBack = await rowsByGroup();
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.ag-skills-modal'));

  // /skills: the picker opens, Enter picks (and never sends the literal text), the chip goes with ONE message
  await page.fill('.ag-input', '/skills');
  await page.dispatchEvent('.ag-input', 'input');
  await page.waitForSelector('.ag-slash-menu:not([hidden]) .ag-em-row');
  out.steps.picker = await page.$$eval('.ag-slash-menu .ag-em-title', els => els.map(e => e.textContent));
  await page.screenshot({ path: process.env.SHOT_DIR + '/skills-picker.png' });
  await page.press('.ag-input', 'Escape');
  out.steps.escClosed = await page.$eval('.ag-slash-menu', e => e.hidden);
  await page.fill('.ag-input', '/skills nothing-like-this');
  await page.dispatchEvent('.ag-input', 'input');
  await page.waitForSelector('.ag-slash-menu:not([hidden]) .ag-em-empty');
  await page.press('.ag-input', 'Enter');                                   // no match: nothing is sent
  out.steps.noMatchText = await page.$eval('.ag-slash-menu .ag-em-empty', e => e.textContent);
  out.steps.noMatchBox = await page.$eval('.ag-input', e => e.value);
  await page.fill('.ag-input', '/skills dep');
  await page.dispatchEvent('.ag-input', 'input');
  await page.waitForSelector('.ag-slash-menu:not([hidden]) .ag-em-row');
  await page.press('.ag-input', 'Enter');
  await page.waitForSelector('.ag-attached:not([hidden]) .ag-attached-chip');
  out.steps.chip = await page.$eval('.ag-attached', e => e.textContent);
  out.steps.boxAfterPick = await page.$eval('.ag-input', e => e.value);
  await page.screenshot({ path: process.env.SHOT_DIR + '/skills-chip.png' });
  await page.fill('.ag-input', 'ship it');
  await page.click('.ag-send');
  await page.waitForFunction(() => document.querySelectorAll('.ag-msg.ag-user .ag-attached-chip--sent').length === 1);
  await page.waitForFunction(() => !document.querySelector('.ag-send.is-stop'));
  out.steps.sentBubble = await page.$$eval('.ag-msg.ag-user', els => els.map(e => e.textContent));
  out.steps.chipGone = await page.$eval('.ag-attached', e => e.hidden);
  await page.fill('.ag-input', 'and again');                                   // a second message carries no skill
  await page.click('.ag-send');
  await page.waitForFunction(() => document.querySelectorAll('.ag-msg.ag-user').length === 3);
  await page.waitForFunction(() => !document.querySelector('.ag-send.is-stop'));
  console.log(JSON.stringify(out));
  await browser.close();
})().catch(async e => {
  let state = null;
  try { state = await PAGE.evaluate(() => ({ timeline: document.querySelector('.ag-timeline').textContent.slice(-300) })); } catch (x) { /* page gone */ }
  console.log(JSON.stringify({ fatal: String(e), at: String(e.stack || '').split('\n').filter(l => l.includes('browser_skills.js')).slice(0, 2).join(' | '), state }));
  process.exit(1);
});
