const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
function fixture(options={}){
  let resolveResume;
  const resume=options.deferred?new Promise(resolve=>{resolveResume=resolve;}):Promise.resolve(options.resume||{track:null});
  class Element{
    constructor(){this.listeners={};this.dataset={};this.attributes={};this.classList={add(){},toggle(){}};this.disabled=false;this.textContent='';this.content='token';this.value='0';this.hidden=true;this.style={};this.offsetHeight=280;}
    addEventListener(name,fn){(this.listeners[name]??=[]).push(fn);}
    fire(name){this['on'+name]?.();for(const fn of this.listeners[name]||[])fn({target:this});}
    setAttribute(k,v){this.attributes[k]=v;}
    getAttribute(k){return this.attributes[k]??null;}
    removeAttribute(k){delete this.attributes[k];if(k==='value')this.value=null;}
    querySelector(){return new Element();}
    querySelectorAll(){return [];}
    append(child){(this.children??=[]).push(child);} replaceChildren(){this.children=[];this.textContent='';} replaceWith(){} focus(){}
    click(){this.fire('click');}
  }
  const elements=new Map();const el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const audio=el('audio');audio.readyState=4;audio.paused=true;audio.currentTime=0;audio.duration=100;audio.ended=false;
  Object.defineProperty(audio,'src',{get(){return this.source||'';},set(value){this.source=value;this.currentTime=0;this.ended=false;}});
  audio.pause=()=>{if(!audio.paused){audio.paused=true;audio.fire('pause');}};
  audio.play=async()=>{audio.paused=false;audio.fire('play');};
  el('page-data').textContent='[]';el('player-like').dataset.playerRating='1';el('player-dislike').dataset.playerRating='-1';
  const xhrs=[],timers=[];
  const requests=[];const listeners={},windowListeners={};let replaced=0;
  const main=new Element();main.replaceWith=()=>replaced++;
  const document={documentElement:new Element(),hidden:false,title:'Music',getElementById:el,
    querySelector:selector=>selector==='.music-content'?main:new Element(),querySelectorAll:()=>[],createElement:()=>new Element(),
    addEventListener:(name,fn)=>{(listeners[name]??=[]).push(fn);}};
  const location={href:'http://music.test/track/1',origin:'http://music.test',pathname:'/track/1',assign(){throw Error('Unexpected full navigation');}};
  let clock=0;
  const context={Math:Object.assign(Object.create(Math),{random:options.random||Math.random}),crypto:require('node:crypto').webcrypto,performance:{now:()=>clock},document,location,URL,URLSearchParams,AbortController,console,navigator:{},setInterval(){},setTimeout(fn,delay){const timer={fn,delay,cancelled:false};timers.push(timer);return timer;},clearTimeout(timer){if(timer)timer.cancelled=true;},
    XMLHttpRequest:class extends Element{
      constructor(){super();this.upload=new Element();xhrs.push(this);}
      open(method,url){this.method=method;this.url=url;}
      setRequestHeader(name,value){(this.headers??={})[name]=value;}
      send(body){this.body=body;}
    },
    FormData:class{constructor(){this.entries=[];}append(...entry){this.entries.push(entry);}delete(name){this.entries=this.entries.filter(entry=>entry[0]!==name);}},history:{pushState(){}},DOMParser:class{parseFromString(){return {title:'Playlist',querySelector:s=>s==='.music-content'?new Element():null};}},
    window:{innerWidth:1280,innerHeight:900,addEventListener:(name,fn)=>{(windowListeners[name]??=[]).push(fn);},scrollTo(){}},confirm:()=>true,
    fetch:async(url,fetchOptions={})=>{requests.push({url,options:fetchOptions});return {ok:true,redirected:false,url:new URL(url,location.href).href,
      json:async()=>{if(url==='/api/folder-upload')return {id:'f'.repeat(32)};if(url.startsWith('/api/folder-upload/'))return options.progress||{state:'processing',total:3,completed:1,remaining:2};if(url==='/api/my-playlists'){if(options.playlistsError)throw Error('offline');return {playlists:options.playlists||[]};}return url==='/api/resume'?resume:url.startsWith('/api/next/')?{track:{id:3,url:'/audio/3',cover:'/cover/3',title:'Three',artist:'Artist'}}:url.startsWith('/api/reaction/')?{value:0}:{position:41};},text:async()=>'<main></main>'};}};
  const source=fs.readFileSync('builtin/dodomusic/static/music.js','utf8').replace(/\}\)\(\);\s*$/,"globalThis.player={playAt,advance,saveProgress,setQueue:q=>{queue=q;pageTracks=q},queueIds:()=>queue.map(t=>t.id)};})();");
  vm.runInNewContext(source,context);
  const tracks=[1,2].map(id=>({id,url:'/audio/'+id,cover:'/cover/'+id,title:'Track '+id,artist:'Artist'}));
  context.player.setQueue(tracks);
  const settle=async()=>{for(let i=0;i<15;i++)await Promise.resolve();};
  return {resolveResume,context,audio,el,xhrs,timers,requests,listeners,windowListeners,settle,main,replaced:()=>replaced,tick:seconds=>{clock+=seconds*1000;audio.fire('timeupdate');}};
}
test('every selection and automatic transition starts at zero without requesting resume data',async()=>{
  const f=fixture();await f.context.player.playAt(0);f.audio.fire('loadedmetadata');assert.equal(f.audio.currentTime,0);
  f.audio.currentTime=100;f.audio.ended=true;f.audio.fire('ended');await f.settle();f.audio.fire('loadedmetadata');
  assert.equal(f.audio.src,'/audio/2');assert.equal(f.audio.currentTime,0);
  f.audio.currentTime=100;f.audio.ended=true;f.audio.fire('ended');await f.settle();f.audio.fire('loadedmetadata');
  assert.equal(f.audio.src,'/audio/3');assert.equal(f.audio.currentTime,0);
  assert.equal(f.requests.filter(r=>r.url.startsWith('/api/progress/')&&!r.options.method).length,0);
  const writes=f.requests.filter(r=>r.options.method==='POST'&&r.url==='/api/progress/1');
  assert.ok(writes.length);assert.equal(writes.at(-1).options.body.get('position'),'0');
});
test('playlist mutation keeps the active audio element and playback running',async()=>{
  const f=fixture();await f.context.player.playAt(0,true,0);f.audio.fire('loadedmetadata');f.audio.currentTime=17;
  const form={action:'http://music.test/track/1/playlist',method:'post',dataset:{},matches:()=>false,querySelector:()=>null,querySelectorAll:()=>[]};
  let prevented=false;
  await f.listeners.submit[0]({target:form,preventDefault(){prevented=true;}});
  assert.equal(prevented,true);assert.equal(f.audio.src,'/audio/1');assert.equal(f.audio.currentTime,17);assert.equal(f.audio.paused,false);assert.equal(f.replaced(),1);
});
test('repeat toggles between autoplay and one-track repeat without an off mode',async()=>{
  const f=fixture();await f.context.player.playAt(0,true,0);f.audio.fire('loadedmetadata');f.el('repeat').click();
  assert.equal(f.el('repeat').getAttribute('aria-label'),'Repeat: one track');
  f.audio.currentTime=100;f.audio.ended=true;f.audio.fire('ended');await f.settle();assert.equal(f.audio.src,'/audio/1');assert.equal(f.audio.currentTime,0);
  f.el('repeat').click();assert.equal(f.el('repeat').getAttribute('aria-label'),'Autoplay');
});

test('qualified listening is counted once per playback and seeking cannot instantly inflate it',async()=>{
  const f=fixture();await f.context.player.playAt(0);f.audio.fire('loadedmetadata');
  f.audio.currentTime=90;f.tick(1);await f.settle();
  assert.equal(f.requests.filter(r=>r.url==='/api/listen/1').length,0);
  for(let i=0;i<30;i++)f.tick(1);
  await f.settle();
  assert.equal(f.requests.filter(r=>r.url==='/api/listen/1').length,1);
  for(let i=0;i<30;i++)f.tick(1);
  assert.equal(f.requests.filter(r=>r.url==='/api/listen/1').length,1);
});
test('right click opens the same actions and Play next inserts after the current track without interrupting playback',async()=>{
  const f=fixture();await f.context.player.playAt(0);f.audio.fire('loadedmetadata');
  let prevented=false;
  f.listeners.contextmenu[0]({target:{closest:()=>({dataset:{trackMenu:'2'}})},clientX:100,clientY:100,preventDefault(){prevented=true;}});
  await f.settle();assert.equal(prevented,true);assert.equal(f.el('song-menu').hidden,false);
  await f.el('song-menu').listeners.click[0]({target:{closest:()=>({dataset:{menuAction:'next'}})}});
  assert.deepEqual(Array.from(f.context.player.queueIds()),[1,2,2]);
  assert.equal(f.audio.src,'/audio/1');assert.equal(f.audio.paused,false);
});

for(const [name,options] of [
  ['long playlist list',{playlists:Array.from({length:30},(_,id)=>({id,title:'Playlist '+id}))}],
  ['empty playlist list',{}],['playlist loading error',{playlistsError:true}],
])test('song menu stays inside the viewport after '+name+' and resizing',async()=>{
  const f=fixture(options),menu=f.el('song-menu'),container=f.el('menu-playlists'),viewport=f.context.window;
  Object.defineProperty(menu,'offsetWidth',{get:()=>Math.min(270,viewport.innerWidth-24)});
  Object.defineProperty(menu,'offsetHeight',{get:()=>Math.min(
    280+(container.hidden?0:container.textContent?80:(container.children?.length||0)*44),
    viewport.innerHeight*.7,viewport.innerHeight-24)});
  const assertFits=()=>{
    const left=parseFloat(menu.style.left),top=parseFloat(menu.style.top);
    assert.ok(left>=12 && left+menu.offsetWidth<=viewport.innerWidth-12);
    assert.ok(top>=12 && top+menu.offsetHeight<=viewport.innerHeight-12);
  };
  f.listeners.contextmenu[0]({target:{closest:()=>({dataset:{trackMenu:'2'}})},clientX:1270,clientY:890,preventDefault(){}});
  assertFits();
  const initialTop=parseFloat(menu.style.top);
  await menu.listeners.click[0]({target:{closest:()=>({dataset:{menuAction:'playlist'}})}});
  assertFits();assert.ok(parseFloat(menu.style.top)<initialTop);
  if(options.playlists)assert.equal(container.children.length,30);
  else assert.ok(container.textContent.length>0);
  viewport.innerWidth=240;viewport.innerHeight=300;
  for(const listener of f.windowListeners.resize)listener();
  assertFits();
  // A fresh opening hides the expanded list and resets its scroll position.
  menu.scrollTop=150;
  f.listeners.contextmenu[0]({target:{closest:()=>({dataset:{trackMenu:'1'}})},clientX:230,clientY:290,preventDefault(){}});
  assert.equal(container.hidden,true);assert.equal(menu.scrollTop,0);assertFits();
});

test('only the initial bottom player restores the saved position and remains paused',async()=>{
  const track={id:9,url:'/audio/9',cover:'/cover/9',title:'Saved track',artist:'Artist'};
  const f=fixture({resume:{track,position:41}});await f.settle();f.audio.fire('loadedmetadata');
  assert.equal(f.audio.src,'/audio/9');assert.equal(f.audio.currentTime,41);assert.equal(f.audio.paused,true);
  f.el('toggle').click();await f.settle();assert.equal(f.audio.currentTime,41);assert.equal(f.audio.paused,false);
  f.audio.currentTime=47;f.audio.pause();await f.settle();
  const saved=f.requests.filter(r=>r.url==='/api/progress/9'&&r.options.method==='POST');
  assert.equal(saved.at(-1).options.body.get('position'),'47');
  f.context.player.setQueue([track]);await f.context.player.playAt(0);f.audio.fire('loadedmetadata');
  assert.equal(f.audio.currentTime,0);
});
test('a delayed restoration cannot replace a track selected by the listener',async()=>{
  const f=fixture({deferred:true});await f.context.player.playAt(1);f.audio.fire('loadedmetadata');
  f.resolveResume({track:{id:9,url:'/audio/9',title:'Old'},position:41});await f.settle();
  assert.equal(f.audio.src,'/audio/2');assert.equal(f.audio.currentTime,0);
});

test('private folder tracks disable ratings and playlist actions while retaining playback',async()=>{
  const f=fixture();
  f.context.player.setQueue([{id:9,url:'/audio/9',title:'Private folder track',folder_upload:true}]);
  await f.context.player.playAt(0);await f.settle();
  assert.equal(f.audio.src,'/audio/9');assert.equal(f.audio.paused,false);
  assert.equal(f.el('player-like').disabled,true);assert.equal(f.el('player-dislike').disabled,true);
  const actions=[new (f.el('song-menu').constructor)(),new (f.el('song-menu').constructor)(),new (f.el('song-menu').constructor)()];
  actions.forEach(button=>button.hidden=false);
  f.el('song-menu').querySelectorAll=()=>actions;
  f.listeners.contextmenu[0]({target:{closest:()=>({dataset:{trackMenu:'9'}})},clientX:100,clientY:100,preventDefault(){}});
  assert.equal(f.el('song-menu').hidden,false);assert.ok(actions.every(button=>button.hidden));
});

function folderForm(f,files){
  const element=()=>new (f.el('song-menu').constructor)();
  const input={name:'folder_audio',files,dataset:{audioExtensions:'.mp3,.m4a,.mp4,.aac,.wav,.flac,.ogg,.opus,.webm'}};
  const selection=element(),bar=element(),status=element(),button=element();
  const nodes={'input[name="folder_audio"]':input,'.folder-selection':selection,'.folder-progress':bar,'.form-progress':status};
  const form={action:'http://music.test/upload/folder',method:'post',dataset:{},matches:()=>false,
    querySelector:selector=>nodes[selector]||null,querySelectorAll:()=>[button]};
  input.form=form;
  return {input,selection,bar,status,button,submit:()=>f.listeners.submit[0]({target:form,preventDefault(){}})};
}
function folderFile(path,size=20){return {name:path.split('/').at(-1),webkitRelativePath:path,size};}

test('folder uploads skip non-audio and macOS metadata before sending, preserving relative paths',async()=>{
  const f=fixture();
  const form=folderForm(f,['Folder/A.MP3','Folder/sub/b.flac','Folder/.DS_Store','Folder/._A.MP3',
    'Folder/__MACOSX/c.mp3','Folder/cover.jpg','Folder/readme.txt'].map(path=>folderFile(path)));
  f.listeners.change[0]({target:form.input});
  assert.match(form.selection.textContent,/2 audio files selected · 5 .* skipped/);
  const pending=form.submit();await f.settle();
  assert.equal(f.xhrs.length,1);
  assert.deepEqual(f.xhrs[0].body.entries.map(entry=>entry[2]),['Folder/A.MP3','Folder/sub/b.flac']);
  f.xhrs[0].status=200;f.xhrs[0].responseURL='http://music.test/playlist/10';f.xhrs[0].responseText='<main></main>';
  f.xhrs[0].fire('load');await pending;
  assert.equal(f.replaced(),1);
});

test('folder upload shows byte progress then real file counts without interrupting playback',async()=>{
  const f=fixture();await f.context.player.playAt(0);await f.settle();
  f.audio.currentTime=17;
  const form=folderForm(f,[1,2,3].map(i=>folderFile(`Folder/${i}.wav`)));
  const pending=form.submit();await f.settle();const xhr=f.xhrs[0];
  assert.equal(form.bar.hidden,false);assert.equal(form.bar.value,0);assert.equal(form.button.disabled,true);
  xhr.upload.listeners.progress[0]({lengthComputable:true,loaded:25,total:100});
  assert.equal(form.bar.value,25);assert.match(form.status.textContent,/25%/);
  xhr.upload.fire('load');await f.settle();
  assert.equal(form.bar.value,33);assert.match(form.status.textContent,/1 of 3 files ready · 2 remaining/);
  assert.equal(xhr.headers['X-Folder-Upload'],'f'.repeat(32));
  assert.equal(f.audio.paused,false);assert.equal(f.audio.currentTime,17);
  xhr.status=200;xhr.responseURL='http://music.test/playlist/10';xhr.responseText='<main></main>';xhr.fire('load');
  await pending;
  assert.equal(form.bar.hidden,true);assert.equal(form.button.disabled,false);
  assert.ok(f.timers.filter(timer=>timer.delay===750).every(timer=>timer.cancelled));
  assert.equal(f.audio.paused,false);assert.equal(f.audio.currentTime,17);assert.equal(f.replaced(),1);
});

test('empty or oversized filtered folder selections do not send a request',async()=>{
  for(const files of [[folderFile('Folder/.DS_Store')],[folderFile('Folder/large.wav',256*1024*1024+1)],
    Array.from({length:201},(_,i)=>folderFile(`Folder/${i}.mp3`))]){
    const f=fixture();const form=folderForm(f,files);
    await form.submit();assert.equal(f.xhrs.length,0);assert.equal(form.button.disabled,false);
    assert.match(form.selection.textContent,/Choose 1–200 audio files/);
  }
});

test('folder upload failure restores controls and clears progress for retry',async()=>{
  const f=fixture();const form=folderForm(f,[folderFile('Folder/song.wav')]);
  const pending=form.submit();await f.settle();f.xhrs[0].fire('error');await pending;
  assert.equal(form.button.disabled,false);assert.equal(form.bar.hidden,true);
  assert.equal(f.replaced(),0);assert.match(f.el('player-status').textContent,/Connection lost/);
});

test('processing counters advance from server updates and polling stops before late responses',async()=>{
  const options={progress:{state:'processing',total:3,completed:1,remaining:2}};
  const f=fixture(options),form=folderForm(f,[1,2,3].map(i=>folderFile(`Folder/${i}.mp3`)));
  const pending=form.submit();await f.settle();const xhr=f.xhrs[0];
  xhr.upload.fire('load');await f.settle();
  assert.match(form.status.textContent,/1 of 3 files ready · 2 remaining/);
  options.progress={state:'processing',total:3,completed:2,remaining:1};
  await f.timers.at(-1).fn();
  assert.equal(form.bar.value,66);assert.match(form.status.textContent,/2 of 3 files ready · 1 remaining/);
  options.progress={state:'saving',total:3,completed:3,remaining:0};
  await f.timers.at(-1).fn();
  assert.equal(form.bar.value,100);assert.match(form.status.textContent,/Saving playlist… 3 of 3 files ready · 0 remaining/);
  let resolveProgress;
  options.progress=new Promise(resolve=>{resolveProgress=resolve;});
  const late=f.timers.at(-1).fn();await f.settle();
  xhr.status=200;xhr.responseURL='http://music.test/playlist/10';xhr.fire('load');await pending;
  const lastText=form.status.textContent;
  resolveProgress({state:'processing',total:3,completed:0,remaining:3});await late;
  assert.equal(form.status.textContent,lastText);
  assert.equal(form.bar.hidden,true);
});

test('temporary processing status errors retry and recover real counts',async()=>{
  const options={progress:{state:'processing',total:3,completed:1,remaining:2}};
  const f=fixture(options),form=folderForm(f,[1,2,3].map(i=>folderFile(`Folder/${i}.wav`)));
  const pending=form.submit();await f.settle();const xhr=f.xhrs[0];
  xhr.upload.fire('load');await f.settle();
  options.progress=Promise.reject(new Error('temporary disconnect'));
  await f.timers.at(-1).fn();
  assert.equal(form.bar.value,null);assert.match(form.status.textContent,/Progress temporarily unavailable/);
  options.progress={state:'processing',total:3,completed:2,remaining:1};
  await f.timers.at(-1).fn();
  assert.equal(form.bar.value,66);assert.match(form.bar.getAttribute('aria-valuetext'),/2 of 3 files ready · 1 remaining/);
  xhr.fire('error');await pending;
  assert.ok(f.timers.at(-1).cancelled);assert.equal(form.button.disabled,false);
});

for(const random of [()=>0,()=>0.999999])test('shuffle plays every track once per cycle without adjacent repeats: '+random(),async()=>{
  const f=fixture({random});
  const tracks=Array.from({length:7},(_,i)=>({id:i+1,url:'/audio/'+(i+1),title:'Track '+(i+1)}));
  f.context.player.setQueue(tracks);await f.context.player.playAt(3);f.el('shuffle').click();
  const played=[f.audio.src];
  for(let i=1;i<28;i++){
    if(i%2)f.el('next').click();else f.audio.fire('ended');
    await f.settle();played.push(f.audio.src);
  }
  for(let i=0;i<played.length;i+=7)assert.equal(new Set(played.slice(i,i+7)).size,7);
  for(let i=1;i<played.length;i++)assert.notEqual(played[i],played[i-1]);
  assert.equal(f.requests.filter(r=>r.url.startsWith('/api/next/')).length,0);
});
test('shuffle Previous retraces playback and Next returns through history',async()=>{
  const f=fixture({random:()=>0.999999});await f.context.player.playAt(0);f.el('shuffle').click();
  f.el('next').click();assert.equal(f.audio.src,'/audio/2');
  f.el('prev').click();assert.equal(f.audio.src,'/audio/1');
  f.el('next').click();assert.equal(f.audio.src,'/audio/2');
  f.el('next').click();assert.equal(f.audio.src,'/audio/1');
});
test('shuffle resets for a new playlist and manual selections count as played',async()=>{
  const f=fixture({random:()=>0});await f.context.player.playAt(0);f.el('shuffle').click();
  f.el('next').click();
  const tracks=[4,5,6,7].map(id=>({id,url:'/audio/'+id,title:'Track '+id}));
  f.context.player.setQueue(tracks);await f.context.player.playAt(1);
  await f.context.player.playAt(3);
  f.el('next').click();assert.equal(f.audio.src,'/audio/4');
  f.el('next').click();assert.equal(f.audio.src,'/audio/6');
  f.el('shuffle').click();f.el('next').click();assert.equal(f.audio.src,'/audio/7');
});
