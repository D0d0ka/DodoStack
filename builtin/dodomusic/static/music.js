/* Local audio, in-memory queue, persistent playback during service navigation. */
(() => {
  'use strict';
  document.documentElement.classList.add('js');
  const $ = id => document.getElementById(id);
  const audio = $('audio');
  const time = value => {
    value = Number.isFinite(value) ? Math.max(0, Math.floor(value)) : 0;
    return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, '0')}`;
  };
  let queue = [], index = -1, shuffled = false, repeat = 0, pageTracks = [];
  let navigation = null, importTimer = null;
  let pageQueueUrl = '', playRequest = 0;
  const note = value => { $('player-status').textContent = value; };
  audio.volume = 0.8;

  function pageReady() {
    pageQueueUrl = $('page-data')?.dataset.queueUrl || '';
    try { pageTracks = JSON.parse($('page-data')?.textContent || '[]'); }
    catch { pageTracks = []; }
    document.querySelectorAll('.sidebar nav a').forEach(link => {
      const target = new URL(link.href);
      link.classList.toggle('current', target.pathname === location.pathname &&
        (target.searchParams.get('view') || '') === (new URL(location.href).searchParams.get('view') || ''));
    });
    const search = document.querySelector('.search input');
    if (search) search.value = new URL(location.href).searchParams.get('q') || '';
    clearTimeout(importTimer);
    const jobs = $('import-jobs');
    if (jobs?.dataset.pending === 'yes') importTimer = setTimeout(refreshImports, 4000);
  }

  async function refreshImports() {
    if (!$('import-jobs')) return;
    if (!document.hidden) {
      try {
        const response = await fetch(location.href, {credentials: 'same-origin', cache: 'no-store'});
        if (!response.ok || response.redirected) return;
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const replacement = doc.getElementById('import-jobs');
        if (replacement && $('import-jobs')) $('import-jobs').replaceWith(replacement);
      } catch { /* The refresh link remains available. */ }
    }
    if ($('import-jobs')?.dataset.pending === 'yes') importTimer = setTimeout(refreshImports, 4000);
  }

  function renderQueue() {
    const container = $('queue-items');
    container.replaceChildren();
    if (!queue.length) {
      const text = document.createElement('p');
      text.className = 'muted'; text.textContent = 'Choose a track to start listening.';
      container.append(text);
    }
    queue.forEach((track, position) => {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'queue-item' + (position === index ? ' current' : '');
      const image = document.createElement('img'); image.src = track.cover; image.alt = ''; image.loading = 'lazy';
      const text = document.createElement('span');
      const title = document.createElement('strong'); title.textContent = track.title;
      const artist = document.createElement('small'); artist.textContent = track.artist;
      text.append(title, artist); button.append(image, text);
      button.addEventListener('click', () => playAt(position)); container.append(button);
    });
  }

  function mediaMetadata() {
    const track = queue[index];
    if (!track || !('mediaSession' in navigator) || !('MediaMetadata' in window)) return;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({title:track.title, artist:track.artist,
        album:'Dodo Music', artwork:[{src:new URL(track.cover, location.href).href}]});
    } catch { /* Unsupported system artwork cannot interrupt playback. */ }
  }

  function controls() {
    const playing = !audio.paused;
    $('toggle').setAttribute('aria-label', playing ? 'Pause' : 'Play');
    $('toggle').querySelector('use').setAttribute('href', playing ? '#i-pause' : '#i-play');
    if ('mediaSession' in navigator) {
      try { navigator.mediaSession.playbackState = playing ? 'playing' : 'paused'; } catch {}
    }
  }

  async function startAudio() {
    try { await audio.play(); note(''); }
    catch { note('Playback could not start. Press Play; if this happens again, check your access to the track.'); }
  }

  function playAt(position) {
    if (!queue[position]) return;
    index = position;
    const track = queue[index];
    audio.src = track.url;
    $('now-cover').src = track.cover;
    $('now-title').textContent = track.title;
    $('now-title').href = track.href; $('now-title').dataset.nav = '';
    $('now-artist').textContent = track.artist;
    for (const id of ['toggle','prev','next','seek']) $(id).disabled = false;
    mediaMetadata(); renderQueue(); startAudio();
  }

  function advance(direction, ended = false) {
    if (!queue.length) return;
    if (ended && repeat === 2) { audio.currentTime = 0; startAudio(); return; }
    if (shuffled && queue.length > 1 && direction > 0) {
      let candidate = Math.floor(Math.random() * (queue.length - 1));
      if (candidate >= index) candidate++;
      playAt(candidate); return;
    }
    let position = index + direction;
    if (position < 0 || position >= queue.length) {
      if (repeat === 1 || !ended) position = (position + queue.length) % queue.length;
      else { controls(); return; }
    }
    playAt(position);
  }

  $('toggle').addEventListener('click', () => audio.paused ? startAudio() : audio.pause());
  $('prev').addEventListener('click', () => audio.currentTime > 3 ? audio.currentTime = 0 : advance(-1));
  $('next').addEventListener('click', () => advance(1));
  $('shuffle').addEventListener('click', () => {
    shuffled = !shuffled; $('shuffle').setAttribute('aria-pressed', String(shuffled));
    $('queue-shuffle').setAttribute('aria-pressed', String(shuffled));
  });
  $('repeat').addEventListener('click', () => {
    repeat = (repeat + 1) % 3;
    const label = ['Repeat: off', 'Repeat: all tracks', 'Repeat: one track'][repeat];
    $('repeat').setAttribute('aria-pressed', String(repeat !== 0));
    $('repeat').setAttribute('aria-label', label); $('repeat').title = label;
    $('queue-repeat').setAttribute('aria-pressed', String(repeat !== 0));
    $('queue-repeat').querySelector('span').textContent = label;
    $('repeat').querySelector('use').setAttribute('href', '#i-repeat');
    note(label);
  });
  $('queue-shuffle').addEventListener('click', () => $('shuffle').click());
  $('queue-repeat').addEventListener('click', () => $('repeat').click());
  $('volume').addEventListener('input', event => { audio.volume = Number(event.target.value); audio.muted = false; });
  $('mute').addEventListener('click', () => { audio.muted = !audio.muted; });
  audio.addEventListener('volumechange', () => {
    $('mute').setAttribute('aria-label', audio.muted ? 'Unmute' : 'Mute');
    $('mute').setAttribute('aria-pressed', String(audio.muted));
  });
  $('seek').addEventListener('input', event => {
    if (Number.isFinite(audio.duration)) audio.currentTime = audio.duration * Number(event.target.value) / 1000;
  });
  audio.addEventListener('timeupdate', () => {
    $('clock').textContent = `${time(audio.currentTime)} / ${time(audio.duration)}`;
    $('seek').value = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.currentTime / audio.duration * 1000 : 0;
    if ('mediaSession' in navigator && navigator.mediaSession.setPositionState && Number.isFinite(audio.duration) && audio.duration > 0) {
      try { navigator.mediaSession.setPositionState({duration:audio.duration, playbackRate:audio.playbackRate, position:Math.min(audio.currentTime,audio.duration)}); } catch {}
    }
  });
  for (const name of ['play','pause']) audio.addEventListener(name, controls);
  audio.addEventListener('loadedmetadata', mediaMetadata);
  audio.addEventListener('ended', () => advance(1, true));
  audio.addEventListener('error', () => { note('This track cannot be played. It may have been removed or you may no longer have access.'); controls(); });
  const toggleQueue = open => {
    $('queue-panel').hidden = !open; $('queue-toggle').setAttribute('aria-expanded', String(open));
  };
  $('queue-toggle').addEventListener('click', () => toggleQueue($('queue-panel').hidden));
  $('close-queue').addEventListener('click', () => toggleQueue(false));
  document.addEventListener('keydown', event => { if (event.key === 'Escape') toggleQueue(false); });
  if ('mediaSession' in navigator) {
    const actions = {play:startAudio, pause:() => audio.pause(), nexttrack:() => advance(1), previoustrack:() => advance(-1),
      seekto:details => { if (Number.isFinite(details.seekTime)) audio.currentTime = details.seekTime; }};
    for (const [action, handler] of Object.entries(actions)) {
      try { navigator.mediaSession.setActionHandler(action, handler); } catch {}
    }
  }

  async function navigate(href, push = true) {
    navigation?.abort();
    const controller = new AbortController(); navigation = controller;
    try {
      const response = await fetch(href, {credentials:'same-origin', cache:'no-store', signal:controller.signal});
      const target = new URL(response.url);
      if (!response.ok || target.origin !== location.origin) {
        location.assign(response.redirected ? response.url : href); return;
      }
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const content = doc.querySelector('.music-content');
      if (!content) { location.assign(href); return; }
      if (push) history.pushState({}, '', response.redirected ? target.href : href);
      document.querySelector('.music-content').replaceWith(content);
      document.title = doc.title;
      const token = doc.querySelector('meta[name=csrf-token]')?.content;
      if (token) document.querySelector('meta[name=csrf-token]').content = token;
      pageReady(); window.scrollTo(0,0); $('main').focus({preventScroll:true});
    } catch (error) { if (error.name !== 'AbortError') location.assign(href); }
  }

  document.addEventListener('click', async event => {
    const play = event.target.closest('[data-play]');
    if (play) {
      const id = Number(play.dataset.play);
      const requested = ++playRequest;
      let tracks = pageTracks.slice();
      if (pageQueueUrl) {
        try {
          const response = await fetch(pageQueueUrl, {credentials:'same-origin', cache:'no-store'});
          if (!response.ok || response.redirected) throw new Error('queue_unavailable');
          tracks = (await response.json()).tracks;
        } catch { note('Could not load this playlist. Refresh the page and check your access.'); return; }
      }
      if (requested !== playRequest) return;
      const position = tracks.findIndex(track => track.id === id);
      if (position >= 0) { queue = tracks; playAt(position); }
      return;
    }
    const link = event.target.closest('a[data-nav]');
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const url = new URL(link.href);
    if (url.origin !== location.origin || url.pathname.startsWith('/admin/')) return;
    event.preventDefault(); navigate(url.href);
  });
  document.addEventListener('submit', event => {
    const form = event.target;
    if (form.matches('.search') && new URL(form.action).origin === location.origin) {
      event.preventDefault(); const url = new URL(form.action); url.search = new URLSearchParams(new FormData(form)).toString(); navigate(url.href); return;
    }
    if (form.dataset.confirm && !confirm(form.dataset.confirm)) { event.preventDefault(); return; }
    if (form.matches('.editor')) {
      const progress = form.querySelector('.form-progress');
      if (progress) progress.hidden = false;
      form.querySelectorAll('button[type=submit],button:not([type])').forEach(button => { button.disabled = true; });
    }
  });
  window.addEventListener('popstate', () => navigate(location.href, false));
  window.addEventListener('pageshow', () => document.querySelectorAll('.editor button').forEach(button => { button.disabled = false; }));
  pageReady(); renderQueue();
})();
