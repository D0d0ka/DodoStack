const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const script = fs.readFileSync(require.resolve('../builtin/DodoTV/app/static/js/torrents.js'), 'utf8');
const tick = () => new Promise((resolve) => setImmediate(resolve));

function fixture(fetch, stored = '') {
  class Element {
    constructor() { this.value = ''; this.files = []; this.hidden = false; this.listeners = {}; }
    addEventListener(name, callback) { this.listeners[name] = callback; }
    async fire(name, event = {}) { return this.listeners[name]?.(event); }
    replaceChildren(...children) { this.children = children; this.value = children[0]?.value || ''; }
    scrollIntoView() { this.scrolled = true; }
  }
  const selectors = ['[name="torrent_job"]', '[data-torrent-magnet]', '[data-torrent-file]',
    '[data-torrent-inspect]', '[data-torrent-discard]', '[data-torrent-choice]', '[data-torrent-videos]',
    '[data-torrent-download]', '[data-torrent-status]', '[data-torrent-progress]'];
  const nodes = Object.fromEntries(selectors.map((name) => [name, new Element()]));
  const panel = new Element();
  panel.dataset = { api: '/admin/torrents', account: '1' };
  panel.querySelector = (name) => nodes[name];
  const form = new Element();
  form.action = 'http://localhost/admin/movies/new';
  form.querySelector = () => ({ value: 'csrf-fixture' });
  panel.closest = () => form;
  const requests = [];
  const timers = new Map();
  let timerId = 0;
  const storage = new Map(stored ? [[`dodotv:torrent:1:${form.action}`, stored]] : []);
  const sessionStorage = { getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key) };
  const context = {
    document: { querySelectorAll: () => [panel], createElement: () => new Element() },
    fetch: async (...args) => { requests.push(args); return fetch(...args); },
    FormData, sessionStorage,
    setTimeout: (callback) => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: (id) => timers.delete(id),
  };
  vm.runInNewContext(script, context);
  const get = (name) => nodes[name === 'key' ? '[name="torrent_job"]' : `[data-torrent-${name}]`];
  return { get, form, panel, requests, storage, timers };
}
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const selecting = { id: 'fixture', state: 'selecting', files: [
  { index: 0, name: 'first.mp4', size: 1024 },
  { index: 2, name: '<img src=x onerror=alert(1)>.mp4', size: 2048 },
] };

test('magnet inspection, explicit file selection and ready import use CSRF and safe file labels', async () => {
  const replies = [response({ id: 'fixture', state: 'metadata' }), response(selecting),
    response({ state: 'downloading', size: 2048, downloaded: 1024, rate: 100, peers: 1 }),
    response({ state: 'ready' })];
  const ui = fixture(async () => replies.shift());
  ui.get('magnet').value = 'magnet:?xt=urn:btih:fixture';
  await ui.get('inspect').fire('click');
  assert.equal(ui.get('key').value, 'fixture');
  assert.equal(ui.get('choice').hidden, false);
  assert.match(ui.get('videos').children[1].textContent, /<img src=x/);
  assert.equal(ui.get('videos').children[1].innerHTML, undefined);
  assert.equal(ui.storage.size, 1);
  ui.get('videos').value = '2';
  await ui.get('download').fire('click');
  assert.deepEqual(JSON.parse(ui.requests[2][1].body), { index: 2 });
  assert.equal(ui.requests[2][1].headers['X-CSRFToken'], 'csrf-fixture');
  assert.equal(ui.get('progress').value, 100);
  assert.match(ui.get('status').textContent, /Save the form/);
  let prevented = false;
  await ui.form.fire('submit', { preventDefault() { prevented = true; } });
  assert.equal(prevented, false);
});

test('incomplete torrent blocks saving and conflicting inputs do not start a job', async () => {
  const ui = fixture(async () => response(selecting));
  ui.get('magnet').value = 'magnet:?xt=fixture';
  ui.get('file').files = [{}];
  await ui.get('inspect').fire('click');
  assert.equal(ui.requests.length, 0);
  ui.get('file').files = [];
  await ui.get('inspect').fire('click');
  const calls = [];
  await ui.form.fire('submit', { preventDefault() { calls.push('prevent'); },
    stopImmediatePropagation() { calls.push('stop'); } });
  assert.deepEqual(calls, ['prevent', 'stop']);
  assert.equal(ui.panel.scrolled, true);
});

test('discard prevents an outstanding poll from restoring the cancelled import', async () => {
  let resolvePoll;
  const ui = fixture(async (url, options) => {
    if (options.method === 'DELETE') return response({ discarded: true });
    return new Promise((resolve) => { resolvePoll = resolve; });
  }, 'existing');
  assert.equal(ui.requests.length, 1);
  await ui.get('discard').fire('click');
  resolvePoll(response({ state: 'ready' }));
  await tick();
  assert.equal(ui.get('key').value, '');
  assert.equal(ui.get('inspect').disabled, false);
  assert.equal(ui.get('discard').hidden, true);
  assert.equal(ui.storage.size, 0);
  assert.match(ui.get('status').textContent, /discarded/);
});

test('reload restores an account-scoped reference and clears expired jobs', async () => {
  const ui = fixture(async () => response({}, 404), 'old-reference');
  await tick();
  assert.equal(ui.requests[0][0], '/admin/torrents/old-reference');
  assert.equal(ui.get('key').value, '');
  assert.equal(ui.storage.size, 0);
  assert.equal(ui.get('inspect').disabled, false);
  assert.match(ui.get('status').textContent, /expired|restarted/);
});
