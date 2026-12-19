// Moje powiadomienia: each person decides which channels, which alarms, how often and when quiet.
// An administrator opens the same screen for anybody: #/my-notifications/<id>.
const channelNames={telegram:'Telegram',email:'E-mail',webpush:'Push w telefonie'};
const reminders=[['','Jak ustawiono w centrali (30 min, potem rzadziej)'],['0','Bez przypomnień'],['1800','Nie częściej niż co 30 minut'],['3600','Nie częściej niż co godzinę'],['14400','Nie częściej niż co 4 godziny']];
const delays=[['0','Od razu'],['300','Gdy trwa dłużej niż 5 minut'],['900','Gdy trwa dłużej niż 15 minut']];
const hhmm=m=>String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
const minutes=v=>{const [h,m]=String(v||'0:0').split(':').map(Number);return (h*60+m)%1440;};

export function registerMine(sdk){
 const {$,esc,fmt,button,modal,toast,api,empty}=sdk;
 let data=null,who='',dirty=false,timer=null;
 const base=()=>who?`/notifications/people/${who}`:'/notifications/me';
 const self=()=>!who||who===sdk.me()?.id;

 function check(name,label,on,hint='',disabled=false){
  return `<label class="check-label"><input type="checkbox" name="${name}" ${on?'checked':''} ${disabled?'disabled':''}><span>${esc(label)}${hint?`<small class="muted"> — ${esc(hint)}</small>`:''}</span></label>`;
 }
 function radio(name,value,label,current){
  return `<label class="check-label"><input type="radio" name="${name}" value="${value}" ${String(current)===String(value)?'checked':''}><span>${esc(label)}</span></label>`;
 }
 function select(name,options,current){
  return `<select name="${name}">${options.map(([v,l])=>`<option value="${v}" ${String(current??'')===v?'selected':''}>${esc(l)}</option>`).join('')}</select>`;
 }

 function body(){
  const f=$('#mine-form');const on=n=>f.elements[n]?.checked??false;
  const chosen=[...f.querySelectorAll('input[name="place"]:checked')].map(x=>x.value);
  const r=f.elements.reminder_every_s.value;
  return {telegram_on:on('telegram_on'),push_on:on('push_on'),email_mode:f.elements.email_mode.value,
   site_alarms:on('site_alarms'),camera_alarms:on('camera_alarms'),recorder_alarms:on('recorder_alarms'),
   recoveries:on('recoveries'),system:on('system'),reminder_every_s:r===''?null:Number(r),
   delay_s:Number(f.elements.delay_s.value),quiet_on:on('quiet_on'),
   quiet_from:minutes(f.elements.quiet_from.value),quiet_until:minutes(f.elements.quiet_until.value),
   location_ids:f.elements.places?.value==='some'?chosen:null};
 }

 function warnings(s){
  const live=data.targets.filter(t=>t.enabled);const list=[];
  if(!live.length)list.push(self()?'Nie masz jeszcze żadnego kanału: włącz push na tym urządzeniu albo poproś administratora o link do Telegrama.':'Ta osoba nie ma jeszcze żadnego kanału.');
  const works=live.some(t=>t.channel==='telegram'?s.telegram_on:t.channel==='webpush'?s.push_on:s.email_mode!=='off');
  if(live.length&&!works)list.push('Wszystkie kanały są wyłączone: nie przyjdzie żadne powiadomienie.');
  if(!s.site_alarms&&!s.camera_alarms&&!s.recorder_alarms)list.push('Wyłączone są wszystkie rodzaje awarii.');
  return list.map(x=>`<p class="note warn">${esc(x)}</p>`).join('');
 }

 function estimateText(e){
  if(!e.before&&!e.after)return 'W ostatniej dobie nie było wiadomości do tej osoby.';
  return `W ostatniej dobie: <strong>${e.before}</strong> wiadomości. Z tymi ustawieniami byłoby: <strong>${e.after}</strong>.`;
 }

 function pauseBar(s){
  const now=Date.now();const until=s.paused_until&&new Date(s.paused_until).getTime()>now?s.paused_until:null;
  const admin=data.person.role==='admin';
  if(until)return `<div class="note warn mine-pause"><span>Powiadomienia wstrzymane do <strong>${esc(fmt(until))}</strong>.${admin?' Awarie sond i lokalizacji przychodzą nadal.':''}</span>${button('Wznów teraz','mine-pause','0','primary')}</div>`;
  return `<div class="mine-pause"><span>Wstrzymaj wszystko:</span>${button('1 godzina','mine-pause','60','quiet')}${button('4 godziny','mine-pause','240','quiet')}${button('Do rana','mine-pause','morning','quiet')}</div>`;
 }

 function channels(s){
  const rows=data.targets.map(t=>{
   const waiting=t.invited_until&&!t.enabled;
   const state=waiting?'czeka na otwarcie linku':t.enabled?'':'wyłączony';
   const tools=t.enabled&&self()?button('Test','mine-test',t.id,'quiet')+button('Usuń','mine-remove',t.id,'quiet'):'';
   return `<li><span>${esc(channelNames[t.channel]||t.channel)}: ${esc(t.label)}${state?` <span class="badge ${waiting?'warn':''}">${state}</span>`:''}</span><span class="actions">${tools}</span></li>`;}).join('');
  const add=(self()&&data.push.ready?button('Włącz push na tym urządzeniu','mine-push','','quiet'):'')
   +(sdk.isAdmin()&&data.telegram_bot?button('Link do Telegrama','mine-telegram','','quiet'):'');
  return `<fieldset><legend>Kanały</legend>
   ${rows?`<ul class="mine-targets">${rows}</ul>`:''}${add?`<div class="toolbar">${add}</div>`:''}
   ${check('telegram_on','Telegram',s.telegram_on)}
   ${check('push_on','Push w telefonie i przeglądarce',s.push_on)}
   <div class="mine-row"><span>E-mail:</span>${radio('email_mode','live','na bieżąco',s.email_mode)}${radio('email_mode','daily','podsumowanie dzienne o 7:00',s.email_mode)}${radio('email_mode','off','wyłączony',s.email_mode)}</div>
  </fieldset>`;
 }

 function form(){
  const s=data.settings,admin=data.person.role==='admin';
  const some=s.location_ids!==null&&s.location_ids!==undefined;
  const places=data.locations.length>1&&!admin?`<fieldset><legend>Lokalizacje</legend>
   ${radio('places','all','Wszystkie moje lokalizacje',some?'some':'all')}${radio('places','some','Tylko wybrane:',some?'some':'all')}
   <div class="mine-places">${data.locations.map(l=>`<label class="check-label"><input type="checkbox" name="place" value="${esc(l.id)}" ${some&&s.location_ids.includes(l.id)?'checked':''}><span>${esc(l.name)}</span></label>`).join('')}</div>
  </fieldset>`:'';
  return `<form id="mine-form" class="mine">
   ${who&&!self()?`<p class="note">Ustawienia dla: <strong>${esc(data.person.name)}</strong>. ${data.person.panel_access?'Ta osoba zobaczy je u siebie i może je zmienić.':'Ta osoba nie loguje się do panelu, więc ustawia je administrator.'}</p>`:''}
   <div id="mine-warn">${warnings(s)}</div>
   ${pauseBar(s)}
   <p class="note" id="mine-estimate">${estimateText(data.estimate)}</p>
   ${channels(s)}
   <fieldset><legend>Co ma przychodzić</legend>
    ${check('site_alarms','Awaria sondy lub całej lokalizacji',admin||s.site_alarms,admin?'administrator dostaje zawsze':'',admin)}
    ${check('camera_alarms','Awarie kamer',s.camera_alarms)}
    ${check('recorder_alarms','Rejestratory',s.recorder_alarms)}
    ${check('recoveries','Powrót do działania',s.recoveries,'tylko po awariach, o których była wiadomość')}
    ${admin?check('system','Sprawy systemowe: kopie bazy, nieudane logowania',s.system):''}
   </fieldset>
   <fieldset><legend>Jak często</legend>
    <label class="mine-row"><span>Przypomnienia, dopóki nikt nie przyjmie:</span>${select('reminder_every_s',reminders,s.reminder_every_s??'')}</label>
    <label class="mine-row"><span>Powiadom o awarii:</span>${select('delay_s',delays,String(s.delay_s))}</label>
    <p class="muted">Krótsze przerwy nie przychodzą jako alarm. Widać je w panelu i w podsumowaniu dziennym e-mailem, jeśli je wybrano.${admin?' Awarie sond i lokalizacji administrator dostaje od razu, z przypomnieniami jak w centrali.':''}</p>
   </fieldset>
   <fieldset><legend>Godziny ciszy</legend>
    ${check('quiet_on','Włącz godziny ciszy',s.quiet_on)}
    <div class="mine-row"><span>od</span><input type="time" name="quiet_from" value="${hhmm(s.quiet_from)}" step="900"><span>do</span><input type="time" name="quiet_until" value="${hhmm(s.quiet_until)}" step="900"></div>
    <p class="muted">W tym czasie przychodzi tylko awaria sondy lub całej lokalizacji. Reszta przyjdzie po ciszy, jeśli awaria nadal trwa.</p>
   </fieldset>
   ${places}
   <p class="error" id="mine-error" role="alert"></p>
   <div class="toolbar">${button('Zapisz ustawienia','mine-save','','primary')}<span id="mine-undo" hidden>${button('Cofnij zmiany','mine-reset','','quiet')}</span></div>
  </form>`;
 }

 async function estimate(){
  try{const e=await api(base()+'/estimate','POST',body());$('#mine-estimate').innerHTML=estimateText(e);}catch(error){$('#mine-estimate').textContent=error.message;}
 }
 function changed(){
  dirty=true;$('#mine-undo').hidden=false;
  $('#mine-warn').innerHTML=warnings(body());
  clearTimeout(timer);timer=setTimeout(estimate,400);
 }
 function show(){
  $('#page-body').innerHTML=form();
  const f=$('#mine-form');
  f.addEventListener('change',changed);
  f.addEventListener('submit',e=>e.preventDefault());
 }

 async function render(args=[]){
  const next=args[0]&&sdk.isAdmin()?args[0]:'';
  if(dirty&&next===who&&data)return; // Do not lose what the person is typing.
  who=next;dirty=false;
  try{data=await api(base());}catch(error){$('#page-body').innerHTML=empty('Nie udało się wczytać ustawień',error.message);return;}
  $('#page-title').textContent=who&&!self()?'Powiadomienia: '+data.person.name:'Moje powiadomienia';
  show();
 }

 async function push(){
  if(!('serviceWorker' in navigator)||!('PushManager' in window))throw new Error('Ta przeglądarka nie obsługuje push. Użyj Telegrama.');
  const permission=await Notification.requestPermission();if(permission!=='granted')throw new Error('Powiadomienia są wyłączone w ustawieniach przeglądarki.');
  const registration=await navigator.serviceWorker.ready;
  const encoded=data.push.vapid_public_key.replace(/-/g,'+').replace(/_/g,'/');
  const bytes=Uint8Array.from(atob(encoded+'='.repeat((4-encoded.length%4)%4)),c=>c.charCodeAt(0));
  const subscription=await registration.pushManager.getSubscription()||await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:bytes});
  await api('/notifications/me/push','POST',{subscription:subscription.toJSON()});
  toast('Push na tym urządzeniu włączony. Wyślij test.');
 }

 async function action(kind,id){
  if(kind==='mine-save'){
   try{data=await api(base(),'PUT',body());}catch(error){$('#mine-error').textContent=error.message;return;}
   dirty=false;show();return toast('Zapisano ustawienia powiadomień');
  }
  if(kind==='mine-reset'){dirty=false;return render(who?[who]:[]);}
  if(kind==='mine-pause'){
   if(dirty&&!confirm('Masz niezapisane zmiany. Wstrzymać bez ich zapisywania?'))return;
   data=await api(base()+'/pause','POST',{minutes:id==='morning'?null:Number(id)});
   dirty=false;show();return toast(id==='0'?'Powiadomienia wznowione':'Powiadomienia wstrzymane');
  }
  if(kind==='mine-test'){await api(`/notifications/me/targets/${id}/test`,'POST');return toast('Wysłano test. Sprawdź telefon.');}
  if(kind==='mine-remove'){
   if(!confirm('Usunąć ten kanał? Ponowne dodanie Telegrama wymaga nowego linku od administratora.'))return;
   data=await api(`/notifications/me/targets/${id}`,'DELETE');dirty=false;show();return toast('Usunięto');
  }
  if(kind==='mine-push'){await push();dirty=false;return render(who?[who]:[]);}
  if(kind==='mine-telegram'){
   const owner=who||sdk.me().id;
   const invite=await api('/telegram/invites','POST',{label:data.person.name.slice(0,80),owner_id:owner,location_ids:[]});
   modal('Link do Telegrama',`<p>Link dla: <strong>${esc(data.person.name)}</strong>, ważny do ${esc(fmt(invite.valid_until))}.</p>
    <p><code id="invite-link">${esc(invite.link)}</code></p>
    <p class="muted">Otwórz go w Telegramie na telefonie tej osoby. Link działa raz.</p>
    <div class="modal-actions"><button type="button" class="secondary" id="copy-link">Skopiuj</button><button type="button" class="primary" data-action="close">Gotowe</button></div>`);
   $('#copy-link').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(invite.link);toast('Skopiowano');}catch{toast('Zaznacz i skopiuj link ręcznie.');}});
   dirty=false;return render(who?[who]:[]);
  }
 }

 sdk.page({id:'my-notifications',group:'System',title:'Moje powiadomienia',order:58,
  description:'Co, skąd i kiedy do Ciebie przychodzi.',render,action});
}
