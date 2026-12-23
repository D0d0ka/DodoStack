const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = name => fs.readFileSync(path.join(__dirname, '../builtin/dodobooks/static', name), 'utf8');

function uploadClient(fetch) {
  const elements = {
    title: {value: '', maxLength: 200}, author: {value: '', maxLength: 200},
    description: {value: '', maxLength: 4000}, csrf_token: {value: 'token'},
  };
  let change;
  const file = {form: {elements}, files: [{name: 'book.epub', size: 12}], addEventListener: (_, listener) => change = listener};
  const status = {textContent: '', dataset: {inspectUrl: '/inspect'}};
  class FormData { append() {} }
  vm.runInNewContext(source('upload.js'), {
    document: {querySelector: () => file, getElementById: () => status},
    fetch, FormData, AbortController,
  });
  return {elements, file, status, change: () => change()};
}

const response = metadata => ({ok: true, json: async () => ({metadata})});

test('metadata fills blank fields, preserves manual input and refreshes automatic fields for a new file', async () => {
  let n = 0;
  const client = uploadClient(async () => response({title: ++n === 1 ? 'First title' : 'Second title', author: 'Detected author', description: 'Synopsis'}));
  client.elements.author.value = 'My author';
  await client.change();
  assert.equal(client.elements.title.value, 'First title');
  assert.equal(client.elements.author.value, 'My author');
  assert.equal(client.elements.description.value, 'Synopsis');
  client.elements.description.value = 'My synopsis';
  await client.change();
  assert.equal(client.elements.title.value, 'Second title');
  assert.equal(client.elements.author.value, 'My author');
  assert.equal(client.elements.description.value, 'My synopsis');
});

test('late metadata cannot overwrite a newer selected file', async () => {
  const pending = [];
  const client = uploadClient(() => new Promise(resolve => pending.push(resolve)));
  const first = client.change();
  const second = client.change();
  pending[1](response({title: 'New book'}));
  await second;
  pending[0](response({title: 'Old book'}));
  await first;
  assert.equal(client.elements.title.value, 'New book');
});

test('inspection failures and oversized files leave manual upload usable', async () => {
  let calls = 0;
  const client = uploadClient(async () => { calls++; throw new Error('offline'); });
  client.elements.title.value = 'Manual title';
  await client.change();
  assert.match(client.status.textContent, /still upload/);
  assert.equal(client.elements.title.value, 'Manual title');
  client.file.files[0].size = 65 * 1024 * 1024;
  await client.change();
  assert.match(client.status.textContent, /exceeds/);
  assert.equal(calls, 1);
});

test('reader text size and theme work when browser storage is unavailable', () => {
  const classes = new Set();
  const page = {style: {}, classList: {toggle(name, on) { on ? classes.add(name) : classes.delete(name); }}};
  const listeners = {};
  const theme = {setAttribute(name, value) { this[name] = value; }, addEventListener(_, listener) { listeners.theme = listener; }};
  const buttons = [-1, 1].map(value => ({dataset: {font: String(value)}, addEventListener(_, listener) { listeners[value] = listener; }}));
  vm.runInNewContext(source('reader.js'), {
    document: {getElementById: id => id === 'reading-page' ? page : theme, querySelectorAll: () => buttons},
    localStorage: {getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); }},
  });
  assert.equal(page.style.fontSize, '20px');
  listeners[1]();
  assert.equal(page.style.fontSize, '22px');
  for (let i = 0; i < 30; i++) listeners[-1]();
  assert.equal(page.style.fontSize, '14px');
  listeners.theme();
  assert.ok(classes.has('dark'));
  assert.equal(theme['aria-pressed'], 'true');
});
