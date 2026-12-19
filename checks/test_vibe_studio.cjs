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

test('timeline adds expandable rows only for completed steps', () => {
  const elements = new Map();
  const node = (tag, text, cls) => ({tag, text, cls, children: [], append(...items) {this.children.push(...items);}, after(item) {this.next = item;}});
  const get = id => {if (!elements.has(id)) elements.set(id, node('div')); return elements.get(id);};
  const source = fs.readFileSync('builtin/vibeyourdodostack/static/studio.js', 'utf8');
  const block = source.slice(source.indexOf('  function appendEvent('), source.indexOf('  function renderPending('));
  const context = vm.createContext({node, $: get, base: '/studio', state: {project:{id:'owned'}}});
  vm.runInContext(block + ';globalThis.append = appendEvent;', context);
  context.append({kind:'activity',body:{message:'Waiting'}});
  context.append({kind:'delta',body:{text:'Partial thought'}});
  assert.equal(get('events').children.length, 0);
  context.append({kind:'tool_result',body:{name:'create_svg',result:'{"saved":"logo.svg"}'}});
  context.append({kind:'tool_result',body:{name:'report_progress',result:'{"summary":"Layout planned"}'}});
  context.append({kind:'tool_result',body:{name:'svg_to_png',result:'{"error":"Invalid SVG"}'}});
  assert.equal(get('events').children.length, 3);
  assert.equal(get('events').children[0].tag, 'details');
  assert.equal(get('events').children[0].children[0].tag, 'summary');
  assert.match(get('events').children[0].children[0].text, /Completed/);
  assert.equal(get('events').children[1].children[0].text, 'Layout planned');
  assert.match(get('events').children[2].children[0].text, /Failed/);
  assert.match(get('events').children[2].children[1].text, /Invalid SVG/);
  context.append({kind:'tool_result',body:{name:'svg_to_png',result:JSON.stringify({saved:'static/a.png',preview:{path:'static/a.png',revision:'a'.repeat(64)}})}});
  const figure = get('events').children[3].next;
  assert.equal(figure.tag, 'figure');
  assert.match(figure.children[0].src, /projects\/owned\/preview\?path=static%2Fa.png/);
  figure.children[0].onerror();
  assert.equal(figure.children[0].hidden, true);
  assert.match(figure.children[1].textContent, /Preview unavailable/);
});
