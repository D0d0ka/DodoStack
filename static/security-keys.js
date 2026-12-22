(() => {
  'use strict';
  const status = document.getElementById('security-key-status');
  const decode = value => Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const encode = value => btoa(String.fromCharCode(...new Uint8Array(value))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  function navigateAfterUpdate(destination) {
    const target = new URL(destination, window.location.href);
    const current = new URL(window.location.href);
    if (target.origin === current.origin && target.pathname === current.pathname && target.search === current.search) {
      window.location.hash = target.hash;
      window.location.reload();
    } else window.location.assign(destination);
  }
  async function post(url, form) {
    const response = await fetch(url, {method: 'POST', body: new URLSearchParams(form),
      credentials: 'same-origin', headers: {'Accept': 'application/json'}});
    if (response.status === 429) {
      const seconds = Number(response.headers.get('Retry-After'));
      const error = new Error('Too many attempts. Please wait before trying again.');
      error.retryAfter = Number.isFinite(seconds) && seconds > 0 ? Math.min(Math.ceil(seconds), 300) : 60;
      throw error;
    }
    if (response.status === 404) throw new Error('Passkey endpoint was not found (404). Restart DodoStack and reload this page.');
    if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error('Sign in again and reload this page.');
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Passkey verification failed.');
    return data;
  }
  function cooldown(button, seconds, feedback = status) {
    button.dataset.cooldown = 'true';
    const deadline = Date.now() + seconds * 1000;
    function update() {
      const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      button.disabled = remaining > 0;
      feedback.textContent = remaining > 0
        ? `Too many attempts. Try again in ${remaining} seconds.`
        : 'You can try your passkey again now.';
      if (remaining > 0) setTimeout(update, 1000);
      else delete button.dataset.cooldown;
    }
    update();
  }
  async function run(form, registration, button) {
    let retryAfter = 0;
    button.disabled = true;
    try {
      if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) {
        throw new Error('Passkeys require a supported browser and HTTPS (or localhost).');
      }
      const kind = new FormData(form).get('kind');
      status.textContent = registration && kind === 'security-key'
        ? 'Connect your security key and confirm on it. For Flipper Zero, open U2F and press OK.'
        : 'Follow your browser’s prompt to choose a device, passkey provider or security key.';
      const prefix = registration ? '/account/security-keys/' : '/auth/security-key/';
      const fields = new FormData(form);
      const beginFields = registration ? fields : new URLSearchParams(
        ['csrf', 'username', 'pending', 'service', 'path', 'state'].map(name => [name, fields.get(name) || '']));
      const data = await post(prefix + 'begin', beginFields);
      const publicKey = data.options.publicKey;
      publicKey.challenge = decode(publicKey.challenge);
      if (publicKey.user) publicKey.user.id = decode(publicKey.user.id);
      for (const list of ['allowCredentials', 'excludeCredentials']) {
        for (const credential of publicKey[list] || []) credential.id = decode(credential.id);
      }
      if (!registration && fields.get('passkey_device') === 'internal') {
        // Hints alone may be ignored. For a known account, also limit each
        // credential to local transport so an attached U2F key is not offered.
        publicKey.hints = ['client-device'];
        for (const credential of publicKey.allowCredentials || []) credential.transports = ['internal'];
        status.textContent = 'Use this device’s fingerprint, face or PIN. The passkey must be available on this device and workspace address.';
      }
      const key = await navigator.credentials[registration ? 'create' : 'get']({publicKey});
      const response = {clientDataJSON: encode(key.response.clientDataJSON)};
      for (const name of ['attestationObject', 'authenticatorData', 'signature', 'userHandle']) {
        if (key.response[name]) response[name] = encode(key.response[name]);
      }
      const result = await post(prefix + 'finish', {
        csrf: new FormData(form).get('csrf'), ceremony: data.ceremony,
        credential: JSON.stringify({id: key.id, rawId: encode(key.rawId), type: key.type, response,
          clientExtensionResults: key.getClientExtensionResults()})
      });
      navigateAfterUpdate(result.redirect);
    } catch (error) {
      retryAfter = error.retryAfter || 0;
      status.textContent = error.name === 'NotAllowedError' ? 'Cancelled or timed out. Try again, or choose another passkey option.'
        : error.name === 'InvalidStateError' ? 'This credential is already registered. Use it to sign in or choose another provider.'
        : error.name === 'NotSupportedError' ? 'This option is not supported on your device. Try a different passkey provider or the Physical security key option.'
        : error.message;
    } finally {
      if (retryAfter) cooldown(button, retryAfter);
      else button.disabled = false;
    }
  }
  for (const form of document.querySelectorAll('form[data-passkey-manage]')) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = event.submitter || form.querySelector('button[type="submit"]');
      const feedback = form.querySelector('[data-passkey-feedback]');
      const fields = new FormData(form);
      if (button.name) fields.set(button.name, button.value);
      button.disabled = true;
      feedback.textContent = '';
      try {
        const result = await post(button.getAttribute('formaction') || form.getAttribute('action'), fields);
        navigateAfterUpdate(result.redirect);
      } catch (error) {
        if (error.retryAfter) cooldown(button, error.retryAfter, feedback);
        else feedback.textContent = error.message;
      } finally {
        // A cooldown owns this button until its deadline.
        if (!button.dataset.cooldown) button.disabled = false;
      }
    });
  }
  const register = document.getElementById('security-key-register');
  register?.addEventListener('submit', event => {event.preventDefault(); run(register, true, event.submitter);});
  const login = document.getElementById('security-key-login');
  login?.addEventListener('submit', event => {event.preventDefault(); run(login, false, event.submitter);});
  const signin = document.getElementById('security-key-signin');
  signin?.addEventListener('click', () => {
    const form = signin.form;
    const username = form.elements.username;
    if (username.value && !username.reportValidity()) return;
    run(form, false, signin);
  });
})();
