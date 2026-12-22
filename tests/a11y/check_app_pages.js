// Accessibility check of the web app's own pages: axe-core (WCAG 2.0/2.1 A + AA) and 320 px reflow.
// Usage: node tests/a11y/check_app_pages.js http://localhost:8000 <job_id> out.json
// With AUTH_MODE=local on the server, set LOGIN_USER and LOGIN_PASSWORD (an admin whose password is already
// chosen) to also check the sign-in, account and admin pages.
// Set COLOR_SCHEME=dark to check the midnight theme (the pages follow the computer's dark mode setting).
// Needs: npm install in tools/ (axe-core, playwright-core) and a Chrome/Chromium (CHROME=/path).
const path = require('path');
const fs = require('fs');
const toolsDir = path.join(__dirname, '..', '..', 'tools', 'node_modules');
const { chromium } = require(path.join(toolsDir, 'playwright-core'));
const axePath = require.resolve(path.join(toolsDir, 'axe-core', 'axe.min.js'));

(async () => {
  const [base, jobId, out] = process.argv.slice(2);
  const browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] });
  const ctx = await browser.newContext({ viewport: { width: 1100, height: 900 }, colorScheme: process.env.COLOR_SCHEME || 'light' });
  const page = await ctx.newPage();
  const pages = ['/account', '/', '/jobs', '/jobs?folder=COM%20110', '/jobs?folder=ART%20999', '/about', '/settings', '/nope-404'];
  if (jobId) for (const p of ['', '/review', '/review/approve-all', '/formulas', '/formulas/approve-all', '/fields', '/fields/approve-all', '/report', '/download', '/ai-log', '/changes']) pages.push(`/jobs/${jobId}${p}`);
  const results = {};
  async function check(label) {
    await page.addScriptTag({ path: axePath });
    const r = await page.evaluate(async () => (await axe.run(document, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] } })).violations
      .map(v => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length, sample: v.nodes.slice(0, 3).map(n => n.target.join(' ')) })));
    await page.setViewportSize({ width: 320, height: 800 });
    const reflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    await page.setViewportSize({ width: 1100, height: 900 });
    results[label] = { violations: r, reflow320: reflow };
  }
  if (process.env.LOGIN_USER) {
    pages.push('/admin', '/admin/users/1', '/account/password');
    await page.goto(base + '/login');
    await check('/login');
    await page.click('main button[type=submit]');
    await page.waitForLoadState();
    await check('/login (error)');
    await page.fill('#username', process.env.LOGIN_USER);
    await page.fill('#password', process.env.LOGIN_PASSWORD);
    await page.click('main button[type=submit]');
    await page.waitForLoadState();
  }
  for (const p of pages) {
    await page.goto(base + p);
    await check(p);
  }
  // The record files offered for download (change log, AI use log) open as attachments, so load their HTML directly
  if (jobId) for (const f of ['changelog', 'ai-log']) {
    const r = await ctx.request.get(`${base}/jobs/${jobId}/files/${f}`);
    await page.setContent(await r.text());
    await check(`/jobs/${jobId}/files/${f} (downloaded file)`);
  }
  // Error states: upload with no file, and approving an image with empty alt text
  await page.goto(base + '/');
  await page.click('main button[type=submit]');
  await page.waitForLoadState();
  await check('/ (upload error)');
  await page.goto(base + '/settings');
  if (await page.$('#p-oai')) {
    await page.check('#p-oai');
    await page.fill('#base_url', 'not-a-url');
    await page.click('button[value=save]');
    await page.waitForLoadState();
    await check('/settings (error)');
  }
  if (process.env.LOGIN_USER) {
    await page.goto(base + '/admin');
    await page.fill('#username', 'not valid!');
    await page.click('form[action="/admin/users"] button[type=submit]');
    await page.waitForLoadState();
    await check('/admin (error)');
    await page.fill('#username', 'a11y-check-' + Date.now());
    await page.click('form[action="/admin/users"] button[type=submit]');
    await page.waitForLoadState();
    await check('/admin (account created)');
  }
  if (jobId) {
    await page.goto(base + `/jobs/${jobId}/review`);
    if (await page.$('#alt_0')) {
      await page.fill('#alt_0', '');
      await page.check('#decorative_0').catch(() => {});
      await page.uncheck('#decorative_0').catch(() => {});
      if (await page.$('#image-0 button[value="undo:0"]')) await page.click('#image-0 button[value="undo:0"]');
      await page.waitForLoadState();
      await page.fill('#alt_0', '');
      await page.click('#image-0 button[value="approve:0"]');
      await page.waitForLoadState();
      await check('/review (error)');
    }
  }
  await browser.close();
  fs.writeFileSync(out, JSON.stringify(results, null, 1));
  const bad = Object.entries(results).filter(([, v]) => v.violations.length || !v.reflow320);
  for (const [k, v] of Object.entries(results)) console.log(`${v.violations.length === 0 && v.reflow320 ? 'PASS' : 'FAIL'} ${k}` +
    (v.violations.length ? ' ' + v.violations.map(x => `${x.id}(${x.nodes}): ${x.sample.join(' | ')}`).join('; ') : '') + (v.reflow320 ? '' : ' [needs sideways scrolling at 320px]'));
  process.exit(bad.length ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
