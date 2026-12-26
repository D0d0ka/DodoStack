/* Shared opt-in controls. No permission prompts or subscriptions on page load. */
window.DodoNotifications = {
    async mount({button, status, csrfToken, label = 'Notifications', name = 'this app'}) {
        const supported = window.isSecureContext && 'serviceWorker' in navigator &&
            'PushManager' in window && 'Notification' in window;
        let enabled = false;
        let registration;
        let endpoint;
        const render = () => {
            button.textContent = `${enabled ? 'Turn off' : 'Enable'} ${label.toLowerCase()}`;
            button.setAttribute('aria-pressed', String(enabled));
        };
        const request = async (action, extra) => {
            const response = await fetch('/_push/subscription', {
                method: 'POST', credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrfToken},
                body: JSON.stringify({action, ...extra}), keepalive: action === 'presence'
            });
            if (!response.ok) throw new Error('Could not save notification settings. Try again.');
            return response.json();
        };
        render();
        if (!supported) {
            button.disabled = true;
            status.textContent = `Notifications need HTTPS and a supported browser. On iPhone or iPad, add ${name} to your Home Screen and open it there.`;
            return;
        }
        button.disabled = true;
        try {
            registration = await navigator.serviceWorker.getRegistration('/');
            const subscription = await registration?.pushManager.getSubscription();
            endpoint = subscription?.endpoint;
            if (subscription) enabled = (await request('status', {endpoint: subscription.endpoint})).enabled;
            if (Notification.permission !== 'granted') enabled = false;
            status.textContent = enabled ? 'On for this browser. You can receive notifications with the tab closed.' : 'Off for this browser.';
        } catch (_) {
            status.textContent = 'Could not load notification settings. Try again.';
        }
        render();
        button.disabled = false;
        const presence = () => {
            if (enabled && endpoint) request('presence', {
                endpoint, active: !document.hidden && document.hasFocus()
            }).catch(() => {});
        };
        for (const event of ['focus', 'blur', 'pageshow']) window.addEventListener(event, presence);
        document.addEventListener('visibilitychange', presence);
        window.addEventListener('pagehide', () => {
            if (enabled && endpoint) request('presence', {endpoint, active: false}).catch(() => {});
        });
        setInterval(presence, 10000);
        presence();
        button.addEventListener('click', async () => {
            button.disabled = true;
            try {
                if (enabled) {
                    const subscription = await registration?.pushManager.getSubscription();
                    if (subscription) {
                        await request('disable', {endpoint: subscription.endpoint});
                        enabled = false;
                        // The server switch already takes effect if local unsubscription fails.
                        await subscription.unsubscribe().catch(() => {});
                    }
                    enabled = false;
                    for (const notification of await registration?.getNotifications() || []) notification.close();
                    status.textContent = 'Off for this browser.';
                } else {
                    // This call must remain inside the user gesture, especially on Safari.
                    const permission = await Notification.requestPermission();
                    if (permission !== 'granted') {
                        status.textContent = permission === 'denied'
                            ? 'Blocked by your browser. Allow notifications in this site’s browser settings to enable them.'
                            : 'Notifications remain off. You can enable them later.';
                        return;
                    }
                    const response = await fetch('/_push/status', {credentials: 'same-origin', cache: 'no-store'});
                    if (!response.ok) throw new Error('Sign in again before enabling notifications.');
                    const config = await response.json();
                    registration = await navigator.serviceWorker.register('/_push/worker.js', {scope: '/'});
                    registration = await navigator.serviceWorker.ready;
                    const key = Uint8Array.from(atob(config.public_key.replace(/-/g, '+').replace(/_/g, '/') +
                        '='.repeat((4 - config.public_key.length % 4) % 4)), c => c.charCodeAt(0));
                    let subscription = await registration.pushManager.getSubscription();
                    if (subscription && subscription.options.applicationServerKey &&
                        String(new Uint8Array(subscription.options.applicationServerKey)) !== String(key)) {
                        await subscription.unsubscribe();
                        subscription = null;
                    }
                    subscription ||= await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key});
                    await request('enable', {subscription: subscription.toJSON()});
                    endpoint = subscription.endpoint;
                    enabled = true;
                    presence();
                    status.textContent = `On for this browser. Notifications appear when ${name} is not visible, including with the tab closed.`;
                }
            } catch (error) {
                status.textContent = error.name === 'NotAllowedError'
                    ? 'Your browser did not allow notifications. Check this site’s notification settings.'
                    : 'Could not change notifications. Check your connection and try again.';
            } finally {
                render();
                button.disabled = false;
            }
        });
    }
};
