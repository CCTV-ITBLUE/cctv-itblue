// Użytkownicy: who may sign in, with which role, and which locations a Użytkownik sees.
// Only for administrators; the central refuses these calls to anybody else.
const roleNames={admin:'Administrator',user:'Użytkownik'};
const channelNames={telegram:'Telegram',email:'E-mail',webpush:'Push w telefonie'};
const rights=[
 ['Lokalizacje','wszystkie','wybrane przez administratora'],
 ['Stan, podgląd obrazu, raporty','tak','tak, swoich lokalizacji'],
 ['Przyjęcie i wyciszenie alarmu, „Testuj teraz”','tak','tak, swoich lokalizacji'],
 ['Przerwa serwisowa','tak','nie'],
 ['Kamery, rejestratory, lokalizacje, klienci','tak','nie'],
 ['Sondy: restart, aktualizacja, dodawanie','tak','nie'],
 ['Użytkownicy, powiadomienia, dziennik, stan systemu','tak','nie'],
];

export function registerUsers(sdk){
 const {$,esc,fmt,button,modal,toast,api}=sdk;
 let people=[],locations=[],organizations=[],channels=new Map();
 const placeName=id=>{const l=locations.find(x=>x.id===id);if(!l)return 'lokalizacja usunięta';const o=organizations.find(x=>x.id===l.organization_id);return o?`${l.name} (${o.name})`:l.name;};
 const initials=p=>(p.display_name||p.username).split(/\s+/).map(x=>x[0]).join('').slice(0,2).toUpperCase();
 const name=p=>p.display_name||p.username;

 function card(p){
  const me=sdk.me();
  const role=`<span class="badge ${p.role==='admin'?'info':''}">${roleNames[p.role]}</span>`;
  const where=p.role==='admin'?'Wszystkie lokalizacje':p.location_ids.map(placeName).join(', ');
  const login=!p.panel_access?'bez konta w panelu':p.must_change_password?'czeka na pierwsze logowanie':p.last_login_at?'ostatnie logowanie '+fmt(p.last_login_at):'jeszcze się nie logował';
  const chips=(channels.get(p.id)||[]).map(t=>{
   const waiting=t.invited_until&&!t.enabled;
   return `<span class="badge ${waiting?'warn':t.enabled?'ok':''}">${esc(channelNames[t.channel]||t.channel)}${waiting?': czeka na otwarcie linku':t.enabled?'':': wyłączony'}</span>`;}).join(' ');
  const actions=!p.active?button('Włącz','user-enable',p.id):
   button('Edytuj','user-edit',p.id)
   +(p.panel_access&&p.id!==me?.id?button('Nowe hasło','user-password',p.id,'quiet'):'')
   +(sdk.hasPage('my-notifications')?button('Powiadomienia','user-notify',p.id,'quiet'):'')
   +(sdk.hasPage('notifications')?button('Link do Telegrama','user-telegram',p.id,'quiet'):'')
   +(p.id!==me?.id?button('Wyłącz','user-disable',p.id,'quiet'):'');
  return `<article class="row-card${p.active?'':' muted'}"><div class="row-title"><div class="row-icon" aria-hidden="true">${esc(initials(p))}</div><div>
   <h3>${esc(name(p))} ${p.active?role:'<span class="badge">Wyłączony</span>'} ${p.username===me?.username?'<span class="badge">To Ty</span>':''}</h3>
   <p>Login: ${esc(p.username)} · ${esc(where)} · ${esc(login)}</p>${chips?`<p>${chips}</p>`:''}</div></div>
   <div class="actions">${actions}</div></article>`;
 }

 async function render(){
  [people,locations,organizations]=await Promise.all([api('/users'),api('/locations'),api('/organizations')]);
  if(sdk.hasPage('notifications')){
   const lists=await Promise.all(people.map(p=>api('/notifications/targets?owner_id='+p.id).catch(()=>[])));
   channels=new Map(people.map((p,i)=>[p.id,lists[i]]));
  }
  $('#page-body').innerHTML=`<p class="note">Użytkownik widzi i dostaje alarmy tylko z lokalizacji wybranych przez administratora. Zmiany w instalacji, sondy i konta należą do administratora. Zmiana roli lub wyłączenie konta wylogowuje tę osobę.</p>
   <div class="card-list">${people.map(card).join('')}</div>
   <div class="section-title"><h2>Uprawnienia ról</h2><span>tylko do wglądu</span></div>
   <div class="fixed-table">${sdk.table(['','Administrator','Użytkownik'],rights.map(r=>r.map(esc)))}</div>`;
 }

 function form(p){
  const editing=Boolean(p);
  p=p||{role:'user',location_ids:[],panel_access:true,active:true};
  const places=locations.map(l=>`<label class="check-label"><input type="checkbox" name="place:${esc(l.id)}" ${p.location_ids.includes(l.id)?'checked':''}>${esc(placeName(l.id))}</label>`).join('')||'<p>Najpierw dodaj lokalizację.</p>';
  sdk.formDialog(editing?'Edytuj: '+name(p):'Dodaj użytkownika',
   sdk.field('Imię i nazwisko lub nazwa','display_name',p.display_name||'','text','',true)
   +(editing?'':sdk.field('Login','username','','text','Małe litery, cyfry, kropka lub myślnik, np. jkowalski.',true))
   +`<fieldset><legend>Rola</legend>
     <label class="check-label"><input type="radio" name="role" value="user" ${p.role==='user'?'checked':''}>Użytkownik: tylko wybrane lokalizacje, bez zmian w instalacji</label>
     <label class="check-label"><input type="radio" name="role" value="admin" ${p.role==='admin'?'checked':''}>Administrator: wszystko, także konta i sondy</label></fieldset>
    <fieldset id="user-places" ${p.role==='admin'?'hidden':''}><legend>Lokalizacje, które widzi</legend>${places}</fieldset>
    <label class="check-label"><input type="checkbox" name="panel_access" ${p.panel_access?'checked':''}>Konto w panelu (bez niego osoba tylko dostaje powiadomienia)</label>`,
   async values=>{
    const body={display_name:values.display_name,role:values.role,panel_access:'panel_access' in values,
     location_ids:values.role==='user'?Object.keys(values).filter(k=>k.startsWith('place:')).map(k=>k.slice(6)):[]};
    const saved=editing?await api('/users/'+p.id,'PUT',{...body,active:p.active}):await api('/users','POST',{...body,username:values.username});
    await sdk.saved(editing?'Zapisano zmiany':'Dodano użytkownika');
    if(saved.temporary_password)showPassword(saved);
   },editing?'Zapisz':'Dodaj');
  $('#edit-form').addEventListener('change',e=>{if(e.target.name==='role')$('#user-places').hidden=e.target.value==='admin';});
 }

 function showPassword(p){
  modal('Hasło tymczasowe',`<p>Login: <strong>${esc(p.username)}</strong></p>
   <p>Hasło tymczasowe: <code id="temporary-password">${esc(p.temporary_password)}</code></p>
   <p class="muted">Pokazuję je tylko teraz. Przekaż je tej osobie osobiście albo telefonicznie. Przy pierwszym logowaniu trzeba je zmienić.</p>
   <div class="modal-actions"><button type="button" class="secondary" id="copy-password">Skopiuj</button><button type="button" class="primary" data-action="close">Gotowe</button></div>`);
  $('#copy-password').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(p.temporary_password);toast('Skopiowano');}catch{toast('Zaznacz i skopiuj hasło ręcznie.');}});
 }

 async function action(kind,id){
  const p=people.find(x=>x.id===id);
  if(kind==='user-edit')return form(p);
  if(kind==='user-notify')return sdk.navigate('my-notifications/'+id);
  if(kind==='user-password'){
   if(!confirm(`Nadać nowe hasło tymczasowe dla: ${name(p)}? Obecne przestanie działać, a ta osoba zostanie wylogowana.`))return;
   return showPassword(await api(`/users/${id}/password`,'POST'));
  }
  if(kind==='user-disable'||kind==='user-enable'){
   const on=kind==='user-enable';
   if(!on&&!confirm(`Wyłączyć konto: ${name(p)}? Ta osoba zostanie wylogowana i przestanie dostawać powiadomienia.`))return;
   await api('/users/'+id,'PUT',{display_name:name(p),role:p.role,location_ids:p.location_ids,panel_access:p.panel_access,active:on});
   return sdk.saved(on?'Konto włączone':'Konto wyłączone');
  }
  if(kind==='user-telegram'){
   const invite=await api('/telegram/invites','POST',{label:name(p).slice(0,80),owner_id:id,location_ids:[]});
   modal('Link do Telegrama',`<p>Link dla: <strong>${esc(name(p))}</strong>, ważny do ${esc(fmt(invite.valid_until))}.</p>
    <p><code id="invite-link">${esc(invite.link)}</code></p>
    <p class="muted">Wyślij go tylko tej osobie. Po otwarciu linku w Telegramie dostanie alarmy ze swoich lokalizacji.</p>
    <div class="modal-actions"><button type="button" class="secondary" id="copy-link">Skopiuj</button><button type="button" class="primary" data-action="close">Gotowe</button></div>`);
   $('#copy-link').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(invite.link);toast('Skopiowano');}catch{toast('Zaznacz i skopiuj link ręcznie.');}});
   return render();
  }
 }

 sdk.page({id:'users',group:'System',title:'Użytkownicy',order:55,description:'Kto ma dostęp, do których lokalizacji i jak dostaje alarmy.',
  create:()=>form(),createLabel:'+ Dodaj użytkownika',render,action});
}
