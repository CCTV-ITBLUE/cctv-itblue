export function register(sdk){
 const {$,esc,fmt,api,button,empty,table,badge,navigate,refresh,toast,field,formDialog,saved}=sdk;
 let filter={state:'open',q:'',location_id:''}, offset=0, current=null;
 const advice={image_covered:'Ktoś mógł zasłonić, zamalować albo oślepić kamerę. Sprawdź podgląd na żywo i miejsce przy kamerze, a w razie potrzeby powiadom ochronę.',image_moved:'Kamera patrzy w inne miejsce niż wcześniej. Sprawdź podgląd na żywo. Jeśli przestawiono ją celowo, użyj przy kamerze przycisku „Obraz zmienił się celowo”. Po ponownym uruchomieniu sondy ten alarm zamyka się tylko tym przyciskiem.',image_frozen:'Kamera wysyła ciągle tę samą klatkę. Uruchom ją ponownie (np. odłącz zasilanie PoE na kilka sekund).',image_blurry:'Obraz jest wyraźnie mniej ostry niż zwykle. Sprawdź, czy obiektyw nie jest brudny, zaparowany lub opryskany.',drill:'To próba powiadomień. Przyjmij ją, a poniżej zobaczysz, komu i po ilu sekundach dotarła.',device_offline:'Sprawdź PoE, zasilanie i połączenie kamery z siecią sondy.',auth_error:'Popraw dane logowania, a następnie ręcznie odblokuj testy kamery.',stream_error:'Sprawdź ścieżkę RTSP, ustawienia strumienia i kodek.',data_stale:'Sprawdź stan sondy, jej kolejkę wyników oraz długość cyklu testów.',unknown:'Sprawdź konfigurację RTSP i obsługiwany sposób uwierzytelniania.',probe_offline:'Sprawdź zasilanie sondy, Internet w obiekcie i dostęp HTTPS do centrali.',probe_conflict:'Zweryfikuj fizyczną sondę, usuń skopiowaną konfigurację i wymień token.',probe_never_seen:'Uruchom i przypisz sondę w tej lokalizacji.',recorder_offline:'Sprawdź zasilanie rejestratora i jego połączenie z siecią sondy.',recorder_auth:'Popraw konto i hasło w edycji rejestratora. Sonda próbuje ponownie co godzinę.',recorder_no_data:'Wybierz Odczytaj dane przy rejestratorze i sprawdź uprawnienia konta.',not_recorded:'Sprawdź harmonogram nagrywania kanału, dysk i połączenie kamery z rejestratorem.',playback_failed:'Odtwórz nagranie bezpośrednio na rejestratorze i sprawdź dysk.',disk_failed:'Sprawdź dysk w menu rejestratora. Przed wymianą zabezpiecz potrzebne nagrania.',disk_smart:'Zaplanuj wymianę dysku i zabezpiecz potrzebne nagrania.',retention_short:'Sprawdź pojemność dysku, jakość nagrań i dni bez zapisu.',probe_health:'Sprawdź zegar NTP, wolne miejsce, kolejkę i obciążenie sondy.'};
 // Etap D: najpierw nieprzyjęte, potem przyjęte, na końcu zamknięte; otwarte od najstarszych, zamknięte od najnowszych.
 // Porządek dotyczy jednej strony (50 incydentów); centrala stronicuje od najnowszych.
 const rank=i=>i.closed_at?2:i.acknowledged_at?1:0;
 const when=i=>Date.parse(i.opened_at)||0;
 const urgent=(a,b)=>rank(a)-rank(b)||(rank(a)<2?when(a)-when(b):when(b)-when(a));
 function row(i){return `<article class="row-card"><div><h3>${esc(i.subject)}</h3><p>${esc(i.description)}</p><p>Od ${esc(fmt(i.opened_at))} · ${esc(i.assigned_to||'Nieprzypisany')}</p></div><div class="row-meta">${badge(i.closed_at?'online':i.acknowledged_at?'unknown':'offline',i.closed_at?'Zamknięty':i.acknowledged_at?'Przyjęty':'Nieprzyjęty')}${button('Szczegóły →','incident-open',i.id)}</div></article>`;}
 // Incydenty jednego miejsca razem; miejsce z najpilniejszym incydentem na górze.
 function grouped(items){
  const by=new Map();
  for(const i of items){const key=i.location_id||i.location;by.set(key,[...(by.get(key)||[]),i]);}
  const groups=[...by.values()].map(g=>g.sort(urgent)).sort((a,b)=>urgent(a[0],b[0]));
  return groups.map(g=>`<section class="incident-group" aria-label="${esc(g[0].location)}"><h2>${esc(g[0].location)}<small>${esc(g[0].organization)} · ${g.length} ${g.length===1?'incydent':g.length%10>=2&&g.length%10<=4&&(g.length%100<12||g.length%100>14)?'incydenty':'incydentów'}</small></h2><div class="card-list">${g.map(row).join('')}</div></section>`).join('');
 }
 async function render(args){
 if(args[0])return detail(args[0]);
 current=null;
 const [locations,items]=await Promise.all([api('/locations?include_archived=true'),api('/incidents?'+new URLSearchParams(Object.entries({...filter,limit:51,offset}).filter(([,v])=>v!=='')))]);
 $('#page-body').innerHTML=`<form id="alarm-filter" class="toolbar" data-own-search><label>Stan<select name="state">${[['open','Otwarte'],['unacknowledged','Nieprzyjęte'],['closed','Zamknięte'],['all','Wszystkie']].map(([v,t])=>`<option value="${v}" ${filter.state===v?'selected':''}>${t}</option>`).join('')}</select></label><label>Lokalizacja<select name="location_id"><option value="">Wszystkie</option>${locations.map(l=>`<option value="${l.id}" ${l.id===filter.location_id?'selected':''}>${esc(l.name)}</option>`).join('')}</select></label>${field('Szukaj kamery, obiektu lub klienta','q',filter.q)}<button class="primary">Filtruj</button></form><div class="note">Przyjęcie incydentu zatrzymuje przypomnienia. Poprawny test sondy zamyka awarię automatycznie.</div>${items.length?grouped(items.slice(0,50)):empty('Brak incydentów w tym widoku','Zmień filtry, aby sprawdzić historię.')}<div class="toolbar"><span>Strona ${offset/50+1}</span>${offset?button('← Poprzednia','incident-prev'):''}${items.length>50?button('Następna →','incident-next'):''}</div>`;
 $('#alarm-filter').addEventListener('submit',e=>{e.preventDefault();filter=Object.fromEntries(new FormData(e.currentTarget));offset=0;refresh(true);});
 }
 // Etap 5: komu poszło powiadomienie o tym incydencie (także wynik próbnego alarmu).
 const deliveryKind={opened:'Alarm',reminder:'Przypomnienie',recovered:'Powrót'};
 const channelName={telegram:'Telegram',webpush:'Push',email:'E-mail'};
 const skipped={preference_channel:'kanał wyłączony w ustawieniach osoby',preference_kind:'ten rodzaj wyłączony w ustawieniach osoby',preference_place:'lokalizacja wyłączona w ustawieniach osoby',preference_reminder:'przypomnienia rzadziej według ustawień osoby',short_break:'krótka przerwa, bez wiadomości',superseded:'zastąpione nowszą wiadomością',expired:'za stare',null:'alarm się skończył'};
 function deliveryState(d){
  if(d.status==='sent')return badge('online','Dostarczone')+` <span class="muted">po ${d.after_s} s</span>`;
  if(d.status==='dead')return badge('offline','Nie dotarło')+` <span class="muted">${esc(d.error_code||'')}</span>`;
  if(d.status==='cancelled')return badge('unknown','Pominięte')+` <span class="muted">${esc(skipped[d.error_code]||d.error_code||'')}</span>`;
  if(d.status==='retry')return badge('unknown','Ponawianie')+` <span class="muted">${esc(d.error_code||'')}</span>`;
  const later=new Date(d.next_attempt_at)-Date.now()>60000;
  return badge('unknown',d.status==='sending'?'Wysyłanie':'Czeka')+(later?` <span class="muted">do ${esc(fmt(d.next_attempt_at))} (opóźnienie, pauza albo serwis)</span>`:'');
 }
 async function deliveries(i){
  const r=await api(`/notifications/incidents/${i.id}/deliveries`);
  const box=$('#incident-deliveries');if(!box||current?.id!==i.id)return;
  const accepted=r.acknowledged_at?`Przyjęte po ${Math.max(0,Math.round((new Date(r.acknowledged_at)-new Date(r.opened_at))/1000))} s przez ${esc(r.acknowledged_by||'—')}.`:r.closed_at?'Nikt nie przyjął.':'Czeka na przyjęcie (w panelu albo przyciskiem Przyjmuję w Telegramie).';
  const head=r.drill?`<h2>Wynik próby</h2><p>${r.closed_at?'Próba zakończona po 10 minutach. ':'Próba trwa 10 minut. '}${accepted}</p>`:'<h2>Komu poszło powiadomienie</h2>';
  box.innerHTML=head+(r.deliveries.length?table(['Osoba','Kanał','Wiadomość','Stan'],r.deliveries.map(d=>[esc(d.person),esc((channelName[d.channel]||d.channel)+' · '+d.label),esc(deliveryKind[d.kind]||d.kind),deliveryState(d)])):'<p class="muted">Jeszcze nikomu nie wysłano. Pierwsza wiadomość wychodzi po krótkim wstrzymaniu; strona odświeży się sama.</p>');
 }
 async function detail(id){
 const i=await api('/incidents/'+id);current=i;
 $('#page-body').innerHTML=`<div class="toolbar">${button('← Lista incydentów','incident-list')}${badge(i.closed_at?'online':'offline',i.closed_at?'Zamknięty':'Otwarty')}</div><article class="incident-detail"><p class="eyebrow">${esc(i.organization)} / ${esc(i.location)}</p><h2>${esc(i.subject)}</h2><p class="lead">${esc(i.description)}</p><p>${esc(i.address||'')}</p>${i.drill?'':`<p>Czas trwania: ${Math.max(0,Math.round(((i.closed_at?new Date(i.closed_at):new Date())-new Date(i.opened_at))/60000))} min · Ostatni pomiar: ${esc(fmt(i.last_tested_at))}${i.data_stale?' — nieaktualny':''}</p>`}<div class="stats">${sdk.stat('Początek',fmt(i.opened_at),'Czas przeglądarki')}${i.recorder_id||i.drill?'':sdk.stat('Ostatni poprawny test',fmt(i.last_success_at),'Według sondy')}${sdk.stat('Prowadzi',i.assigned_to||'Nikt',i.acknowledged_by?'Przyjął: '+i.acknowledged_by:'Oczekuje na przyjęcie')}</div><p class="note">${esc(i.cause==='device_offline'&&!i.device_id&&!i.recorder_id?'Sprawdź Wi-Fi lub kabel sondy, przełącznik i zasilanie kamer. Kamery mogą działać i nagrywać.':advice[i.cause]||'Sprawdź stan sondy w lokalizacji.')}${i.detail?' '+esc(i.detail):''}</p>${i.contact_phone?`<p>Telefon: ${/^[+0-9 ()-]+$/.test(i.contact_phone)?`<a href="tel:${esc(i.contact_phone.replace(/[ ()-]/g,''))}">${esc(i.contact_phone)}</a>`:esc(i.contact_phone)}</p>`:''}${i.contact_email?`<p>E-mail: ${esc(i.contact_email)}</p>`:''}${i.muted_until?`<p>Wyciszenie do: ${esc(fmt(i.muted_until))}</p>`:''}${i.maintenance_until?`<p>Planowy serwis do: ${esc(fmt(i.maintenance_until))}</p>`:''}${i.closed_at?`<p>Zamknięcie: ${esc(fmt(i.closed_at))} · ${esc(i.closed_kind||'historyczne')}</p>`:''}<div class="actions">${!i.closed_at&&!i.acknowledged_at?button('Przyjmij awarię','incident-ack',id,'primary'):''}${button('Przypisz operatora','incident-assign',id)}${!i.closed_at?button('Wycisz / wznów','incident-mute',id):''}${i.device_id?button('Historia pomiarów','incident-history',i.device_id):''}${i.device_id&&!i.closed_at?button('Testuj tę kamerę','incident-test',i.device_id):''}${button('Dodaj notatkę','incident-note',id)}</div></article><section id="incident-deliveries" aria-live="polite"></section><div class="section-title"><h2>Notatki serwisowe</h2></div>${i.notes.length?table(['Czas','Operator','Notatka'],i.notes.map(n=>[esc(fmt(n.created_at)),esc(n.actor),`<span class="multiline">${esc(n.body)}</span>`])):empty('Brak notatek','Zapisz wykonane czynności, aby zachować historię naprawy.')}`;
 if(sdk.isAdmin())deliveries(i).catch(error=>{const box=$('#incident-deliveries');if(box)box.innerHTML=`<p class="note">Nie udało się odczytać wysyłek: ${esc(error.message)}</p>`;});
 }
 async function action(name,id){
 if(name==='incident-open')return navigate('incidents/'+id);
 if(name==='incident-list')return navigate('incidents');
 if(name==='incident-next'){offset+=50;return refresh(true);}if(name==='incident-prev'){offset=Math.max(0,offset-50);return refresh(true);}
 if(name==='incident-ack'){await api(`/incidents/${id}/ack`,'POST');return saved('Przyjęto awarię');}
 if(name==='incident-history'){const rows=await api(`/devices/${id}/history`);return sdk.modal('Historia pomiarów',table(['Czas','Diagnoza'],rows.map(r=>[esc(fmt(r.tested_at)),badge(r.outcome)])));}
 if(name==='incident-test'){await api(`/devices/${id}/test`,'POST');return toast('Test kamery zlecony sondzie.');}
 if(name==='incident-note')return formDialog('Notatka serwisowa','<label>Wykonane czynności<textarea name="body" rows="5" maxlength="4000" required></textarea></label>',async b=>{await api(`/incidents/${id}/notes`,'POST',b);await saved();});
 if(name==='incident-mute')return formDialog('Wyciszenie powiadomień',field('Liczba minut','minutes','60','number','0 wznawia powiadomienia. Maksymalnie 10080.',true),async b=>{await api(`/incidents/${id}/mute`,'POST',{minutes:Number(b.minutes)});await saved();});
 if(name==='incident-assign'){const users=await api('/operators');return formDialog('Osoba prowadząca',sdk.selectField('Operator','username',users.map(u=>({id:u.username,name:u.username})),current?.assigned_to||'',true),async b=>{await api(`/incidents/${id}/assignee`,'PUT',{username:b.username||null});await saved();});}
 }
 // Otwarte incydenty pokazuje ekran Teraz przy każdej lokalizacji (etap B), więc bez osobnego widżetu.
 sdk.page({id:'incidents',group:'Monitoring',title:'Incydenty',order:50,description:'Wszystkie awarie: kto przyjął, kto prowadzi i historia napraw.',render,action});
}
