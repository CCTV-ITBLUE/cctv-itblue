// Strona lokalizacji z zakładkami.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
const {advice, cameraFaults, cameraProfiles, place, previewMessages, state}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const agoText=(...a)=>W.agoText(...a),
    byId=(...a)=>W.byId(...a),
    cameraInterval=(...a)=>W.cameraInterval(...a),
    countdown=(...a)=>W.countdown(...a),
    elapsedText=(...a)=>W.elapsedText(...a),
    fold=(...a)=>W.fold(...a),
    liveCameras=(...a)=>W.liveCameras(...a),
    locationConnection=(...a)=>W.locationConnection(...a),
    locationHealth=(...a)=>W.locationHealth(...a),
    locationName=(...a)=>W.locationName(...a),
    nowCard=(...a)=>W.nowCard(...a),
    orgName=(...a)=>W.orgName(...a),
    plural=(...a)=>W.plural(...a),
    probeAt=(...a)=>W.probeAt(...a),
    probeMenu=(...a)=>W.probeMenu(...a),
    probeOnline=(...a)=>W.probeOnline(...a),
    probeState=(...a)=>W.probeState(...a),
    probeSummary=(...a)=>W.probeSummary(...a),
    recorderCard=(...a)=>W.recorderCard(...a),
    recordingLine=(...a)=>W.recordingLine(...a),
    stateMark=(...a)=>W.stateMark(...a);
const recorderTitle=r=>/^rejestrator/i.test(r.name)?r.name:'Rejestrator '+r.name;
function placeTabs(id){
    const cameras=state.devices.filter(d=>d.location_id===id),recorders=state.recorders.filter(r=>r.location_id===id);
    return [['kamery','Kamery',cameras.length],['sonda','Sonda',0],recorders.length?['rejestrator',recorders.length>1?'Rejestratory':'Rejestrator',recorders.length]:null,
        sdk.hasPage('reports')||sdk.hasPage('incidents')?['historia','Historia i SLA',0]:null,sdk.isAdmin()?['testy','Testy',0]:null,sdk.isAdmin()?['ustawienia','Ustawienia',0]:null].filter(Boolean);
}
function locationPage(){
    const loc=byId('locations',place.id);
    if(!loc)return empty('Nie ma takiej lokalizacji','Mogła zostać zarchiwizowana albo nie masz do niej dostępu.','Wszystkie lokalizacje','place-back');
    const cameras=state.devices.filter(d=>d.location_id===loc.id);
    const health=locationHealth(loc,probeAt(loc.id),cameras);
    const tabs=placeTabs(loc.id);
    if(!tabs.some(([id])=>id===place.tab))place.tab='kamery';
    sdk.heading?.(loc.name,[orgName(loc.organization_id),loc.address].filter(Boolean).join(' · '));
    // Etap 7: alarmy tej lokalizacji jak na ekranie Teraz (w zwartych wierszach, bo niżej są kafle kamer), każdy z przyciskiem Przyjmuję.
    const open=placeAlarms(loc.id).sort(W.alarmOrder);
    // Powód stanu lokalizacji jest tu zawsze widoczny (np. sonda bez dostępu przy otwartym alarmie kamery).
    // Przyjmowanie całej lokalizacji tylko bez kart alarmów; podgląd wszystkich kamer jest w zakładce Kamery.
    const problem=health.level==='fault'||health.level==='warning';
    const grid=place.tab!=='kamery'&&liveCameras(loc.id).length>1;
    const card=(open.length?`<section class="now-alarms" aria-label="Alarmy">${open.map(i=>W.alarmCard(i,Infinity,loc.id)).join('')}</section>`:'')
        +(problem?`<div class="now-list place-problem">${nowCard(health,true,{ack:!open.length,grid})}</div>`
        :open.length?'':`<section class="place-state ${health.level}"><h2><span class="hidden-title">Stan lokalizacji: </span>${stateMark(health.level)}</h2><p>${esc(health.reason||(health.total?`Działa ${health.working} z ${plural(health.total,'kamery','kamer','kamer')}`:''))}</p>
            ${grid?`<div class="actions">${button('Podgląd wszystkich kamer','live-grid',loc.id)}</div>`:''}</section>`);
    const tabList=`<nav class="place-tabs" aria-label="Części lokalizacji">${tabs.map(([id,label,count])=>
        `<button type="button" class="place-tab" aria-current="${place.tab===id?'page':'false'}" data-action="place-tab" data-id="${id}">${esc(label)}${count?` <span class="place-count">${count}</span>`:''}</button>`).join('')}</nav>`;
    const title=tabs.find(([id])=>id===place.tab)[1];
    const panel={kamery:placeCameras,sonda:placeProbe,rejestrator:placeRecorders,historia:placeHistory,testy:W.placeTests,ustawienia:placeSettings}[place.tab](loc);
    return `${card}${tabList}<section id="place-panel" aria-labelledby="place-panel-title"><h2 id="place-panel-title" class="hidden-title">${esc(title)}</h2>${panel}</section>`;
}
function cameraWord(d){
    if(!d.is_active)return ['setup','Wyłączona'];
    if(d.auth_suspended_at)return ['warning','Testy wstrzymane'];
    if(d.stale)return ['warning',d.last_tested_at?'Brak świeżych danych':'Czeka na test'];
    if(cameraFaults[d.status])return ['fault',cameraFaults[d.status][0].toUpperCase()+cameraFaults[d.status].slice(1)];
    return d.status==='online'?['ok','Działa']:['warning','Nieustalony'];
}
function placeAlarms(id){
    return (state.openIncidents||[]).filter(i=>(i.location_ids||[i.location_id]).includes(id));
}
// Stan kamery na kaflu: otwarty alarm obrazu lub połączenia ma pierwszeństwo przed ostatnim testem.
function tileWord(d){
    const alarm=placeAlarms(d.location_id).filter(i=>i.device_id===d.id&&!i.drill)
        .sort((a,b)=>(a.severity==='warning')-(b.severity==='warning'))[0];
    if(alarm&&d.is_active)return [alarm.severity==='warning'?'warning':'fault',W.alarmNames[alarm.cause]||'Alarm'];
    return cameraWord(d);
}
const watchWords={off:'bez testów obrazu',patrol:'obraz co wybrany czas',guard:'obraz bez przerwy'};
function placeCameras(loc){
    const order={fault:0,warning:1,setup:3,ok:2};
    const all=state.devices.filter(d=>d.location_id===loc.id).map(d=>[tileWord(d),d])
        .sort((a,b)=>order[a[0][0]]-order[b[0][0]]||a[1].name.localeCompare(b[1].name,'pl',{numeric:true}));
    if(!all.length)return empty('Brak kamer','Dodaj kamerę albo zaimportuj ją z rejestratora.',sdk.isAdmin()?'Dodaj kamerę':'',sdk.isAdmin()?'new-device':'');
    const trouble=all.filter(([[level]])=>level==='fault'||level==='warning');
    if(!trouble.length)place.problems=false;  // nowy problem później nie zawęża listy sam
    const only=place.problems&&trouble.length;
    const shown=only?trouble:all;
    const pick=(on,label,id)=>`<button type="button" class="place-filter" aria-pressed="${on}" data-action="place-filter" data-id="${id}">${esc(label)}</button>`;
    const filters=trouble.length&&trouble.length<all.length?`<div class="place-filters" role="group" aria-label="Pokaż kamery">${pick(!only,`Wszystkie (${all.length})`,'')}${pick(!!only,`Z problemem (${trouble.length})`,'1')}</div>`:'';
    const many=liveCameras(loc.id).length>1?button('Podgląd wszystkich kamer','live-grid',loc.id):'';
    return `<div class="place-tools">${filters}<div class="actions">${many}${sdk.isAdmin()?button('+ Dodaj kamerę','new-device','','secondary'):''}</div></div>
        <div class="cam-grid">${shown.map(([word,d])=>placeCamera(d,word)).join('')}</div>`;
}
function placeCamera(d,[level,word]){
    const profile=cameraProfiles.find(p=>p.id===d.camera_profile)?.name||'RTSP';
    const port=d.camera_profile==='onvif'?d.onvif_port:d.rtsp_port;
    const advice=level==='fault'||level==='warning'?(d.auth_suspended_at?'Testy wstrzymane po błędnym logowaniu. Popraw hasło i odblokuj.'
        :d.stale?'Czekamy na aktualny pomiar z sondy.':previewMessages[d.status]&&d.status!=='online'?previewMessages[d.status]:''):'';
    const interval=cameraInterval(d);
    const live=d.is_active&&!d.auth_suspended_at;
    const blind=level==='fault';
    const meta=[d.is_active?watchWords[d.image_mode]||'':'wyłączona',d.last_tested_at?'test '+agoText(d.last_tested_at):'bez pomiaru'].filter(Boolean).join(' · ');
    const details=`<div class="facts"><p><span>Adres</span>${esc(d.ip_address)}:${esc(port)}</p><p><span>Sposób połączenia</span>${esc(profile)}</p>
        <p><span>Ostatni test</span>${esc(fmt(d.last_tested_at))}</p><p><span>Sprawdzanie obrazu</span>${esc(W.imageModes[d.image_mode]||'—')}</p>${d.is_active?`<p><span>Kolejny test</span>${countdown(d.last_tested_at,interval)}</p>`:''}</div>${recordingLine(d)}
        <div class="actions">${button('Historia pomiarów','history',d.id)}${sdk.isAdmin()?button('Edytuj','edit-device',d.id,'quiet'):''}</div>
        ${sdk.isAdmin()?`<div class="actions place-risky">${button('Usuń kamerę','remove-device',d.id,'danger')}</div>`:''}`;
    return `<article class="cam-tile ${level}">
        <div class="cam-media" ${live?W.thumbMedia(d.id,d.location_id):''}>${live?W.thumbImage(d.id):''}${blind?W.blindIcon:W.cameraIcon}${live?`<div class="cam-media-actions"><button type="button" class="secondary" data-action="live" data-id="${esc(d.id)}">Podgląd</button>${W.thumbSupported(d.location_id)?`<button type="button" class="quiet" data-action="thumb-again" data-id="${esc(d.id)}" aria-label="Odśwież obraz: ${esc(d.name)}">Odśwież obraz</button>`:''}</div>`:''}</div>
        <div class="cam-body"><div class="cam-head"><h3>${esc(d.name)}</h3><span class="now-pill ${level}">${esc(word)}</span></div>
        <p class="cam-meta">${esc(meta)}</p>
        ${advice?`<p class="advice">${esc(advice)}</p>`:''}
        <div class="actions">${d.is_active?button('Testuj','test-device',d.id):''}${button('Obraz','picture',d.id)}${sdk.isAdmin()&&d.auth_suspended_at?button('Odblokuj','unfreeze',d.id,'primary'):''}</div>
        ${fold('cam:'+d.id,'Szczegóły',details)}</div></article>`;
}
function placeProbe(loc){
    const p=probeAt(loc.id);
    if(!p)return `<p class="note">${sdk.isAdmin()?'Ta lokalizacja nie ma sondy. Dodaj ją w Ustawienia → Sondy albo przypisz istniejącą sondę do tej lokalizacji.':'Ta lokalizacja nie ma jeszcze sondy.'}</p>`;
    if(!sdk.isAdmin())return locationConnection(loc.id);
    const drained=p.drained_at&&Date.now()-Date.parse(p.drained_at)<180000;
    const summary=probeSummary(p);
    return `<section class="place-probe"><h2>${esc(p.name)} <span class="badge ${summary.level}">${esc(summary.word)}</span></h2>
        <p class="probe-summary">${summary.text}</p>${p.location_id===loc.id?'':`<p class="muted">Sonda stoi w: ${esc(locationName(p.location_id))}</p>`}
        ${probeOnline(p)?`<div class="actions">${button('Testuj teraz','run-tests',p.id,'primary')}${button('Ekran sondy','place-probe-screen',p.id)}${button('Karta sondy','probe-go',p.id)}</div>`:`<div class="actions">${button('Karta sondy','probe-go',p.id)}</div>`}
        ${probeState(p)}${probeMenu(p,drained)}</section>`;
}
function placeRecorders(loc){
    return `<div class="device-grid">${state.recorders.filter(r=>r.location_id===loc.id).map(recorderCard).join('')}</div>`;
}
function placeHistory(loc){
    const h=place.history?.id===loc.id?place.history:null;
    if(!h)return '<p class="muted">Wczytywanie…</p>';
    const sla=h.sla,measured=(sla?.devices||[]).filter(d=>d.uptime_percent!=null);
    const mean=measured.length?measured.reduce((n,d)=>n+d.uptime_percent,0)/measured.length:null;
    const below=measured.filter(d=>d.meets_target===false);
    const slaBox=sla?`<section class="place-sla"><h2>SLA za ostatnie 30 dni</h2>
        <div class="stats"><div class="stat"><div class="stat-top">Średnia dostępność</div><div class="stat-number">${mean==null?'—':pct(mean)}</div><div class="stat-foot">cel ${pct(sla.sla_target)}</div></div>
        <div class="stat"><div class="stat-top">Poniżej celu</div><div class="stat-number">${below.length}</div><div class="stat-foot">z ${plural(measured.length,'kamery','kamer','kamer')}</div></div></div>
        ${below.length?`<p>Poniżej celu: ${esc(below.slice(0,5).map(d=>d.device||d.name).join(', '))}${below.length>5?' i '+(below.length-5)+' więcej':''}</p>`:''}
        ${sdk.hasPage('reports')?`<div class="actions">${button('Pełny raport','place-report',loc.id)}</div>`:''}</section>`
        :h.slaError?`<p class="note warn">Nie udało się policzyć SLA: ${esc(h.slaError)}</p>`:'';
    const state_=i=>i.closed_at?'Zamknięty':i.acknowledged_at?'Przyjęty':'Otwarty';
    const rows=h.incidents||[];
    const list=sdk.hasPage('incidents')?`<section><h2>Incydenty</h2>${h.incidentsError?`<p class="note warn">Nie udało się wczytać incydentów: ${esc(h.incidentsError)}</p>`:rows.length?table(['Otwarto','Co','Stan','Trwał'],rows.map(i=>[esc(fmt(i.opened_at)),esc(i.subject),
        i.closed_at?state_(i):badge(i.acknowledged_at?'unknown':'offline',state_(i)),esc(elapsedText(Math.round(((i.closed_at?Date.parse(i.closed_at):Date.now())-Date.parse(i.opened_at))/1000)))]))
        :'<p>W tej lokalizacji nie było incydentów.</p>'}<p class="now-links"><button type="button" class="quiet" data-nav="incidents">Wszystkie incydenty →</button></p></section>`:'';
    return slaBox+list;
}
function placeSettings(loc){
    const fact=(label,value)=>`<p><span>${label}</span>${esc(value??'—')}</p>`;
    return `<section class="place-settings"><div class="facts">${fact('Klient',orgName(loc.organization_id))}${fact('Adres',loc.address||'—')}
        ${fact('Odstęp testów kamer',loc.scan_interval_s?loc.scan_interval_s+' s':'—')}${fact('Strefa czasowa',loc.timezone_name||loc.timezone)}</div>
        <div class="actions">${button('Edytuj lokalizację','edit-location',loc.id)}${button('Serwis','location-maintenance',loc.id)}${button('Alarmy','location-alarm-settings',loc.id)}
        ${button('+ Dodaj kamerę lub rejestrator','new-device')}</div>
        <div class="place-drill"><h3>Sprawdzenie powiadomień</h3><p class="muted">Próbny alarm dostaną wszyscy, którzy dostają awarie tej lokalizacji. Wiadomość zaczyna się od „PRÓBA ALARMU”. Trwa 10 minut (przyjęcie nie przerywa wysyłki do pozostałych) i nie liczy się do SLA.</p>${button('Wyślij próbny alarm','location-drill',loc.id)}</div>
        ${fold('place-more:'+loc.id,'Więcej',`<p class="muted">Archiwizacja kończy monitoring tej lokalizacji. Historia zostaje.</p><div class="actions place-risky">${button('Archiwizuj lokalizację','archive-location',loc.id,'danger')}</div>`)}</section>`;
}
async function loadPlaceHistory(id){
    const old=place.history?.id===id?place.history:null;
    const fresh=old&&old.sla&&Date.now()-old.at<300000;  // SLA liczy się z całego miesiąca; wystarczy co 5 minut, błąd ponawiamy.
    const day=d=>new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,10);
    const end=new Date(),start=new Date(Date.now()-29*86400000);
    const [incidents,sla]=await Promise.all([
        // Own incidents of the place (?location_id), plus the newest ones of a probe serving it from another place.
        sdk.hasPage('incidents')?Promise.all([api(`/incidents?location_id=${encodeURIComponent(id)}&limit=30`),api('/incidents?limit=300')])
            .then(([own,all])=>[...new Map([...own,...all.filter(i=>(i.location_ids||[i.location_id]).includes(id))].map(i=>[i.id,i])).values()]
                .sort((a,b)=>(!b.closed_at)-(!a.closed_at)||b.opened_at.localeCompare(a.opened_at)).slice(0,30))  // jak centrala: otwarte, potem od najnowszych
            .catch(e=>({error:e.message})):[],
        fresh?Promise.resolve(old.sla):sdk.hasPage('reports')?api(`/reports?location_id=${encodeURIComponent(id)}&start=${day(start)}&end=${day(end)}`).catch(e=>({error:e.message})):null]);
    place.history={id,at:fresh?old.at:Date.now(),incidents:incidents?.error?null:incidents,incidentsError:incidents?.error||'',sla:sla?.error?null:sla,slaError:sla?.error||''};
}
Object.assign(W,{cameraWord, placeAlarms, tileWord, loadPlaceHistory, locationPage, placeCamera, placeCameras, placeHistory, placeProbe, placeRecorders, placeSettings, placeTabs, recorderTitle});
}
