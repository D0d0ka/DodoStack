const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function studio() {
  const elements = new Map(), requests = [];
  function element() {
    return {children: [], value: '', dataset: {}, hidden: false, style: {},
      classList: {toggle() {}}, setAttribute() {}, append(...nodes) {this.children.push(...nodes);},
      replaceChildren(...nodes) {this.children = nodes;}, querySelectorAll() {return [];}};
  }
  const get = id => {if (!elements.has(id)) elements.set(id, element()); return elements.get(id);};
  const context = vm.createContext({document: {body: {dataset: {base: '/studio'}},
    getElementById: get, querySelector: () => ({content: 'token'}), createElement: element},
    window: {matchMedia: () => ({matches: false})}, sessionStorage: {setItem() {}},
    setTimeout, clearTimeout, fetch: url => new Promise(resolve => requests.push({url, resolve}))});
  const source = fs.readFileSync('builtin/vibeyourdodostack/static/studio.js', 'utf8');
  vm.runInContext(source.slice(0, source.indexOf('  function refreshModels(')) + `
    function renderPending() {}
    function resizePrompt() {}
    async function pollRun() {}
    globalThis.studio = {state, selectProject, selectChat, clearProject};
  })();`, context);
  function respond(url, data) {
    const request = requests.find(r => r.url === '/studio' + url && !r.done);
    assert.ok(request, url); request.done = true;
    request.resolve({ok: true, json: async () => data});
  }
  return {...context.studio, get, respond};
}
const project = id => ({project: {id, name: id}, chats: [], files: []});
const chat = (id, project_id) => ({chat: {id, project_id, name: id}, messages: [], runs: [], attachments: []});

test('only the last requested project can populate conversations', async () => {
  const app = studio();
  app.state.project = {id: 'old'}; app.state.chat = {id: 'old-chat'};
  app.get('thread').append('old content');
  const first = app.selectProject('first');
  assert.equal(app.get('thread').children.length, 0);
  assert.equal(app.state.chat, null);
  const second = app.selectProject('second');
  app.respond('/api/projects/second', project('second')); await second;
  app.respond('/api/projects/first', project('first')); await first;
  assert.equal(app.state.project.id, 'second');
  assert.equal(app.get('chats-title').textContent, 'second · Conversations');
});

test('old conversation responses cannot overwrite a new project or newer chat', async () => {
  const app = studio();
  app.state.project = {id: 'first'};
  const old = app.selectChat('old');
  const next = app.selectProject('next');
  app.respond('/api/projects/next', project('next')); await next;
  app.respond('/api/chats/old', chat('old', 'first')); await old;
  assert.equal(app.state.chat, null);
  const one = app.selectChat('one'), two = app.selectChat('two');
  app.respond('/api/chats/two', chat('two', 'next')); await two;
  app.respond('/api/chats/one', chat('one', 'next')); await one;
  assert.equal(app.state.chat.id, 'two');
});
