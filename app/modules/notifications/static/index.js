export function register(sdk){
 const {$,esc,fmt,api,button,empty,table,badge,toast,formDialog,field,selectField,saved,refresh}=sdk;
 let config,targets=[],locations=[];
 const channels={email:'E-mail',telegram:'Telegram',webpush:'Push w przeglądarce'};
 const status={pending:'Oczekuje',sending:'Wysyłanie',sent:'Przyjęto przez usługę',retry:'Ponowienie',dead:'Wymaga interwencji',cancelled:'Anulowano'};
 function scopeFields(){return selectField('Lokalizacja','location_id',locations,'',true).replace('Nieprzypisana','Wszystkie lokalizacje')+selectField('Ważność','minimum_severity',[{id:'warning',name:'Wszystkie alarmy'},{id:'critical',name:'Tylko krytyczne'}],'warning');}
 function add(){return formDialog('Dodaj odbiorcę',field('Nazwa odbiorcy','label','','text','Np. Telefon serwisowy',true)+selectField('Kanał','channel',[{id:'email',name:'E-mail'},{id:'telegram',name:'Telegram'}])+field('Adres e-mail lub ID czatu Telegram','address','','text','Dla Telegrama podaj ID czatu, nie token bota.',true)+scopeFields(),async b=>{b.location_ids=b.location_id?[b.location_id]:[];delete b.location_id;await api('/notifications/targets','POST',b);await saved('Dodano odbiorcę. Wyślij test i sprawdź jego odbiór.');});}
 async function push(){
 if(!config.channels.webpush)throw new Error('Administrator musi skonfigurować klucze push w centrali.');
 if(!('serviceWorker' in navigator)||!('PushManager' in window))throw new Error('Ta przeglądarka nie obsługuje push. Użyj poczty lub Telegrama.');
 const permission=await Notification.requestPermission();if(permission!=='granted')throw new Error('Powiadomienia są wyłączone w ustawieniach przeglądarki.');
 const registration=await navigator.serviceWorker.ready;
 const encoded=config.vapid_public_key.replace(/-/g,'+').replace(/_/g,'/');const bytes=Uint8Array.from(atob(encoded+'='.repeat((4-encoded.length%4)%4)),c=>c.charCodeAt(0));
 const subscription=await registration.pushManager.getSubscription()||await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:bytes});
 await api('/notifications/targets','POST',{label:'Push — '+new Date().toLocaleDateString('pl-PL'),channel:'webpush',subscription:subscription.toJSON()});await saved('Powiadomienia na tym urządzeniu włączone. Wyślij test.');
 }
 async function render(){
 [config,targets,locations]=await Promise.all([api('/notifications/config'),api('/notifications/targets'),api('/locations')]);const deliveries=await api('/notifications/deliveries');
 $('#page-body').innerHTML=`<div class="note">Dodaj odbiorcę i wyślij test. Wysłanie testu potwierdza kontakt z usługą; sprawdź też, czy wiadomość dotarła na telefon. Powiadomienia mogą ujawniać nazwę klienta i lokalizacji na ekranie blokady.</div><div class="toolbar">${button('Włącz push na tym urządzeniu','notify-push','','primary')}${button('Dodaj e-mail / Telegram','notify-add')}</div><div class="report-summary">${Object.entries(channels).map(([k,v])=>badge(config.channels[k]?'online':'unknown',v+': '+(config.channels[k]?'Skonfigurowany':'Brak konfiguracji'))).join('')}</div>${config.public_base_url?'': '<p class="note warn">Administrator musi ustawić adres HTTPS centrali, aby odnośniki w alertach prowadziły do panelu.</p>'}<div class="section-title"><h2>Twoi odbiorcy</h2></div><div class="card-list">${targets.length?targets.map(t=>`<article class="row-card"><div><h3>${esc(t.label)}</h3><p>${esc(channels[t.channel])} · ${t.location_ids?.length?'Wybrane lokalizacje':'Wszystkie lokalizacje'}</p></div><div class="actions">${badge(t.enabled?'online':'unknown',t.enabled?'Włączony':'Wyłączony')}${t.enabled?button('Wyślij test','notify-test',t.id)+button('Wyłącz','notify-disable',t.id,'quiet'):''}</div></article>`).join(''):empty('Nie masz jeszcze odbiorców','Dodaj adres lub włącz push na tym telefonie.')}</div><div class="section-title"><h2>Ostatnie 100 wysyłek</h2></div>${deliveries.length?table(['Utworzono','Odbiorca','Stan','Próby','Błąd','Działania'],deliveries.map(d=>[esc(fmt(d.created_at)),esc(targets.find(t=>t.id===d.target_id)?.label||'—'),esc(status[d.status]||d.status),d.attempts,esc(d.error_code||'—'),button('Historia','notify-history',d.id)+(['dead','retry'].includes(d.status)?button('Ponów','notify-retry',d.id)+button('Anuluj','notify-cancel',d.id):'')])):empty('Brak wysyłek','Tutaj sprawdzisz błędy i kolejne próby doręczenia.')}<p class="subtle">Na telefonie możesz dodać panel do ekranu głównego z menu przeglądarki. Na iPhonie push wymaga uruchomienia aplikacji z ekranu głównego.</p>`;
 }
 async function action(name,id){
 if(name==='notify-add')return add();if(name==='notify-push')return push();
 if(name==='notify-test'){await api(`/notifications/targets/${id}/test`,'POST');return saved('Test dodany do kolejki wysyłki.');}
 if(name==='notify-disable'){await api(`/notifications/targets/${id}`,'DELETE');return saved('Odbiorca wyłączony');}
 if(name==='notify-retry'){await api(`/notifications/deliveries/${id}/retry`,'POST');return saved('Zaplanowano ponowienie');}
 if(name==='notify-cancel'){await api(`/notifications/deliveries/${id}/cancel`,'POST');return saved('Wysyłka anulowana; historia prób zachowana.');}
 if(name==='notify-history'){const rows=await api(`/notifications/deliveries/${id}/attempts`);sdk.modal('Historia prób',rows.length?table(['Próba','Początek','Koniec','Stan','Kod'],rows.map(r=>[r.number,esc(fmt(r.started_at)),esc(fmt(r.finished_at)),esc(status[r.status]||r.status),esc(r.error_code||'—')])):empty('Brak prób','Wysyłka oczekuje na wykonanie.'));}
 }
 sdk.page({id:'notifications',group:'System',title:'Powiadomienia',order:60,description:'Kanały alarmowe i kontrola doręczeń.',render,action});
}
