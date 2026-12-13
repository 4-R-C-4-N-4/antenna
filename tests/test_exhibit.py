"""Optional Playwright smoke for the portable exhibit."""
import os
from pathlib import Path
import pytest


def test_instrument(tmp_path):
    api = pytest.importorskip('playwright.sync_api')
    chrome = os.getenv('RX_CHROMIUM')
    if not chrome:
        pytest.skip('set RX_CHROMIUM')
    path = Path(__file__).parents[1] / 'site/index.html'
    with api.sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=chrome)
        p = b.new_page(viewport={'width': 390, 'height': 844})
        errors = []
        p.on('pageerror', lambda e: errors.append(str(e)))
        p.on('request', lambda r: errors.append(r.url) if r.url != path.as_uri() else None)
        p.set_default_timeout(2500)
        p.clock.install()
        p.goto(path.as_uri())
        assert p.locator('#preview').is_visible()
        p.click('[data-view=lamps]')
        p.click('#start')
        for i in range(4):
            p.keyboard.down('Space')
            p.clock.fast_forward(5100 if i else 4960)
            p.keyboard.up('Space')
            p.click('#next')
        assert '300 bits' in p.inner_text('#results')
        assert p.evaluate('JSON.parse(localStorage.getItem("antenna-demo-runs"))[0].p') is None
        p.click('#simulate')
        assert '10,000' in p.inner_text('#comparison')
        p.click('#replay')
        with p.expect_download() as dl:
            p.click('#card')
        assert dl.value.path().read_bytes().startswith(b'\x89PNG')
        p.click('nav [data-go=book]')
        assert '300 bits' in p.inner_text('#book')
        p.on('dialog', lambda d: d.accept())
        p.click('#forget')
        assert not p.evaluate('localStorage.getItem("antenna-demo-runs")')
        p.click('nav [data-go=transmit]')
        p.click('#tx-preset-neutral')
        p.click('#tx-start')
        hold = p.locator('#tx-hold')
        assert hold.evaluate("e => !e.dispatchEvent(new KeyboardEvent('keydown', {code:'Space',repeat:true,bubbles:true,cancelable:true}))")
        for _ in range(10):
            p.keyboard.down('Space')
            p.clock.fast_forward(1100)
            p.keyboard.up('Space')
        assert p.locator('#tx-tie-note').is_visible()
        assert '3.125%' in p.inner_text('#tx-summary')
        p.click('nav [data-go=lab]')
        p.fill('#lab-bias', '40')
        p.click('#lab-draw')
        p.click('#lab-mode-ev')
        before = p.inner_text('#lab-word')
        p.fill('#lab-bias', '0')
        p.click('#lab-mode-lm')
        p.click('#lab-mode-ev')
        assert before == p.inner_text('#lab-word')
        p.click('#lab-run-batch')
        assert 'Trial 1' in p.inner_text('#lab-bias-table')
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
        p.click('nav [data-go=archive]')
        p.click('#archive [data-go=lamps]')
        assert p.locator('[data-view=lamps]').get_attribute('aria-pressed') == 'true'
        assert not p.evaluate('localStorage.getItem("antenna-demo-runs")')
        assert not errors
        b.close()
