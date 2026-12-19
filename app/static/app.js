import * as ui from './ui.js';
import {registerUsers} from './users.js';
import {registerMine} from './mine.js';
const {$,esc,icon,toast} = ui;
// What a Użytkownik may open; everything else is for administrators. The central checks it too.
const memberPages=new Set(['dashboard','locations','devices','incidents','reports','my-notifications']);
const memberWidgets=new Set(['incidents']);
let me=null;
const isAdmin=()=>me?.role==='admin';
const pages = new Map();
const widgets = new Map();
const widgetCache = new Map();
// Menu sections in display order; a page without a known group goes to the last one.
const groups = ['Monitoring','Instalacje','System'];
const refreshEvery=15000;
let listQuery='',listRoute='';
let csrf='', logged=false, loading=false, rerender=false, route=['dashboard'], nextRefresh=Date.now()+refreshEvery;
async function api(path,method='GET',body){
 const response=await fetch('/api/v1'+path,{method,credentials:'same-origin',cache:'no-store',headers:{...(body!==undefined?{'Content-Type':'application/json'}:{}),...(method!=='GET'?{'X-CSRF-Token':csrf}:{})},...(body!==undefined?{body:JSON.stringify(body)}:{})});
 if(response.status===204)return null;
 const data=await response.json().catch(()=>({detail:'Nieprawidłowa odpowiedź centrali'}));
 if(!response.ok){if(response.status===401&&!path.includes('/auth/login'))showLogin();const detail=Array.isArray(data.detail)?data.detail.map(x=>x.loc.slice(1).join('.')+': '+x.msg).join('\n'):data.detail;throw new Error(detail||`Błąd HTTP ${response.status}`);}
 return data;
}
function showLogin(){logged=false;csrf='';me=null;document.body.classList.remove('role-user');$('#application').hidden=true;$('#login').hidden=false;$('#page-body').replaceChildren();if($('#modal').open)$('#modal').close();}
function navigate(path){const value='#/'+path;if(location.hash===value)routeChanged();else location.hash=value;}
async function saved(message='Zapisano zmiany'){if($('#modal').open)$('#modal').close();toast(message);await refresh(true);}
const sdk={...ui,api,navigate,refresh,saved,isAdmin,me:()=>me,page(def){if(pages.has(def.id))throw new Error('Powtórzona strona modułu');if(!isAdmin()&&!memberPages.has(def.id))return;pages.set(def.id,def);}, hasPage:id=>pages.has(id),
 // A module adds a box to the Przegląd page: {id,title,order,link:{label,page},render()->html}.
 widget(def){if(widgets.has(def.id))throw new Error('Powtórzony widżet modułu');if(!isAdmin()&&!memberWidgets.has(def.id))return;widgets.set(def.id,def);},
 // Fills a container with widget boxes. Last known content is shown at once, so a refresh never blanks a box.
 renderWidgets};
async function renderWidgets(host){
 const list=[...widgets.values()].sort((a,b)=>(a.order??100)-(b.order??100));
 host.innerHTML=list.map(w=>`<section class="widget" data-widget="${esc(w.id)}" aria-labelledby="widget-${esc(w.id)}"><div class="widget-head"><h2 id="widget-${esc(w.id)}">${esc(w.title)}</h2>${w.link?`<button type="button" class="quiet widget-link" data-nav="${esc(w.link.page)}">${esc(w.link.label)} →</button>`:''}</div><div class="widget-body">${widgetCache.get(w.id)??'<p class="widget-empty">Wczytywanie…</p>'}</div></section>`).join('');
 await Promise.all(list.map(async w=>{
  let html;try{html=await w.render();widgetCache.set(w.id,html);}catch(error){html=`<p class="widget-error" role="alert">Nie udało się wczytać: ${esc(error.message)}</p>`;}
  const body=host.querySelector(`[data-widget="${CSS.escape(w.id)}"] .widget-body`);if(body)body.innerHTML=html;
 }));
}
function showVersion(version){const b=$('#version');if(!b||!version)return;b.textContent='v'+version;b.setAttribute('aria-label',`Wersja centrali v${version} – historia zmian`);}
async function loadVersion(){try{showVersion((await api('/releases')).version);}catch{/* Numer uzupełni kolejna próba albo otwarcie historii, które pokaże błąd. */}}
const releaseCard=r=>`<article class="release"><div class="release-head"><h3>Wersja ${esc(r.version)}</h3>${r.current?ui.badge('online','Działająca wersja'):''}</div><p class="release-date">Wdrożono: ${r.deployed_at?`<time datetime="${esc(r.deployed_at)}">${esc(r.deployed_label)}</time>`:esc(r.deployed_label)}</p><ul>${r.changes.map(x=>`<li>${esc(x)}</li>`).join('')}</ul></article>`;
async function openReleases(){
 ui.modal('Historia zmian','<div id="releases"><p class="loading" role="status">Wczytywanie historii zmian…</p></div>');
 const box=$('#releases');const current=()=>box.isConnected&&$('#modal').open;
 try{const data=await api('/releases');showVersion(data.version);if(current())box.innerHTML=data.releases.map(releaseCard).join('');}
 catch(error){if(!current())return;box.innerHTML=`<p class="error" role="alert">Nie udało się wczytać historii zmian. ${esc(error.message)}</p><button type="button" class="secondary">Spróbuj ponownie</button>`;$('button',box).addEventListener('click',openReleases);}
}
// A temporary password from the administrator is replaced before anything else opens.
function askNewPassword(user){
 $('#login').hidden=true;$('#application').hidden=true;
 ui.modal('Ustaw własne hasło',`<form id="password-form"><p>Zalogowano hasłem tymczasowym. Ustaw własne hasło, aby przejść dalej.</p>${ui.field('Hasło tymczasowe','current','','password','',true)}${ui.field('Nowe hasło','new','','password','Co najmniej 12 znaków.',true)}${ui.field('Powtórz nowe hasło','again','','password','',true)}<p class="error" id="password-error" role="alert"></p><div class="modal-actions"><button type="button" class="secondary" id="password-logout">Wyloguj</button><button class="primary" type="submit">Zapisz hasło</button></div></form>`);
 $('#modal-close').hidden=true;
 $('#password-logout').addEventListener('click',async()=>{$('#modal-close').hidden=false;$('#modal').close();try{await api('/auth/logout','POST');}finally{showLogin();}});
 $('#password-form').addEventListener('submit',async e=>{e.preventDefault();const f=Object.fromEntries(new FormData(e.currentTarget));
  if(f.new!==f.again){$('#password-error').textContent='Nowe hasła się różnią.';return;}
  try{const changed=await api('/auth/password','POST',{current:f.current,new:f.new});$('#modal-close').hidden=false;$('#modal').close();toast('Hasło zmienione');await enter({...changed,csrf_token:user.csrf_token});}
  catch(error){$('#password-error').textContent=error.message;}});
}
async function enter(user){
 csrf=user.csrf_token;me=user;pages.clear();widgets.clear();widgetCache.clear();
 if(user.must_change_password)return askNewPassword(user);
 document.body.classList.toggle('role-user',!isAdmin());
 const modules=await api('/modules');
 for(const module of modules){if(!module.ui)continue;const extension=await import(module.ui);extension.register(sdk);}
 if(isAdmin())registerUsers(sdk);
 if(modules.some(m=>m.id==='notifications'))registerMine(sdk);
 const known=[...groups];for(const p of pages.values())if(p.group&&!known.includes(p.group))known.push(p.group);
 const section=p=>known.includes(p.group)?p.group:known.at(-1);
 $('nav').innerHTML=known.map((name,i)=>{const items=[...pages.values()].filter(p=>section(p)===name).sort((a,b)=>a.order-b.order);
  return items.length?`<div class="nav-group" role="group" aria-label="${esc(name)}"><div class="nav-group-label" aria-hidden="true">${esc(name)}</div>${items.map(p=>`<button data-page="${esc(p.id)}" class="nav-item" title="${esc(p.title)}">${icon(p.id)}<span class="nav-text">${esc(p.title)}</span></button>`).join('')}</div>`:'';}).join('');
 $('nav').querySelectorAll('[data-page]').forEach(n=>n.addEventListener('click',()=>navigate(n.dataset.page)));
 logged=true;$('#operator-name').textContent=(user.display_name||user.username)+(isAdmin()?'':' · Użytkownik');$('#login').hidden=true;$('#application').hidden=false;loadVersion();routeChanged();
 if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>toast('Powiadomienia tej przeglądarki są niedostępne.'));
}
function routeChanged(){
 route=location.hash.replace(/^#\/?/,'').split('/').filter(Boolean);if(!route.length)route=['dashboard'];
 if(!logged)return;
 let page=pages.get(route[0]);
 if(!page){$('#page-title').textContent='Moduł niedostępny';$('#page-description').textContent='Ten moduł nie jest włączony w centrali.';$('#page-body').innerHTML=ui.empty('Brak tej strony','Wybierz dostępny moduł z menu.');$('#create').hidden=true;return;}
 for(const n of document.querySelectorAll('[data-page]')){n.classList.toggle('active',n.dataset.page===page.id);n.setAttribute('aria-current',n.dataset.page===page.id?'page':'false');}
 $('#breadcrumb').textContent=page.title;$('#page-eyebrow').textContent=(page.group||'').toUpperCase();if(listQuery&&route.join('/')!==listRoute)listQuery='';listRoute=route.join('/');$('#page-filter').value=listQuery;$('#page-title').textContent=page.title;$('#page-description').textContent=page.description||'';
 $('#create').hidden=!page.create||!isAdmin();$('#create').textContent=page.createLabel||'+ Dodaj';$('#page-body').replaceChildren();
 refresh(true);
}
// Wstrzymuje wpisywanie w polu, a nie samo kliknięcie przycisku. Wyszukiwarka zachowuje treść i kursor.
const refreshPaused=()=>$('#modal').open||document.activeElement===$('#page-filter')||Boolean($('#page-body').contains(document.activeElement)&&document.activeElement.matches('input:not([data-keep-focus]),select,textarea,summary:not([data-keep-focus])'));
function rememberFocus(){
 const el=document.activeElement;if(!$('#page-body').contains(el))return()=>{};
 const selector=el.dataset.keepFocus!==undefined&&el.id?'#'+CSS.escape(el.id):el.dataset.action?`[data-action="${CSS.escape(el.dataset.action)}"][data-id="${CSS.escape(el.dataset.id||'')}"]`:'';
 return()=>{const next=selector&&!$('#modal').open&&document.activeElement===document.body?document.querySelector('#page-body '+selector):null;if(!next)return;next.focus({preventScroll:true});if(el.matches('input'))next.setSelectionRange(el.selectionStart,el.selectionEnd);};
}
async function refresh(force=false){
 if(!logged)return;if(loading){rerender=true;return;}
 nextRefresh=Date.now()+refreshEvery;
 if(!force&&refreshPaused())return;
 loading=true;$('#refresh').disabled=true;$('#page-body').setAttribute('aria-busy','true');
 try{const current=pages.get(route[0]);if(current){const restoreFocus=rememberFocus();await current.render(route.slice(1));restoreFocus();}listTools();$('#connection').hidden=true;$('#last-refresh').textContent='Ostatnia aktualizacja: '+new Date().toLocaleTimeString('pl-PL');}
 catch(error){$('#connection').hidden=false;$('#connection').textContent='Nie udało się odświeżyć danych. Wyświetlany stan może być nieaktualny. '+error.message;}
 finally{loading=false;$('#refresh').disabled=false;$('#page-body').setAttribute('aria-busy','false');if(rerender){rerender=false;refresh(true);}}
}
$('#login-form').addEventListener('submit',async e=>{e.preventDefault();const form=e.currentTarget;const b=$('button',form);b.disabled=true;$('#login-error').textContent='';try{await enter(await api('/auth/login','POST',Object.fromEntries(new FormData(form))));form.reset();}catch(error){$('#login-error').textContent=error.message;}finally{b.disabled=false;}});
$('#logout').addEventListener('click',async()=>{try{await api('/auth/logout','POST');showLogin();}catch(e){toast(e.message);}});
$('#version')?.addEventListener('click',openReleases);
$('#refresh').addEventListener('click',()=>refresh(true));
// Generic list tools: a text filter and a count for any page that renders cards, tiles or table rows.
// A report is never filtered: its print-out must hold every camera, as the CSV does.
const listItems=()=>route[0]==='reports'?[]:[...document.querySelectorAll('#page-body .card-list:not(.enrollment)>*, #page-body .device-grid>*, #page-body tbody tr:not(.fixed-table *)')];
function listTools(){
 const items=listItems(),own=Boolean($('#overview-search'));
 const worthIt=items.length>=8||Boolean(listQuery&&items.length);
 $('#page-tools').hidden=!worthIt||own;if(!worthIt||own)return;
 const q=listQuery.trim().toLowerCase();let shown=0;
 for(const el of items){const hit=!q||el.textContent.toLowerCase().includes(q);el.hidden=!hit;if(hit)shown++;}
 $('#page-count').textContent=q?`Pokazano ${shown} z ${items.length}`:`Pozycji: ${items.length}`;
}
$('#page-filter').addEventListener('input',e=>{listQuery=e.target.value;listTools();});
$('#create').addEventListener('click',()=>pages.get(route[0])?.create?.());
$('#modal-close').addEventListener('click',()=>$('#modal').close());
$('#modal').addEventListener('cancel',e=>{if($('#password-form'))e.preventDefault();});
// Zdarzenie przychodzi z opóźnieniem, a okno mogło już pokazać nową treść.
$('#modal').addEventListener('close',()=>{if(!$('#modal').open)$('#modal-body').replaceChildren();});
document.addEventListener('click',async e=>{const link=e.target.closest('[data-nav]');if(link)return navigate(link.dataset.nav);const t=e.target.closest('[data-action]');if(!t)return;try{if(t.dataset.action==='close')return $('#modal').close();await pages.get(route[0])?.action?.(t.dataset.action,t.dataset.id);}catch(e){toast(e.message);}});
window.addEventListener('hashchange',routeChanged);
setInterval(()=>{
 if(!logged||document.hidden)return;
 if(!loading&&Date.now()>=nextRefresh)refresh();
 const text=loading?'Odświeżanie danych…':refreshPaused()?'Odświeżanie wstrzymane podczas pracy na stronie':`Następne odświeżenie danych za ${Math.max(1,Math.ceil((nextRefresh-Date.now())/1000))} s`;
 if($('#next-refresh').textContent!==text)$('#next-refresh').textContent=text;
},1000);
document.addEventListener('visibilitychange',()=>{if(logged&&!document.hidden){refresh();loadVersion();}});
api('/auth/me').then(enter).catch(showLogin);
