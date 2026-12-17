/* Local v2 client. Reads only /api/danmaku; token is never logged or rendered. */
(function(){
'use strict';
const PREFIX='kanju_dm_v3_';
function read(k,d){try{const v=localStorage.getItem(PREFIX+k);return v===null?d:v}catch(_){return d}}
function save(k,v){try{localStorage.setItem(PREFIX+k,String(v))}catch(_){}}
const allowed={size:['small','normal','large','xlarge'],quality:['standard','clear','hd'],position:['top','bottom','area']};
const labels={size:{small:'小',normal:'标准',large:'大',xlarge:'特大'},quality:{standard:'标准',clear:'清晰',hd:'高清'},position:{top:'顶部',bottom:'底部',area:'全屏区域'},speed:{slow:'慢',normal:'标准',fast:'快',xfast:'很快'}};
window.KanjuDanmaku={attach:function(video,box,token){
 if(!video||!box||!/^av_/.test(token||''))return;
 if(window.__kjDmDispose){try{window.__kjDmDispose()}catch(_){ }window.__kjDmDispose=null}
 try{var _oldC=box.querySelector('.kj-dm-canvas');if(_oldC)_oldC.remove();}catch(_){}
 try{var _parent=box.parentElement;var _oldBar=_parent&&_parent.querySelector(':scope > .kj-dm-tools');if(_oldBar)_oldBar.remove();}catch(_){}
 let settings={size:read('size','normal'),quality:read('quality','hd'),position:read('position','top'),opacity:read('opacity','1'),speed:read('speed','slow')};
 for(const k in allowed)if(!allowed[k].includes(settings[k]))settings[k]=k==='size'?'normal':k==='quality'?'hd':'top';
 if(!['slow','normal','fast','xfast'].includes(settings.speed))settings.speed='slow';
 settings.opacity=Number(settings.opacity);if(!Number.isFinite(settings.opacity))settings.opacity=1;settings.opacity=Math.max(.2,Math.min(1,settings.opacity));
 let enabled=read('on','0')==='1',dead=false,raf=0,lastFrame=0,rows=[],cursor=0,bullets=[],windowKey=-1,seq=0,abort=null,missing=false,w=0,h=0,ratio=1,fullscreen=false,oldOverflow='',settingsVersioned=false;
 try{settingsVersioned=localStorage.getItem('kanju_dm_v3_version')==='1';if(!settingsVersioned){enabled=true;settings.size='normal';settings.quality='hd';settings.position='top';settings.opacity=1;settings.speed='slow';localStorage.setItem('kanju_dm_v3_on','1');localStorage.setItem('kanju_dm_v3_quality','hd');localStorage.setItem('kanju_dm_v3_opacity','1');localStorage.setItem('kanju_dm_v3_speed','slow');localStorage.setItem('kanju_dm_v3_version','1')}}catch(_){}
 const windows=new Map(),laneFree=new Array(5).fill(0);box.classList.add('kj-dm-player');
 const canvas=document.createElement('canvas');canvas.className='kj-dm-canvas';canvas.setAttribute('aria-hidden','true');box.appendChild(canvas);const ctx=canvas.getContext('2d');if(!ctx){canvas.remove();return}
 const bar=document.createElement('div');bar.className='kj-dm-tools';
 function selectHTML(k){const opts=k==='opacity'?['0.4','0.6','0.75','0.9','1'].map(v=>'<option value="'+v+'">'+Math.round(Number(v)*100)+'%</option>').join(''):(k==='speed'?['slow','normal','fast','xfast']:allowed[k]).map(v=>'<option value="'+v+'">'+labels[k][v]+'</option>').join('');return '<label class="kj-dm-setting">'+({size:'字号',quality:'清晰度',position:'位置',opacity:'不透明度',speed:'速度'})[k]+' <select data-setting="'+k+'" aria-label="弹幕'+({size:'字号',quality:'清晰度',position:'位置',opacity:'不透明度',speed:'速度'})[k]+'">'+opts+'</select></label>'}
 bar.innerHTML='<button type="button" class="kj-dm-toggle" aria-pressed="false">弹幕 关</button>'+selectHTML('size')+selectHTML('quality')+selectHTML('position')+selectHTML('speed')+selectHTML('opacity')+'<span class="kj-dm-status" aria-live="polite"></span><span class="kj-dm-diagnostic"></span>';
 box.insertAdjacentElement('afterend',bar);const btn=bar.querySelector('.kj-dm-toggle'),status=bar.querySelector('.kj-dm-status'),diag=bar.querySelector('.kj-dm-diagnostic'),fullBtn=null;
 for(const k of ['size','quality','position','speed','opacity'])bar.querySelector('[data-setting="'+k+'"]').value=String(settings[k]);
 function diagnostic(){diag.textContent='窗口 '+rows.length+' 条 · '+(Number(video.currentTime)||0).toFixed(1)+'s · 画布 '+(canvas.width?w+'×'+h:'0×0')+' · '+(video.paused?'暂停':'播放')}
 function resize(){if(dead)return;var _br=box.getBoundingClientRect?box.getBoundingClientRect():null;w=Math.max(0,box.clientWidth||0,_br?Math.round(_br.width):0);h=Math.max(0,box.clientHeight||0,_br?Math.round(_br.height):0);const dpr=window.devicePixelRatio||1;ratio=settings.quality==='standard'?1:settings.quality==='clear'?Math.min(dpr,1.5):Math.min(dpr,2);canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);canvas.style.width=w+'px';canvas.style.height=h+'px';ctx.setTransform(ratio,0,0,ratio,0,0);if(w&&h)draw();diagnostic()}
 function clear(){bullets=[];laneFree.fill(0);if(ctx)ctx.clearRect(0,0,w,h)}
 function locate(t){let l=0,r=rows.length;while(l<r){const m=(l+r)>>1;if(rows[m].timeMs<t*1000)l=m+1;else r=m}cursor=l}
 function syncUI(){btn.textContent='弹幕 '+(enabled?'开':'关');btn.setAttribute('aria-pressed',String(enabled));canvas.hidden=!enabled;for(const el of bar.querySelectorAll('select'))el.disabled=!enabled;bar.classList.toggle('kj-dm-disabled',!enabled)}
 function keyAt(t){return Math.floor(Math.max(0,t)/300)}
 async function load(t,force){if(dead||!enabled||missing)return;const k=keyAt(t);if(!force&&windowKey===k)return;const mine=++seq;if(abort){abort.abort();abort=null}windowKey=k;
  if(windows.has(k)){rows=windows.get(k);locate(t-.15);status.textContent='当前窗口 '+rows.length+' 条';diagnostic();start();return}
  const controller=new AbortController();abort=controller;status.textContent='弹幕加载中…';const timer=setTimeout(()=>{if(mine===seq)controller.abort()},18000);
  try{const r=await fetch('/api/danmaku?episode='+encodeURIComponent(token)+'&from='+k*300000+'&to='+(k+1)*300000,{signal:controller.signal,credentials:'same-origin'});const d=await r.json();if(dead||mine!==seq||windowKey!==k||!enabled)return;if(!r.ok||!d.ok)throw Error('request failed');if(d.status==='missing'){missing=true;rows=[];status.textContent='本集暂无弹幕';diagnostic();return}rows=Array.isArray(d.items)?d.items.filter(x=>x&&Number.isFinite(Number(x.timeMs))&&typeof x.text==='string').sort((a,b)=>a.timeMs-b.timeMs):[];windows.set(k,rows);while(windows.size>4)windows.delete(windows.keys().next().value);locate((Number(video.currentTime)||0)-.15);status.textContent='当前窗口 '+rows.length+' 条';diagnostic();start()}
  catch(e){if(!dead&&mine===seq&&enabled){status.textContent=e&&e.name==='AbortError'?'弹幕加载超时':'弹幕加载失败';diagnostic()}}
  finally{clearTimeout(timer);if(mine===seq)abort=null}
 }
 function fontSize(){return ({small:14,normal:18,large:23,xlarge:29})[settings.size]}
 function emit(dm,t){if(bullets.length>=20||!w||!h)return;const count=Math.min(5,Math.max(1,Math.floor(h/Math.max(25,fontSize()+6))));let lane=-1;for(let i=0;i<count;i++)if(laneFree[i]<=t){lane=i;break}if(lane<0)return;const font=fontSize(),text=String(dm.text).slice(0,120);ctx.font='600 '+font+'px sans-serif';const width=ctx.measureText(text).width,pps=({slow:26,normal:40,fast:56,xfast:74})[settings.speed],speed=pps;laneFree[lane]=t+(width+40)/speed;let color=(Number(dm.color)>>>0).toString(16).slice(-6).padStart(6,'0');bullets.push({text,font,width,lane,start:t,speed,color:'#'+color})}
 function draw(){if(!ctx||!w||!h)return;ctx.clearRect(0,0,w,h);if(!enabled)return;const t=Number(video.currentTime)||0;bullets=bullets.filter(b=>t-b.start<60&&t>=b.start&&(w-(t-b.start)*b.speed>-b.width));ctx.globalAlpha=settings.opacity;ctx.lineWidth=settings.quality==='standard'?1:settings.quality==='clear'?1.5:2;ctx.lineJoin='round';ctx.strokeStyle='rgba(0,0,0,.98)';ctx.textBaseline='top';for(const b of bullets){const x=w-(t-b.start)*b.speed;let y;if(settings.position==='bottom')y=h-12-(b.lane+1)*(b.font+7);else if(settings.position==='area')y=Math.max(4,Math.round(h*.2)+b.lane*Math.max(24,b.font+7));else y=8+b.lane*Math.max(24,b.font+7);ctx.font='600 '+b.font+'px sans-serif';ctx.fillStyle=b.color;ctx.strokeText(b.text,x,y);ctx.fillText(b.text,x,y)}ctx.globalAlpha=1;diagnostic()}
 function frame(ts){raf=0;if(dead||!enabled||video.paused||video.ended||document.hidden)return;if(ts-lastFrame>=33){lastFrame=ts;const t=Number(video.currentTime)||0;while(cursor<rows.length&&rows[cursor].timeMs<=t*1000){const dm=rows[cursor++];if(t-dm.timeMs/1000<1)emit(dm,t)}draw()}raf=requestAnimationFrame(frame)}
 function start(){if(!raf&&!dead&&enabled&&!video.paused&&!document.hidden)raf=requestAnimationFrame(frame)}
 function pause(){if(raf)cancelAnimationFrame(raf);raf=0;draw()}
 function seek(){clear();const t=Number(video.currentTime)||0;locate(t-.15);load(t,false);draw()}
 function onTime(){if(!enabled)return;if(!canvas.width||canvas.width<100){resize()}const t=Number(video.currentTime)||0;load(t,false);if(video.paused)draw();else start()}
 function positionResize(){resize()}
 function fsAfterLayout(fn){if(!fn)return;try{requestAnimationFrame(function(){fn();requestAnimationFrame(fn)})}catch(_){}} function fsMarkRotated(){try{var vw=window.innerWidth,vh=window.innerHeight;var q=vw>vh?0:90;box.style.setProperty('--kj-fs-rotate',q+'deg');box.style.setProperty('--kj-fs-w',(q?vh:vw)+'px');box.style.setProperty('--kj-fs-h',(q?vw:vh)+'px');box.classList.toggle('kj-dm-fs-rotated',q!==0)}catch(_){}} function fsUnlock(){try{if(screen.orientation&&screen.orientation.unlock)screen.orientation.unlock()}catch(_){}} function fallbackEnter(){if(box.classList.contains('kj-dm-pseudo-fullscreen'))return;
  try{if(window.__kjSyncFullIcon)window.__kjSyncFullIcon(true)}catch(_){}
  
 try{canvas.style.pointerEvents='none';}catch(_){}
 fullscreen=true;oldOverflow=document.documentElement.style.overflow;document.documentElement.style.overflow='hidden';fsMarkRotated();box.classList.add('kj-dm-pseudo-fullscreen');document.body.classList.add('kj-dm-fs-active');bar.classList.add('kj-dm-fs-tools');let exit=bar.querySelector('.kj-dm-exit');if(!exit){exit=document.createElement('button');exit.className='kj-dm-exit';exit.type='button';exit.textContent='退出全屏';bar.appendChild(exit);exit.onclick=exitFullscreen}try{if(screen.orientation&&screen.orientation.lock){screen.orientation.lock('landscape').then(function(){box.classList.remove('kj-dm-fs-rotated');fsAfterLayout(resize)}).catch(function(){})
}else if(box.requestFullscreen){box.requestFullscreen().catch(function(){})}}catch(_){}
 fsAfterLayout(resize);setTimeout(resize,300);status.textContent='网页全屏（弹幕可见）'}
 function exitFullscreen(){if(!box.classList.contains('kj-dm-pseudo-fullscreen'))return;
  try{if(window.__kjSyncFullIcon)window.__kjSyncFullIcon(false)}catch(_){}
  box.classList.remove('kj-dm-pseudo-fullscreen');box.classList.remove('kj-dm-fs-rotated');document.body.classList.remove('kj-dm-fs-active');document.documentElement.style.overflow=oldOverflow;bar.classList.remove('kj-dm-fs-tools');const e=bar.querySelector('.kj-dm-exit');if(e)e.remove();fullscreen=false;fsUnlock();if(document.fullscreenElement&&document.exitFullscreen){document.exitFullscreen().catch(function(){})}
 fsAfterLayout(resize);setTimeout(resize,300);status.textContent=''}
 function nativeFsEl(){return document.fullscreenElement||document.webkitFullscreenElement||null}
 // [REFCTRL-20261213] 自绘控制条调用这两个钩子
 window.__kjToggleFullscreen=function(){toggleFullscreen()};
 function toggleFullscreen(){
   if(box.classList.contains('kj-dm-pseudo-fullscreen')){exitFullscreen();return}
   var nf=nativeFsEl();
   if(nf===box){var ex=document.exitFullscreen||document.webkitExitFullscreen;var p=ex&&ex.call(document);if(p&&p.catch)p.catch(function(){});return}
   // [FS-JUDGE-20261213] 只认 fullscreenElement，不看 Promise：夸克会 resolve 但不真进全屏
   var req=box.requestFullscreen||box.webkitRequestFullscreen;
   var fell=false;
   function goFallback(){if(fell)return;fell=true;fallbackEnter()}
   if(!req){goFallback();return}
   try{
     var pending=req.call(box);
     if(pending&&pending.catch)pending.catch(goFallback);
   }catch(e){goFallback();return}
   setTimeout(function(){
     if(nativeFsEl()!==box){goFallback()}
   },450);
 }
 function onFsChange(){if(document.fullscreenElement===box){fullscreen=true;bar.classList.add('kj-dm-fs-tools');status.textContent='网页全屏（DOM弹幕可见）'}else if(fullscreen&&!box.classList.contains('kj-dm-pseudo-fullscreen')){fullscreen=false;bar.classList.remove('kj-dm-fs-tools')}resize()}
 function visibility(){if(document.hidden)pause();else start()}
 function onSetting(e){const el=e.target,k=el&&el.getAttribute('data-setting');if(!k)return;settings[k]=k==='opacity'?Number(el.value):el.value;save(k,settings[k]);if(k==='quality'||k==='size'||k==='position'||k==='speed'){clear();locate((Number(video.currentTime)||0)-.15);resize()}else draw()}
 btn.onclick=function(){enabled=!enabled;save('on',enabled?'1':'0');syncUI();clear();if(enabled){missing=false;windowKey=-1;load(Number(video.currentTime)||0,true);start()}else{seq++;if(abort)abort.abort();pause();status.textContent=''}};
 bar.addEventListener('change',onSetting);
(function(){var isOpen=false;function closeBar(ev){if(ev&&bar.contains(ev.target)&&ev.target!==bar)return;isOpen=false;bar.classList.remove('kj-dm-bar-open')}
function setOpen(v){isOpen=v;bar.classList.toggle('kj-dm-bar-open',v);if(v){setTimeout(function(){document.addEventListener('click',closeBar,{once:true})},0)}}
bar.addEventListener('click',function(ev){if(!box.classList.contains('kj-dm-pseudo-fullscreen'))return;
 var inBtn=ev.target&&ev.target.closest&&ev.target.closest('button');
 if(inBtn)return;
 ev.preventDefault();ev.stopPropagation();setOpen(!isOpen);});
var _ex=exitFullscreen;})();
if(fullBtn)fullBtn.onclick=toggleFullscreen;
 function dispose(){if(dead)return;dead=true;seq++;if(abort)abort.abort();pause();if(box.classList.contains('kj-dm-pseudo-fullscreen')){box.classList.remove('kj-dm-pseudo-fullscreen');document.documentElement.style.overflow=oldOverflow}bar.classList.remove('kj-dm-fs-tools');observer.disconnect();if(ro)ro.disconnect();video.removeEventListener('play',onPlay);video.removeEventListener('playing',onPlay);video.removeEventListener('loadedmetadata',resize);video.removeEventListener('resize',resize);video.removeEventListener('pause',pause);video.removeEventListener('ended',pause);video.removeEventListener('seeking',seek);video.removeEventListener('timeupdate',onTime);document.removeEventListener('visibilitychange',visibility);document.removeEventListener('fullscreenchange',onFsChange);window.removeEventListener('resize',positionResize);window.removeEventListener('orientationchange',positionResize);window.removeEventListener('pagehide',dispose);window.removeEventListener('hashchange',dispose);canvas.remove();bar.remove();box.classList.remove('kj-dm-player');if(window.__kjDmDispose===dispose)window.__kjDmDispose=null}
 function onPlay(){requestAnimationFrame(function(){resize();requestAnimationFrame(resize)});setTimeout(resize,260);start()}
 const observer=new MutationObserver(()=>{if(!video.isConnected)dispose()});observer.observe(document.getElementById('view')||document.body,{childList:true,subtree:true});const ro=window.ResizeObserver?new ResizeObserver(resize):null;if(ro)ro.observe(box);
 video.addEventListener('play',onPlay);video.addEventListener('playing',onPlay);video.addEventListener('loadedmetadata',resize);video.addEventListener('resize',resize);video.addEventListener('pause',pause);video.addEventListener('ended',pause);video.addEventListener('seeking',seek);video.addEventListener('timeupdate',onTime);document.addEventListener('visibilitychange',visibility);document.addEventListener('fullscreenchange',onFsChange);window.addEventListener('resize',positionResize);window.addEventListener('orientationchange',positionResize);window.addEventListener('pagehide',dispose);window.addEventListener('hashchange',dispose);window.__kjDmDispose=dispose;resize();syncUI();setTimeout(resize,150);setTimeout(resize,600);if(enabled){load(Number(video.currentTime)||0,true);start()}
}};
})();
