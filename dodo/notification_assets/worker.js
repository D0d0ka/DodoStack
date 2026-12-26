/* No fetch handler or page caching: this worker only handles Web Push. */
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('push', event => {
    event.waitUntil((async () => {
        let message;
        try { message = event.data.json(); } catch (_) { return; }
        if (!message || Date.now() / 1000 - message.created > 300) return;
        const subscription = await self.registration.pushManager.getSubscription();
        if (!subscription) return;
        const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(subscription.endpoint));
        const device = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
        if (device !== message.device) return;
        const params = new URLSearchParams({...message.data, device});
        if (message.test === true) params.set('test', 'yes');
        let check;
        try {
            const response = await fetch('/_push/check?' + params, {
                credentials: 'same-origin', cache: 'no-store', redirect: 'error'
            });
            if (!response.ok) return;
            check = await response.json();
        } catch (_) { return; }
        if (!check.allowed || check.account !== message.account || check.version !== message.version) return;
        const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
        if (message.test !== true && windows.some(client => client.visibilityState === 'visible' && client.focused)) return;
        const url = new URL(message.url || '/', self.location.origin);
        if (url.origin !== self.location.origin) return;
        await self.registration.showNotification(message.title, {
            body: message.body, tag: 'dodo-' + (message.data?.chat_type || '') + '-' + (message.data?.chat_id || ''),
            data: {url: url.href}, timestamp: message.created * 1000
        });
    })());
});

self.addEventListener('notificationclick', event => {
    event.notification.close();
    event.waitUntil((async () => {
        const url = new URL(event.notification.data?.url || '/', self.location.origin);
        if (url.origin !== self.location.origin) return;
        const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
        for (const client of windows) {
            if (new URL(client.url).origin === url.origin) {
                await client.navigate(url.href);
                await client.focus();
                return;
            }
        }
        await self.clients.openWindow(url.href);
    })());
});
