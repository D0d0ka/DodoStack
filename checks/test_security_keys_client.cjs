const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/security-keys.js'), 'utf8');

async function attempt(statusCode, headers = {}, errorText = 'Server error') {
  const listeners = {};
  const status = {textContent: ''};
  const form = {elements: {username: {reportValidity: () => true}}};
  const button = {form, dataset: {}, disabled: false, addEventListener: (name, handler) => {listeners[name] = handler;}};
  let now = 0;
  const timers = [];
  let body;
  const context = {
    document: {querySelectorAll: () => [], getElementById: id => ({'security-key-status': status, 'security-key-signin': button}[id] || null)},
    window: {isSecureContext: true, PublicKeyCredential: class {}},
    navigator: {credentials: {get: () => assert.fail('A blocked attempt must not prompt the authenticator')}},
    FormData: class {get(name) {return {username: 'alice', csrf: 'csrf-token', password: 'private-password'}[name] || null;}},
    URLSearchParams, Uint8Array, Date: {now: () => now},
    setTimeout: fn => timers.push(fn),
    fetch: async (url, options) => {
      assert.equal(url, '/auth/security-key/begin');
      assert.equal(options.headers.Accept, 'application/json');
      body = options.body;
      return {status: statusCode, ok: false, headers: {get: name => headers[name] || null},
        json: async () => ({error: errorText})};
    }
  };
  vm.runInNewContext(source, context);
  listeners.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(body.has('password'), false);
  return {button, status, timers, advance: seconds => {now += seconds * 1000;}};
}

test('429 with HTML preserves Retry-After and disables retry until cooldown ends', async () => {
  const ui = await attempt(429, {'Retry-After': '37', 'Content-Type': 'text/html'});
  assert.equal(ui.button.disabled, true);
  assert.match(ui.status.textContent, /37 seconds/);
  ui.advance(37);
  ui.timers.shift()();
  assert.equal(ui.button.disabled, false);
  assert.match(ui.status.textContent, /try your passkey again/);
});

test('429 without Retry-After uses a bounded fallback, not a sign-in error', async () => {
  const ui = await attempt(429, {'Content-Type': 'application/json'});
  assert.match(ui.status.textContent, /60 seconds/);
  assert.equal(ui.button.disabled, true);
});

test('404 identifies the missing endpoint separately from throttling', async () => {
  const ui = await attempt(404, {'Content-Type': 'text/html'});
  assert.match(ui.status.textContent, /endpoint was not found \(404\)/);
  assert.equal(ui.button.disabled, false);
  assert.equal(ui.timers.length, 0);
});

test('400 displays the server explanation without starting the authenticator', async () => {
  const message = 'Register a key in Profile settings > Security keys first.';
  const ui = await attempt(400, {'Content-Type': 'application/json'}, message);
  assert.equal(ui.status.textContent, message);
  assert.equal(ui.button.disabled, false);
  assert.equal(ui.timers.length, 0);
});

async function successfulFlow(kind, samePage = false) {
  const registration = kind !== null;
  const fields = {csrf: 'csrf-token', username: '', current: 'private-password', name: 'My passkey', kind};
  const listeners = {};
  const button = {dataset: {}, disabled: false, addEventListener: (name, handler) => {listeners[name] = handler;}};
  const form = {elements: {username: {value: '', reportValidity: () => assert.fail('Discoverable passkey must allow an empty identifier')}},
    addEventListener: (name, handler) => {listeners[name] = handler;}};
  button.form = form;
  const status = {textContent: ''};
  const requests = [];
  let redirected;
  let reloaded = false;
  let prompted = false;
  const selection = {residentKey: 'required', userVerification: 'required'};
  const options = {challenge: 'AQID', userVerification: 'required'};
  if (registration) {
    options.user = {id: 'MQ', name: 'alice', displayName: 'alice'};
    options.authenticatorSelection = selection;
    options.excludeCredentials = [{id: 'BAUG', type: 'public-key'}];
  }
  const credential = {id: 'credential', rawId: Uint8Array.of(4, 5, 6).buffer, type: 'public-key',
    response: {clientDataJSON: Uint8Array.of(1, 2, 3).buffer}, getClientExtensionResults: () => ({})};
  if (registration) credential.response.attestationObject = Uint8Array.of(7, 8, 9).buffer;
  else Object.assign(credential.response, {authenticatorData: Uint8Array.of(7).buffer,
    signature: Uint8Array.of(8).buffer, userHandle: Uint8Array.of(49).buffer});
  const prompt = async ({publicKey}) => {
    prompted = true;
    assert.deepEqual([...publicKey.challenge], [1, 2, 3]);
    if (registration) {
      assert.deepEqual([...publicKey.user.id], [49]);
      assert.deepEqual([...publicKey.excludeCredentials[0].id], [4, 5, 6]);
      assert.equal(publicKey.authenticatorSelection.userVerification, 'required');
    }
    return credential;
  };
  vm.runInNewContext(source, {
    document: {querySelectorAll: () => [], getElementById: id => ({'security-key-status': status,
      'security-key-register': registration ? form : null, 'security-key-signin': registration ? null : button}[id] || null)},
    window: {isSecureContext: true, PublicKeyCredential: class {}, location: {href: samePage ? 'http://localhost/account/profile#passkeys-heading' : 'http://localhost/login',
      hash: '', reload: () => {reloaded = true;}, assign: url => {redirected = url;}}},
    navigator: {credentials: {create: prompt, get: prompt}},
    FormData: class {get(name) {return fields[name] ?? null;} *[Symbol.iterator]() {yield* Object.entries(fields).filter(([, value]) => value !== null);}},
    Uint8Array, URL, URLSearchParams, atob, btoa,
    fetch: async (url, request) => {
      requests.push({url, fields: request.body});
      return {ok: true, status: 200, headers: {get: () => 'application/json'},
        json: async () => requests.length === 1 ? {options: {publicKey: options}, ceremony: 'proof'} : {redirect: '/account/profile#passkeys-heading'}};
    }
  });
  if (registration) listeners.submit({preventDefault() {}, submitter: button});
  else listeners.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(prompted, true);
  assert.equal(requests.length, 2);
  if (samePage) assert.equal(reloaded, true);
  else assert.equal(redirected, '/account/profile#passkeys-heading');
  assert.equal(requests[1].fields.has('current'), false);
  if (registration) assert.equal(requests[0].fields.get('kind'), kind);
  else assert.equal(requests[0].fields.has('current'), false);
  const payload = JSON.parse(requests[1].fields.get('credential'));
  assert.equal(payload.response.clientDataJSON, 'AQID');
  if (!registration) assert.equal(payload.response.userHandle, 'MQ');
}

for (const kind of ['passkey', 'phone', 'security-key']) {
  test(`${kind} registration sends the chosen type and converts WebAuthn binary data`, () => successfulFlow(kind));
}
test('discoverable sign-in leaves account selection to the browser and sends the user handle', () => successfulFlow(null));

test('a successful update on the same profile URL reloads the credential list', () => successfulFlow('passkey', true));
