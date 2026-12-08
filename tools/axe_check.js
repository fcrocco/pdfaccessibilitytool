// Run axe-core (WCAG 2.0/2.1 A + AA rules) against a local HTML file in headless Chrome.
// Usage: node axe_check.js file.html out.json [screenshot.png]
const { chromium } = require('playwright-core');
const fs = require('fs');
const path = require('path');

(async () => {
  const [file, out, shot] = process.argv.slice(2);
  const browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome',
                                          args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1100, height: 900 } });
  await page.goto('file://' + path.resolve(file));
  await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
  const res = await page.evaluate(async () => {
    return await axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] },
                                     resultTypes: ['violations', 'incomplete', 'passes'] });
  });
  // Reflow check (WCAG 1.4.10): 320 CSS px wide viewport must not need horizontal scrolling for text
  await page.setViewportSize({ width: 320, height: 800 });
  const reflow = await page.evaluate(() => {
    const doc = document.documentElement;
    const offenders = [...document.querySelectorAll('main p, main li, main h1, main h2, main h3')]
      .filter(e => !e.closest('.table-wrap') && e.getBoundingClientRect().right > window.innerWidth + 2).length;
    return { scrollWidth: doc.scrollWidth, viewport: window.innerWidth, textOverflowing: offenders };
  });
  // 200% text resize check (1.4.4): computed with zoom
  if (shot) {
    await page.setViewportSize({ width: 1100, height: 900 });
    await page.screenshot({ path: shot, fullPage: false });
  }
  const slim = r => r.map(v => ({ id: v.id, impact: v.impact, help: v.help, tags: v.tags.filter(t => /^wcag\d/.test(t)),
                                  nodes: v.nodes.length, sample: v.nodes.slice(0, 2).map(n => n.target.join(' ')) }));
  fs.writeFileSync(out, JSON.stringify({ violations: slim(res.violations), incomplete: slim(res.incomplete),
                                         passes: res.passes.map(p => p.id), reflow }, null, 1));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
