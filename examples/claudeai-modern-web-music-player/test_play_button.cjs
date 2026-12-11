const {test} = require('node:test');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {mkdtempSync, readFileSync, rmSync, writeFileSync} = require('node:fs');
const {tmpdir} = require('node:os');
const {join} = require('node:path');
const {pathToFileURL} = require('node:url');

test('Chrome renders one centered transport glyph in every media state', t => {
  const dir = mkdtempSync(join(tmpdir(), 'soundtrack-button-'));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  const assets = pathToFileURL(join(__dirname, 'static')).href + '/';
  const index = readFileSync(join(__dirname, 'static/index.html'), 'utf8')
    .replaceAll('"/static/', '"' + assets)
    .replace(/<link[^>]+https:\/\/fonts\.[^>]+>/g, '');
  const fixture = join(dir, 'player.html');
  writeFileSync(fixture, index.replace('</body>', `<script>
    const media = document.querySelector('audio');
    const button = document.querySelector('#playBtn');
    function inspect(state, label) {
      const svg = button.querySelector('svg');
      const glyph = svg.querySelector('path');
      const outer = button.getBoundingClientRect(), icon = svg.getBoundingClientRect();
      const centered = icon.width > 0 && icon.height > 0 &&
        Math.abs((icon.left + icon.right) - (outer.left + outer.right)) < 2 &&
        Math.abs((icon.top + icon.bottom) - (outer.top + outer.bottom)) < 2;
      // The triangle covers the center. The pause bars leave a gap there.
      if (button.querySelectorAll('svg').length !== 1 || svg.querySelectorAll('path').length !== 1 ||
          !centered || getComputedStyle(glyph).visibility !== 'visible' ||
          glyph.isPointInFill(new DOMPoint(12, 12)) !== (label === '播放') ||
          button.getAttribute('aria-label') !== label) throw new Error(state);
    }
    inspect('initial', '播放');
    for (const [event, paused, ended, label] of [
      ['play', false, false, '暂停'], ['pause', true, false, '播放'],
      ['play', false, false, '暂停'], ['ended', true, true, '播放']
    ]) {
      Object.defineProperties(media, {paused: {configurable: true, value: paused},
        ended: {configurable: true, value: ended}});
      media.dispatchEvent(new Event(event));
      inspect(event, label);
    }
    document.body.dataset.transportPassed = 'yes';
  </script></body>`));
  const chrome = process.env.CHROME_BIN || (process.platform === 'darwin'
    ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : 'google-chrome');
  const args = ['--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--dump-dom', '--allow-file-access-from-files', '--user-data-dir=' + join(dir, 'profile'),
    pathToFileURL(fixture).href];
  let dom;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      dom = execFileSync(chrome, args, {encoding: 'utf8', timeout: 40000,
        stdio: ['ignore', 'pipe', 'ignore']});
      break;
    } catch (error) {
      if (attempt || error.code !== 'ETIMEDOUT') throw error;
    }
  }
  assert.match(dom, /<body[^>]* data-transport-passed="yes"/);
});
