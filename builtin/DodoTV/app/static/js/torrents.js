(() => {
  const size = (bytes) => `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  document.querySelectorAll('[data-torrent-import]').forEach((panel) => {
    const form = panel.closest('form');
    const token = form.querySelector('[name="csrf_token"]').value;
    const key = panel.querySelector('[name="torrent_job"]');
    const magnet = panel.querySelector('[data-torrent-magnet]');
    const file = panel.querySelector('[data-torrent-file]');
    const inspect = panel.querySelector('[data-torrent-inspect]');
    const discard = panel.querySelector('[data-torrent-discard]');
    const choice = panel.querySelector('[data-torrent-choice]');
    const videos = panel.querySelector('[data-torrent-videos]');
    const download = panel.querySelector('[data-torrent-download]');
    const status = panel.querySelector('[data-torrent-status]');
    const progress = panel.querySelector('[data-torrent-progress]');
    const storageKey = `dodotv:torrent:${panel.dataset.account}:${form.action}`;
    try { key.value ||= sessionStorage.getItem(storageKey) || ''; } catch (_) { /* Storage is optional. */ }
    const remember = () => {
      try {
        if (key.value) sessionStorage.setItem(storageKey, key.value);
        else sessionStorage.removeItem(storageKey);
      } catch (_) { /* Storage is optional. */ }
    };
    let state = key.value ? 'metadata' : '';
    let timer;
    let busy = false;
    const url = () => `${panel.dataset.api}/${encodeURIComponent(key.value)}`;
    const request = async (target, method = 'GET', body) => {
      const headers = { 'X-CSRFToken': token, Accept: 'application/json' };
      if (body && !(body instanceof FormData)) {
        headers['Content-Type'] = 'application/json';
        body = JSON.stringify(body);
      }
      const response = await fetch(target, { method, headers, body });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const error = new Error(data.error || `Torrent request failed (HTTP ${response.status}).`);
        error.status = response.status;
        throw error;
      }
      return data;
    };
    const render = (data) => {
      state = data.state;
      discard.hidden = false;
      inspect.disabled = true;
      choice.hidden = state !== 'selecting';
      progress.hidden = !['downloading', 'ready'].includes(state);
      if (state === 'metadata') status.textContent = 'Finding peers and retrieving the torrent file list…';
      if (state === 'selecting') {
        videos.replaceChildren(...data.files.map((entry) => {
          const option = document.createElement('option');
          option.value = entry.index;
          option.textContent = `${entry.name} (${size(entry.size)})`;
          return option;
        }));
        status.textContent = 'Choose the video to download.';
      }
      if (state === 'downloading') {
        progress.value = data.size ? Math.min(99, data.downloaded / data.size * 100) : 0;
        status.textContent = `${size(data.downloaded)} / ${size(data.size)} · ${size(data.rate)}/s · ${data.peers} peers`;
      }
      if (state === 'ready') {
        progress.value = 100;
        status.textContent = 'Download complete. Save the form to validate and import this video.';
      }
      if (state === 'failed') status.textContent = data.error || 'Torrent import failed. Discard it and try again.';
      if (state === 'cancelled') status.textContent = 'Import cancelled. Discard it to start again.';
    };
    const poll = async () => {
      clearTimeout(timer);
      const currentKey = key.value;
      try {
        const data = await request(url());
        if (key.value !== currentKey) return;
        render(data);
        if (['metadata', 'downloading'].includes(state)) timer = setTimeout(poll, 1500);
      } catch (error) {
        if (key.value !== currentKey) return;
        if (error.status === 404) {
          reset();
          status.textContent = 'The previous torrent import expired or the server restarted. Inspect the torrent again.';
          return;
        }
        status.textContent = `${error.message} Discard the import to start again, or wait to retry.`;
        if (key.value) timer = setTimeout(poll, 5000);
      }
    };
    const reset = () => {
      clearTimeout(timer);
      key.value = '';
      state = '';
      remember();
      choice.hidden = progress.hidden = discard.hidden = true;
      inspect.disabled = false;
    };
    inspect.addEventListener('click', async () => {
      if (busy) return;
      if (Boolean(magnet.value.trim()) === Boolean(file.files.length)) {
        status.textContent = 'Choose a magnet link or one .torrent file.';
        return;
      }
      busy = true;
      inspect.disabled = true;
      try {
        const body = new FormData();
        body.set('magnet', magnet.value.trim());
        if (file.files.length) body.set('torrent_file', file.files[0]);
        render(await request(panel.dataset.api, 'POST', body).then((data) => {
          key.value = data.id;
          remember();
          return data;
        }));
        file.value = '';
        magnet.value = '';
        await poll();
      } catch (error) {
        status.textContent = error.message;
        inspect.disabled = false;
      } finally {
        busy = false;
      }
    });
    download.addEventListener('click', async () => {
      download.disabled = true;
      const currentKey = key.value;
      try {
        const data = await request(`${url()}/select`, 'POST', { index: Number(videos.value) });
        if (key.value !== currentKey) return;
        render(data);
        await poll();
      } catch (error) {
        if (key.value === currentKey) {
          status.textContent = error.message;
          timer = setTimeout(poll, 1500);
        }
      } finally {
        download.disabled = false;
      }
    });
    discard.addEventListener('click', async () => {
      clearTimeout(timer);
      discard.disabled = true;
      try {
        await request(url(), 'DELETE');
        reset();
        status.textContent = 'Torrent import discarded.';
      } catch (error) {
        if (error.status === 404) reset();
        status.textContent = error.message;
      } finally {
        discard.disabled = false;
      }
    });
    form.addEventListener('submit', (event) => {
      if (busy || (key.value && state !== 'ready') || magnet.value.trim() || file.files.length) {
        event.preventDefault();
        event.stopImmediatePropagation();
        status.textContent = 'Finish the torrent download, or discard the import before saving.';
        panel.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }
    }, true);
    if (key.value) {
      inspect.disabled = true;
      discard.hidden = false;
      remember();
      poll();
    }
  });
})();
