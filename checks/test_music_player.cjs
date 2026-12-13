const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
function fixture(){
  class Element{
    constructor(){this.listeners={};this.dataset={};this.attributes={};this.classList={add(){},toggle(){}};this.disabled=false;this.textContent='';this.content='token';this.value='0';this.hidden=true;}
    addEventListener(name,fn){(this.listeners[name]??=[]).push(fn);}
    fire(name){this['on'+name]?.();for(const fn of this.listeners[name]||[])fn({target:this});}
    setAttribute(k,v){this.attributes[k]=v;}
    getAttribute(k){return this.attributes[k]??null;}
    querySelector(){return new Element();}
    querySelectorAll(){return [];}
    append(){} replaceChildren(){} replaceWith(){} focus(){}
    click(){this.fire('click');}
  }
  const elements=new Map();const el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const audio=el('audio');audio.paused=true;audio.currentTime=0;audio.duration=100;audio.ended=false;
  Object.defineProperty(audio,'src',{get(){return this.source||'';},set(value){this.source=value;this.currentTime=0;this.ended=false;}});
  audio.pause=()=>{if(!audio.paused){audio.paused=true;audio.fire('pause');}};
  audio.play=async()=>{audio.paused=false;audio.fire('play');};
  el('page-data').textContent='[]';el('player-like').dataset.playerRating='1';el('player-dislike').dataset.playerRating='-1';
  const requests=[];const listeners={};let replaced=0;
  const main=new Element();main.replaceWith=()=>replaced++;
  const document={documentElement:new Element(),hidden:false,title:'Music',getElementById:el,
    querySelector:selector=>selector==='.music-content'?main:new Element(),querySelectorAll:()=>[],createElement:()=>new Element(),
    addEventListener:(name,fn)=>{(listeners[name]??=[]).push(fn);}};
  const location={href:'http://music.test/track/1',origin:'http://music.test',pathname:'/track/1',assign(){throw Error('Unexpected full navigation');}};
  const context={document,location,URL,URLSearchParams,AbortController,console,navigator:{},setInterval(){},setTimeout(){},clearTimeout(){},
    FormData:class{append(){}},history:{pushState(){}},DOMParser:class{parseFromString(){return {title:'Playlist',querySelector:s=>s==='.music-content'?new Element():null};}},
    window:{addEventListener(){},scrollTo(){}},confirm:()=>true,
    fetch:async(url,options={})=>{requests.push({url,options});return {ok:true,redirected:false,url:new URL(url,location.href).href,
      json:async()=>url==='/api/resume'?{track:null}:url.startsWith('/api/next/')?{track:{id:3,url:'/audio/3',cover:'/cover/3',title:'Three',artist:'Artist'}}:url.startsWith('/api/reaction/')?{value:0}:{position:41},text:async()=>'<main></main>'};}};
  const source=fs.readFileSync('builtin/dodomusic/static/music.js','utf8').replace(/\}\)\(\);\s*$/,"globalThis.player={playAt,advance,saveProgress,setQueue:q=>queue=q};})();");
  vm.runInNewContext(source,context);
  const tracks=[1,2].map(id=>({id,url:'/audio/'+id,cover:'/cover/'+id,title:'Track '+id,artist:'Artist'}));
  context.player.setQueue(tracks);
  const settle=async()=>{for(let i=0;i<15;i++)await Promise.resolve();};
  return {context,audio,el,requests,listeners,settle,main,replaced:()=>replaced};
}
test('manual resume is separate from zero-position automatic queue and recommendation transitions',async()=>{
  const f=fixture();await f.context.player.playAt(0);f.audio.fire('loadedmetadata');assert.equal(f.audio.currentTime,41);
  f.audio.currentTime=100;f.audio.ended=true;f.audio.fire('ended');await f.settle();f.audio.fire('loadedmetadata');
  assert.equal(f.audio.src,'/audio/2');assert.equal(f.audio.currentTime,0);
  f.audio.currentTime=100;f.audio.ended=true;f.audio.fire('ended');await f.settle();f.audio.fire('loadedmetadata');
  assert.equal(f.audio.src,'/audio/3');assert.equal(f.audio.currentTime,0);
  assert.equal(f.requests.filter(r=>r.url.startsWith('/api/progress/')&&!r.options.method).length,1);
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
