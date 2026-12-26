const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const {webcrypto} = require('node:crypto');
const assets = path.join(__dirname, '../dodo/notification_assets');

async function worker({windows = [], allowed = true, account = 7, version = 2, fail = false} = {}) {
    const handlers = {}, shown = [], opened = [];
    const endpoint = 'https://push.example.test/device';
    const digest = await webcrypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint));
    const device = Buffer.from(digest).toString('hex');
    const self = {
        location: {origin: 'https://dodoyap.example.test'},
        addEventListener: (name, callback) => handlers[name] = callback,
        clients: {matchAll: async () => windows, openWindow: async url => opened.push(url), claim: async () => {}},
        skipWaiting: async () => {},
        registration: {
            pushManager: {getSubscription: async () => ({endpoint})},
            showNotification: async (title, options) => shown.push({title, ...options})
        }
    };
    const context = vm.createContext({self, crypto: webcrypto, TextEncoder, URL, URLSearchParams,
        fetch: async () => {
            if (fail) throw new Error('offline');
            return {ok: true, json: async () => ({allowed, account, version})};
        }});
    vm.runInContext(fs.readFileSync(path.join(assets, 'worker.js'), 'utf8'), context);
    const message = {title: 'dodoYap', body: 'You have a new message.',
        account: 7, version: 2, device, created: Date.now() / 1000,
        url: '/?chat_type=direct&chat_id=12', data: {chat_type: 'direct', chat_id: 12, message_id: 34}};
    const push = async (changes = {}) => {
        let task;
        handlers.push({data: {json: () => ({...message, ...changes})}, waitUntil: p => task = p});
        await task;
    };
    const click = async url => {
        let task;
        handlers.notificationclick({notification: {close() {}, data: {url}}, waitUntil: p => task = p});
        await task;
    };
    return {push, shown, click, opened, self};
}

test('a closed tab still receives a notification and click opens the chat', async () => {
    const app = await worker();
    await app.push();
    assert.equal(app.shown.length, 1);
    assert.equal(app.shown[0].body, 'You have a new message.');
    await app.click(app.shown[0].data.url);
    assert.deepEqual(app.opened, ['https://dodoyap.example.test/?chat_type=direct&chat_id=12']);
});

test('a hidden or unfocused tab allows notifications; a focused visible tab suppresses them', async () => {
    for (const [visibilityState, focused, count] of [['hidden', false, 1], ['visible', false, 1], ['visible', true, 0]]) {
        const app = await worker({windows: [{visibilityState, focused}]});
        await app.push();
        assert.equal(app.shown.length, count);
    }
});

test('an explicit test notification displays in a focused page for troubleshooting', async () => {
    const app = await worker({windows: [{visibilityState: 'visible', focused: true}]});
    await app.push({test: true});
    assert.equal(app.shown.length, 1);
});

test('disabled, switched, revoked, offline, stale and wrong-device pushes stay silent', async () => {
    for (const config of [{allowed: false}, {account: 8}, {version: 3}, {fail: true}]) {
        const app = await worker(config);
        await app.push();
        assert.equal(app.shown.length, 0);
    }
    for (const changes of [{created: Date.now() / 1000 - 301}, {device: 'another-device'}, {url: 'https://evil.test/'}]) {
        const app = await worker();
        await app.push(changes);
        assert.equal(app.shown.length, 0);
    }
});

test('click reuses an existing service tab and refuses an external destination', async () => {
    const navigated = [], focused = [];
    const app = await worker({windows: [{url: 'https://dodoyap.example.test/profile',
        navigate: async url => navigated.push(url), focus: async () => focused.push(true)}]});
    await app.click('/?chat_type=group&chat_id=6');
    assert.deepEqual(navigated, ['https://dodoyap.example.test/?chat_type=group&chat_id=6']);
    assert.equal(focused.length, 1);
    assert.equal(app.opened.length, 0);
    await app.click('https://evil.test/');
    assert.equal(navigated.length, 1);
});

async function control({permission = 'default', subscribed = false, enabled = false, supported = true,
                        saveFails = false, delivery = 'sent', cooldown = false} = {}) {
    const actions = [], clicks = {}, events = {}, status = {textContent: ''};
    const testClicks = {};
    let tested = false;
    let prompts = 0, subscriptions = 0, unsubscriptions = 0;
    const button = {textContent: '', disabled: false, setAttribute() {},
        addEventListener: (name, callback) => clicks[name] = callback};
    const testButton = {disabled: true, addEventListener: (name, callback) => testClicks[name] = callback};
    const subscription = {endpoint: 'https://push.example.test/device',
        toJSON: () => ({endpoint: 'https://push.example.test/device', keys: {}}),
        unsubscribe: async () => { unsubscriptions++; }};
    const registration = {getNotifications: async () => [],
        pushManager: {getSubscription: async () => subscribed ? subscription : null,
            subscribe: async () => {subscriptions++; subscribed = true; return subscription;}}};
    const window = {isSecureContext: supported, PushManager() {}, Notification: {},
        addEventListener: (name, callback) => events[name] = callback};
    const context = vm.createContext({window,
        navigator: {serviceWorker: {getRegistration: async () => subscribed ? registration : undefined,
            register: async () => registration, ready: Promise.resolve(registration)}},
        document: {hidden: false, hasFocus: () => false, addEventListener() {}},
        Notification: {permission, requestPermission: async () => {prompts++; return permission;}},
        fetch: async (url, options) => {
            if (url === '/_push/status') return {ok: true, json: async () => ({public_key: 'AQID'})};
            const body = JSON.parse(options.body);
            actions.push(body.action);
            if (body.action === 'test') tested = true;
            return {ok: !(saveFails && body.action === 'enable') && !(cooldown && body.action === 'test'),
                json: async () => ({enabled, last_result: tested ? delivery : 'never', result: cooldown ? 'cooldown' : 'queued'})};
        }, atob, Uint8Array, setInterval() {}, setTimeout(callback) {callback();}});
    vm.runInContext(fs.readFileSync(path.join(assets, 'client.js'), 'utf8'), context);
    await window.DodoNotifications.mount({button, testButton, status, csrfToken: 'test-token', name: 'dodoYap'});
    return {button, testButton, status, actions, events, click: async () => clicks.click(), testClick: async () => testClicks.click(),
        counts: () => ({prompts, subscriptions, unsubscriptions})};
}

test('initial load never prompts, creates a subscription or silently re-enables it', async () => {
    const app = await control();
    assert.deepEqual(app.counts(), {prompts: 0, subscriptions: 0, unsubscriptions: 0});
    assert.equal(app.button.textContent, 'Enable notifications');
    const existing = await control({subscribed: true, permission: 'granted', enabled: false});
    assert.deepEqual(existing.actions, ['status']);
    assert.equal(existing.button.textContent, 'Enable notifications');
    assert.equal(existing.counts().prompts, 0);
});

test('enable requires a click and saves the opt-in; denied and unsupported states remain off', async () => {
    const app = await control({permission: 'granted'});
    await app.click();
    assert.equal(app.counts().prompts, 1);
    assert.equal(app.counts().subscriptions, 1);
    assert.ok(app.actions.includes('enable'));
    assert.equal(app.button.textContent, 'Turn off notifications');
    const denied = await control({permission: 'denied'});
    await denied.click();
    assert.equal(denied.counts().subscriptions, 0);
    assert.match(denied.status.textContent, /Blocked/);
    const unsupported = await control({supported: false});
    assert.equal(unsupported.button.disabled, true);
    assert.match(unsupported.status.textContent, /Home Screen/);
});

test('disable removes server opt-in and unsubscribes; a failed enable never claims success', async () => {
    const app = await control({permission: 'granted', subscribed: true, enabled: true});
    await app.click();
    assert.ok(app.actions.includes('disable'));
    assert.equal(app.counts().unsubscriptions, 1);
    assert.equal(app.button.textContent, 'Enable notifications');
    const failed = await control({permission: 'granted', saveFails: true});
    await failed.click();
    assert.equal(failed.button.textContent, 'Enable notifications');
    assert.match(failed.status.textContent, /Could not change/);
});

test('test controls expose provider acceptance, authentication failures and cooldown', async () => {
    for (const [delivery, expected] of [['sent', /accepted/], ['provider_403', /rejected authentication/], ['send_error', /could not deliver/]]) {
        const app = await control({permission: 'granted', subscribed: true, enabled: true, delivery});
        assert.equal(app.testButton.disabled, false);
        await app.testClick();
        assert.ok(app.actions.includes('test'));
        assert.match(app.status.textContent, expected);
    }
    const limited = await control({permission: 'granted', subscribed: true, enabled: true, cooldown: true});
    await limited.testClick();
    assert.match(limited.status.textContent, /one minute/);
});
