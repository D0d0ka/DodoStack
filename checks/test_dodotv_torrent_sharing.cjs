const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const script = fs.readFileSync(require.resolve('../builtin/DodoTV/app/static/js/torrent-sharing.js'), 'utf8');

test('magnet copy uses clipboard and selects the link if clipboard access is unavailable', async () => {
  for (const available of [true, false]) {
    let click;
    let copied;
    let focused = false;
    let selected = false;
    const magnet = 'magnet:?xt=urn:btih:fixture&dn=%3Cimg%3E';
    const input = { value: magnet, focus() { focused = true; }, select() { selected = true; } };
    const button = { dataset: { copyMagnet: 'magnet-fixture' }, addEventListener(name, callback) { click = callback; } };
    vm.runInNewContext(script, {
      document: { querySelectorAll: () => [button], getElementById: () => input },
      navigator: available ? { clipboard: { async writeText(value) { copied = value; } } } : {},
    });
    await click();
    if (available) {
      assert.equal(copied, magnet);
      assert.equal(button.textContent, 'Copied');
    } else {
      assert.equal(focused && selected, true);
      assert.match(button.textContent, /highlighted magnet/);
    }
  }
});
