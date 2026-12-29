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
  let shuffleQueue = null, shufflePlayed = new Set(), shuffleHistory = [], shuffleCursor = -1;
  function resetShuffle() {
    shuffleQueue = queue;
    shufflePlayed = new Set(); shuffleHistory = []; shuffleCursor = -1;
  }
  let navigation = null, importTimer = null;
  let pageQueueUrl = '', playRequest = 0;
  const note = value => { $('player-status').textContent = value; };
  audio.volume = 0.8;
  let activeTrack = null, switching = false, playGeneration = 0;
  let progressWrites = Promise.resolve();
  let listenToken='',listenSeconds=0,listenSent=false,lastTick=0;
  let menuTrack=null,menuValue=0,menuAnchor=null;
  function newListen(){
    listenToken=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
    listenSeconds=0;listenSent=false;lastTick=performance.now();
  }

  function pageReady() {
    closeMenu();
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

  async function playAt(position, autoplay = true, resumePosition = 0, historyCursor = null) {
    saveProgress();
    if (!queue[position]) return;
    const generation = ++playGeneration;
    switching = true;
    audio.pause();
    activeTrack = null;
    index = position;
    const track = queue[index];
    if (shuffled) {
      if (shuffleQueue !== queue) resetShuffle();
      shufflePlayed.add(track.id);
      if (historyCursor === null) {
        shuffleHistory.splice(shuffleCursor + 1);
        shuffleHistory.push(track.id);
        // Retain a bounded playback history, including the previous cycle.
        if (shuffleHistory.length > Math.max(100, queue.length * 2)) shuffleHistory.shift();
        shuffleCursor = shuffleHistory.length - 1;
      } else shuffleCursor = historyCursor;
    }
    activeTrack = track;
    newListen();
    audio.src = track.url;
    refreshReaction(track.id);
    $('now-cover').src = track.cover;
    $('now-title').textContent = track.title;
    $('now-title').href = track.href; $('now-title').dataset.nav = '';
    $('now-artist').textContent = track.artist;
    for (const id of ['toggle','prev','next','seek']) $(id).disabled = false;
    mediaMetadata(); renderQueue();
    audio.onloadedmetadata = () => {
      if(generation!==playGeneration)return;
      audio.currentTime = Number.isFinite(resumePosition) && resumePosition>0 && resumePosition<audio.duration ? resumePosition : 0;
      switching = false;
    };
    if (autoplay) startAudio();
  }

  function advance(direction, ended = false) {
    if (!queue.length) return;
    if (ended && repeat === 1) { newListen(); audio.currentTime = 0; startAudio(); return; }
    if (shuffled && queue.length > 1) {
      const cursor = shuffleCursor + direction;
      if (cursor >= 0 && cursor < shuffleHistory.length) {
        const position = queue.findIndex(track => track.id === shuffleHistory[cursor]);
        if (position >= 0) { playAt(position, true, 0, cursor); return; }
      }
      if (direction < 0) return;
      let candidates = queue.map((track, position) => position).filter(position => !shufflePlayed.has(queue[position].id));
      if (!candidates.length) {
        // Start another cycle without repeating the last track at its boundary.
        shufflePlayed.clear();
        candidates = queue.map((track, position) => position).filter(position => queue[position].id !== queue[index].id);
      }
      if (candidates.length) playAt(candidates[Math.floor(Math.random() * candidates.length)], true, 0);
      return;
    }
    let position = index + direction;
    if (position < 0 || position >= queue.length) {
      if (!ended) position = (position + queue.length) % queue.length;
      else {
        const finished=queue[index].id;
        fetch('/api/next/'+finished,{cache:'no-store'}).then(r=>r.json()).then(data=>{
          if(data.track && queue[index]?.id===finished){queue.push(data.track);playAt(queue.length-1,true,0);}
        }).catch(()=>note('Could not find the next track.'));
        controls(); return;
      }
    }
    playAt(position,true,0);
  }

  $('toggle').addEventListener('click', () => audio.paused ? startAudio() : audio.pause());
  $('prev').addEventListener('click', () => audio.currentTime > 3 ? audio.currentTime = 0 : advance(-1));
  $('next').addEventListener('click', () => advance(1));
  $('shuffle').addEventListener('click', () => {
    shuffled = !shuffled; $('shuffle').setAttribute('aria-pressed', String(shuffled));
    $('queue-shuffle').setAttribute('aria-pressed', String(shuffled));
    resetShuffle();
    if (shuffled && queue[index]) {
      shufflePlayed.add(queue[index].id);
      shuffleHistory.push(queue[index].id); shuffleCursor = 0;
    }
  });
  $('repeat').addEventListener('click', () => {
    repeat = (repeat + 1) % 2;
    const label = ['Autoplay', 'Repeat: one track'][repeat];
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
    const now=performance.now();
    if(activeTrack && !audio.paused && !switching && audio.readyState>=2){
      listenSeconds+=Math.max(0,Math.min((now-lastTick)/1000,2));
      if(!listenSent && listenSeconds>=Math.min(30,audio.duration/2)){
        listenSent=true;
        fetch('/api/listen/'+activeTrack.id,{method:'POST',body:new URLSearchParams({token:listenToken,seconds:String(listenSeconds),csrf_token:document.querySelector('meta[name=csrf-token]').content})}).then(r=>{if(!r.ok)listenSent=false;}).catch(()=>{listenSent=false;});
      }
    }
    lastTick=now;
    $('clock').textContent = `${time(audio.currentTime)} / ${time(audio.duration)}`;
    $('seek').value = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.currentTime / audio.duration * 1000 : 0;
    if ('mediaSession' in navigator && navigator.mediaSession.setPositionState && Number.isFinite(audio.duration) && audio.duration > 0) {
      try { navigator.mediaSession.setPositionState({duration:audio.duration, playbackRate:audio.playbackRate, position:Math.min(audio.currentTime,audio.duration)}); } catch {}
    }
  });
  for (const name of ['play','pause']) audio.addEventListener(name, controls);
  audio.addEventListener('play',()=>{lastTick=performance.now();saveProgress();});
  audio.addEventListener('loadedmetadata', mediaMetadata);
  audio.addEventListener('ended', () => {saveProgress(true); advance(1, true);});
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
      if(target.hash)document.getElementById(target.hash.slice(1))?.scrollIntoView();
    } catch (error) { if (error.name !== 'AbortError') location.assign(href); }
  }

  document.addEventListener('click', async event => {
    const opener=event.target.closest('[data-open-menu]');
    if(opener){event.preventDefault();openMenu(Number(opener.dataset.openMenu),opener.getBoundingClientRect());return;}
    if(!event.target.closest('#song-menu'))closeMenu();
    const shelfPlay=event.target.closest('[data-feed-play]');
    if(shelfPlay){
      const ids=[...shelfPlay.closest('.feed-section').querySelectorAll('[data-play]')].map(button=>Number(button.dataset.play));
      queue=ids.map(id=>pageTracks.find(track=>track.id===id)).filter(Boolean);
      if(queue.length)playAt(0);
      return;
    }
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
  function folderFiles(input){
    const extensions=new Set(input.dataset.audioExtensions.split(','));
    return [...input.files].filter(file=>{
      const parts=(file.webkitRelativePath||file.name).replaceAll('\\','/').split('/');
      const name=parts.at(-1);
      return !name.startsWith('._') && !parts.includes('__MACOSX') && extensions.has(name.slice(name.lastIndexOf('.')).toLowerCase());
    });
  }
  function folderSummary(input,files){
    const skipped=input.files.length-files.length;
    return `${files.length} audio files selected · ${skipped} non-audio or metadata files skipped.`;
  }
  document.addEventListener('change',event=>{
    const input=event.target;
    if(input.name!=='folder_audio')return;
    const files=folderFiles(input);
    input.form.querySelector('.folder-selection').textContent=folderSummary(input,files);
  });
  async function uploadFolder(url,body,bar,status,total){
    const prepared=await fetch('/api/folder-upload',{method:'POST',credentials:'same-origin',
      headers:{'X-CSRFToken':document.querySelector('meta[name=csrf-token]').content},
      body:new URLSearchParams({total:String(total)})});
    if(!prepared.ok || prepared.redirected)throw new Error('upload_unavailable');
    const {id}=await prepared.json();
    if(!/^[a-f0-9]{32}$/.test(id))throw new Error('upload_unavailable');
    return new Promise((resolve,reject)=>{
      const xhr=new XMLHttpRequest();
      const controller=new AbortController();
      let stopped=false,timer;
      const stop=()=>{stopped=true;clearTimeout(timer);controller.abort();};
      const processing=async()=>{
        let terminal=false;
        try{
          const response=await fetch('/api/folder-upload/'+id,{cache:'no-store',credentials:'same-origin',signal:controller.signal});
          if(!response.ok || response.redirected)throw new Error('progress_unavailable');
          const data=await response.json();
          if(stopped)return;
          if(data.state==='queued'){
            bar.value=0;
            status.textContent=`Preparing audio… 0 of ${total} files ready · ${total} remaining.`;
          }else if(data.state==='failed'){
            bar.value=0;
            status.textContent='Audio processing failed. No playlist was saved.';
            terminal=true;
          }else{
            bar.value=Math.floor(data.completed/data.total*100);
            status.textContent=`${data.state==='saving' || data.state==='done'?'Saving playlist':'Processing audio'}… ${data.completed} of ${data.total} files ready · ${data.remaining} remaining.`;
            terminal=data.state==='done';
          }
          bar.setAttribute('aria-valuetext',status.textContent);
        }catch{
          if(!stopped){bar.removeAttribute('value');status.textContent='Processing audio… Progress temporarily unavailable. Reconnecting…';}
        }finally{
          if(!stopped && !terminal)timer=setTimeout(processing,750);
        }
      };
      xhr.open('POST',url);
      xhr.setRequestHeader('X-Folder-Upload',id);
      xhr.upload.addEventListener('progress',event=>{
        if(event.lengthComputable){
          const percent=Math.min(100,Math.floor(event.loaded/event.total*100));
          bar.value=percent;
          status.textContent=`Uploading folder… ${percent}%`;
        }else{
          bar.removeAttribute('value');
          status.textContent='Uploading folder…';
        }
      });
      xhr.upload.addEventListener('load',()=>{
        bar.value=0;
        bar.setAttribute('aria-label','Audio processing progress');
        status.textContent=`Processing audio… 0 of ${total} files ready · ${total} remaining.`;
        processing();
      });
      xhr.addEventListener('load',()=>{
        stop();
        resolve({ok:xhr.status>=200 && xhr.status<300,url:xhr.responseURL||url,
          redirected:!!xhr.responseURL && xhr.responseURL!==url,text:async()=>xhr.responseText});
      });
      for(const event of ['error','abort','timeout'])xhr.addEventListener(event,()=>{stop();reject(new Error('upload_failed'));});
      xhr.send(body);
    });
  }
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (form.matches('.search') && new URL(form.action).origin === location.origin) {
      event.preventDefault(); const url = new URL(form.action); url.search = new URLSearchParams(new FormData(form)).toString(); navigate(url.href); return;
    }
    if (form.dataset.confirm && !confirm(form.dataset.confirm)) { event.preventDefault(); return; }
    if(form.dataset.reactionTrack){
      event.preventDefault();
      const button=form.querySelector('[data-rating]');
      await rateTrack(Number(form.dataset.reactionTrack),button.getAttribute('aria-pressed')==='true'?0:Number(button.dataset.rating));
      return;
    }
    const destination=new URL(form.action);
    if(form.method.toLowerCase()!=='post' || destination.origin!==location.origin || destination.pathname.startsWith('/_auth/') || destination.pathname.startsWith('/admin/'))return;
    event.preventDefault();
    const body=new FormData(form);
    const folderInput=form.querySelector('input[name="folder_audio"]');
    let folderTotal=0;
    if(folderInput){
      const files=folderFiles(folderInput);
      const selection=form.querySelector('.folder-selection');
      selection.textContent=folderSummary(folderInput,files);
      if(!files.length || files.length>200 || files.reduce((total,file)=>total+file.size,0)>256*1024*1024){
        selection.textContent+=' Choose 1–200 audio files, up to 256 MiB total.';
        return;
      }
      folderTotal=files.length;
      body.delete('folder_audio');
      for(const file of files)body.append('folder_audio',file,file.webkitRelativePath||file.name);
    }
    if(event.submitter?.name)body.append(event.submitter.name,event.submitter.value);
    const buttons=[...form.querySelectorAll('button')];
    buttons.forEach(button=>button.disabled=true);
    const progress=form.querySelector('.form-progress');
    if(progress)progress.hidden=false;
    const bar=form.querySelector('.folder-progress');
    if(bar){bar.hidden=false;bar.value=0;bar.setAttribute('aria-label','Folder upload progress');bar.removeAttribute('aria-valuetext');progress.textContent='Uploading folder… 0%';}
    const from=location.href;
    try{
      const response=folderInput
        ? await uploadFolder(destination.href,body,bar,progress,folderTotal)
        : await fetch(destination.href,{method:'POST',body,credentials:'same-origin'});
      if(new URL(response.url).origin!==location.origin){location.assign(response.url);return;}
      const doc=new DOMParser().parseFromString(await response.text(),'text/html');
      const content=doc.querySelector('.music-content');
      if(!content){note('The action could not be completed. Refresh the page and try again.');return;}
      if(location.href!==from){note(response.ok?'Saved.':'The action could not be completed.');return;}
      document.querySelector('.music-content').replaceWith(content);
      if(response.redirected)history.pushState({},'',response.url);
      document.title=doc.title;
      const token=doc.querySelector('meta[name=csrf-token]')?.content;
      if(token)document.querySelector('meta[name=csrf-token]').content=token;
      pageReady();
      if(activeTrack)refreshReaction(activeTrack.id);
    }catch{note('Connection lost. Check whether the action completed before trying again.');}
    finally{buttons.forEach(button=>button.disabled=false);if(progress)progress.hidden=true;if(bar)bar.hidden=true;}

  });
  window.addEventListener('popstate', () => navigate(location.href, false));
  window.addEventListener('pageshow', () => document.querySelectorAll('.editor button').forEach(button => { button.disabled = false; }));
  function saveProgress(ended=false) {
    if(!activeTrack || !audio.src || switching)return;
    const id=activeTrack.id;
    const body=new URLSearchParams({position:String(ended||audio.ended?0:audio.currentTime),csrf_token:document.querySelector('meta[name=csrf-token]').content});
    progressWrites=progressWrites.catch(()=>{}).then(()=>fetch('/api/progress/'+id,{method:'POST',body,keepalive:true})).catch(()=>{});
  }
  function showReaction(id,value,counts={}){
    document.querySelectorAll('[data-rating-count]').forEach(node=>{
      const [track,rating]=node.dataset.ratingCount.split(':');
      if(Number(track)===id)node.textContent=String(rating==='1'?counts.likes||0:counts.dislikes||0);
    });
    if(menuTrack?.id===id){
      menuValue=value;
      $('menu-likes').textContent=String(counts.likes||0);$('menu-dislikes').textContent=String(counts.dislikes||0);
      document.querySelectorAll('[data-menu-action="like"],[data-menu-action="dislike"]').forEach(button=>button.setAttribute('aria-pressed',String(value===(button.dataset.menuAction==='like'?1:-1))));
    }
    if(activeTrack?.id===id){$('player-like-count').textContent=String(counts.likes||0);$('player-dislike-count').textContent=String(counts.dislikes||0);}

    document.querySelectorAll('[data-reaction-track="'+id+'"] [data-rating]').forEach(button=>{
      const selected=Number(button.dataset.rating)===value;
      button.setAttribute('aria-pressed',String(selected));
      button.closest('form').querySelector('[name=value]').value=selected?0:button.dataset.rating;
    });
    if(activeTrack?.id===id){
      for(const [name,rating] of [['player-like',1],['player-dislike',-1]]){
        $(name).disabled=!!activeTrack.folder_upload;$(name).setAttribute('aria-pressed',String(value===rating));
      }
    }
  }
  async function refreshReaction(id){
    try{const response=await fetch('/api/reaction/'+id,{cache:'no-store'});if(response.ok){const data=await response.json();showReaction(id,data.value,data);}}catch{}
  }
  async function rateTrack(id,value){
    try{
      const response=await fetch('/track/'+id+'/reaction',{method:'POST',headers:{Accept:'application/json'},
        body:new URLSearchParams({value:String(value),csrf_token:document.querySelector('meta[name=csrf-token]').content})});
      if(!response.ok || response.redirected)throw new Error('rating_failed');
      const data=await response.json();showReaction(id,data.value,data);
    }catch{note('Could not save your rating. Please try again.');}
  }
  for(const name of ['player-like','player-dislike'])$(name).addEventListener('click',()=>{
    if(activeTrack)rateTrack(activeTrack.id,$(name).getAttribute('aria-pressed')==='true'?0:Number($(name).dataset.playerRating));
  });
  function closeMenu(){if($('song-menu'))$('song-menu').hidden=true;}
  function positionMenu(){
    const menu=$('song-menu');
    if(menu.hidden || !menuAnchor)return;
    menu.style.left=Math.max(12,Math.min(menuAnchor.left,window.innerWidth-menu.offsetWidth-12))+'px';
    menu.style.top=Math.max(12,Math.min(menuAnchor.bottom,window.innerHeight-menu.offsetHeight-12))+'px';
  }
  window.addEventListener('resize',positionMenu);
  function openMenu(id,rect){
    const track=pageTracks.find(t=>t.id===id);
    if(!track)return;
    menuTrack=track;menuValue=0;menuAnchor=rect;
    const menu=$('song-menu');
    $('menu-title').textContent=track.title;
    $('menu-playlists').hidden=true;
    menu.querySelectorAll('[data-menu-action=playlist],[data-menu-action=like],[data-menu-action=dislike]').forEach(button=>button.hidden=!!track.folder_upload);
    menu.hidden=false;
    menu.scrollTop=0;
    positionMenu();
    refreshReaction(id);
    menu.querySelector('button').focus();
  }
  document.addEventListener('contextmenu',event=>{
    const card=event.target.closest('[data-track-menu]');
    if(!card)return;
    event.preventDefault();openMenu(Number(card.dataset.trackMenu),{left:event.clientX,bottom:event.clientY});
  });
  document.addEventListener('keydown',event=>{if(event.key==='Escape')closeMenu();});
  $('song-menu').addEventListener('click',async event=>{
    const action=event.target.closest('[data-menu-action]')?.dataset.menuAction;
    if(!action || !menuTrack)return;
    const track=menuTrack;
    if(action==='close'){closeMenu();return;}
    if(action==='next'){
      if(!activeTrack){queue=[track];playAt(0);}
      else{queue.splice(index+1,0,track);renderQueue();note('Playing next: '+track.title);}
      closeMenu();return;
    }
    if(action==='like'||action==='dislike'){
      const value=action==='like'?1:-1;
      await rateTrack(track.id,menuValue===value?0:value);return;
    }
    if(action==='playlist'){
      const container=$('menu-playlists');container.hidden=false;container.replaceChildren();
      positionMenu();
      try{
        const response=await fetch('/api/my-playlists',{cache:'no-store'});
        if(!response.ok)throw new Error('playlist_unavailable');
        const data=await response.json();
        if(menuTrack?.id!==track.id)return;
        if(!data.playlists.length){container.textContent='Create a playlist in your library first.';return;}
        for(const playlist of data.playlists){
          const button=document.createElement('button');button.type='button';button.textContent=playlist.title;
          button.addEventListener('click',async()=>{
            button.disabled=true;
            try{
              const result=await fetch('/track/'+track.id+'/playlist',{method:'POST',body:new URLSearchParams({playlist_id:String(playlist.id),csrf_token:document.querySelector('meta[name=csrf-token]').content})});
              if(!result.ok)throw new Error('save_failed');
              note('Added to '+playlist.title);closeMenu();
            }catch{note('Could not add the track. Please try again.');button.disabled=false;}
          });container.append(button);
        }
      }catch{container.textContent='Could not load playlists. Please try again.';}
      finally{positionMenu();}
    }
  });
  setInterval(()=>{if(!audio.paused)saveProgress();},10000);
  audio.addEventListener('pause',()=>saveProgress());
  document.addEventListener('visibilitychange',()=>{if(document.hidden)saveProgress();});
  window.addEventListener('pagehide',()=>saveProgress());
  // Only the bottom player's initial restoration may use a saved offset.
  // A user selection wins even if this request finishes afterwards.
  fetch('/api/resume',{cache:'no-store'}).then(response=>{
    if(!response.ok || response.redirected)return null;
    return response.json();
  }).then(data=>{
    if(data?.track && playGeneration===0 && index<0){
      queue=[data.track];playAt(0,false,Number(data.position)||0);
    }
  }).catch(()=>{});
  pageReady(); renderQueue();
})();
