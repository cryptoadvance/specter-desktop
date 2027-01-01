// With Playwright installed, run `node tests/wallet_groups_browser.cjs <overview URL>`
// against disposable local regtest: QA Pair = Alpha (1) + Bravo (2), Charlie (3)
// ungrouped. Each wallet has one confirmed payment. Leaves QA Pair excluded.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
    const url = new URL(process.argv[2]);
    assert.equal(url.hostname, '127.0.0.1');
    const browser = await chromium.launch();
    try {
        const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
        await page.route('**/*', route => new URL(route.request().url()).origin === url.origin
            ? route.continue() : route.abort());
        const summary = page.locator('#fullbalance_amount');
        const toggle = page.locator('[data-wallet-group]').filter({hasText: 'QA Pair'});
        const balance = async () => Number((await summary.innerText()).replace(/\s/g, ''));
        await page.goto(url.href);
        await toggle.press('Enter');
        await page.reload();
        assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
        await toggle.press('Space');
        assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
        for (const included of [true, false]) {
            await page.goto(new URL('../wallet_groups/', url).href);
            const form = page.locator('form').filter({has: page.locator('input[value="QA Pair"]')});
            await form.locator('[name=include_in_overall]').setChecked(included);
            await form.locator('button[value=update]').click();
            await page.goto(url.href);
            assert.equal(await balance(), included ? 6 : 3);
        }
        const rows = page.locator('tx-table tx-row');
        const aliases = () => rows.evaluateAll(items => items.map(row => row.dataset.wallet).sort());
        await rows.first().waitFor({state: 'attached'});
        assert.deepEqual(await aliases(), ['charlie']);
        await page.locator('a[href*="?group="]').first().click();
        await rows.nth(1).waitFor({state: 'attached'});
        assert.deepEqual(await aliases(), ['alpha', 'bravo']);
        assert.equal(await balance(), 3);
    } finally {
        await browser.close();
    }
})();
