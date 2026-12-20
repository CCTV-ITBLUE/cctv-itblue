// Stan lokalizacji i ekran Teraz.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
const {S, cameraFaults, nowOpen, nowPage, overviewLevels, probeIssueText, state}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const elapsedText=(...a)=>W.elapsedText(...a),
    liveCameras=(...a)=>W.liveCameras(...a),
    orgName=(...a)=>W.orgName(...a),
    probeAt=(...a)=>W.probeAt(...a),
    recorderTitle=(...a)=>W.recorderTitle(...a),
    recordingAnswer=(...a)=>W.recordingAnswer(...a),
    secondsAgo=(...a)=>W.secondsAgo(...a);
function plural(n,one,few,many){
    const tens=n%100,unit=n%10;
    return n+' '+(n===1?one:unit>=2&&unit<=4&&(tens<12||tens>14)?few:many);
}
function nameList(items){
    return items.slice(0,2).map(d=>d.name).join(', ')+(items.length>2?` i ${items.length-2} więcej`:'');
}
function locationHealth(location,probe,cameras){
    const active=cameras.filter(d=>d.is_active);
    const working=active.filter(d=>d.status==='online'&&!d.stale&&!d.auth_suspended_at).length;
    const result=(level,reason)=>({location,level,reason,working,total:active.length});
    if(!probe)return result(active.length?'fault':'setup',active.length?'Brak sondy, kamery nie są testowane':'Dodaj sondę');
    if(probe.token_revoked)return result('fault','Sonda straciła dostęp do centrali');
    if(probe.status==='conflict')return result('fault','Konflikt tożsamości sondy');
    if(probe.status!=='online')return probe.last_seen_at
        ?result('fault','Sonda bez łączności od '+elapsedText(secondsAgo(probe.last_seen_at)))
        :result('setup','Sonda jeszcze się nie połączyła');
    if(probe.draining_at)return result('warning','Monitoring wstrzymany');
    if(!probe.activated_at)return result('setup','Uruchom monitoring');
    if(!active.length)return result('setup',cameras.length?'Wszystkie kamery są wyłączone':'Dodaj kamery');
    const broken=active.filter(d=>!d.stale&&!d.auth_suspended_at&&cameraFaults[d.status]);
    if(broken.length===1)return result('fault',broken[0].name+': '+cameraFaults[broken[0].status]);
    if(broken.length)return result('fault',plural(broken.length,'kamera','kamery','kamer')+' z awarią: '+nameList(broken));
    const problems=state.recorders.filter(r=>r.location_id===location.id).flatMap(r=>r.problems.map(x=>({...x,recorder:recorderTitle(r)})));
    const urgent=problems.find(x=>x.severity==='critical');
    if(urgent)return result('fault',`${urgent.recorder}: ${urgent.title}. ${urgent.text}`);
    const suspended=active.filter(d=>d.auth_suspended_at);
    if(suspended.length)return result('warning','Testy wstrzymane po błędnym haśle: '+nameList(suspended));
    const fresh=active.filter(d=>!d.last_tested_at);
    const stale=active.filter(d=>d.stale&&d.last_tested_at);
    if(stale.length)return result('warning','Brak świeżych pomiarów: '+nameList(stale));
    if(fresh.length)return result('warning','Czeka na pierwszy test: '+nameList(fresh));
    // The same rule as the central's alarm "Problem działania sondy" (app/kernel/probe_health.py).
    const issue=(probe.health_issues||[])[0];
    if(issue)return result('warning',(/^sonda(\s|$)/i.test(probe.name)?'':'Sonda ')+probe.name+': '+(probeIssueText[issue]||'problem działania'));
    if(working<active.length)return result('warning','Część kamer nie ma diagnozy');
    if(problems.length)return result('warning',`${problems[0].recorder}: ${problems[0].title}. ${problems[0].text}`);
    const blind=state.recorders.find(r=>r.location_id===location.id&&(r.status!=='online'||recordingAnswer(r)[0]==='unknown'&&!(r.channels.length&&r.channels.every(x=>x.state==='unwatched'))));
    if(blind)return result('warning',`${recorderTitle(blind)}: nie wiadomo, czy nagrywa`);
    return result('ok','');
}
function overviewHealth(){
    const cameras=Map.groupBy?Map.groupBy(state.devices,d=>d.location_id):state.devices.reduce((m,d)=>m.set(d.location_id,[...(m.get(d.location_id)||[]),d]),new Map());
    const order=new Map(overviewLevels.map((level,i)=>[level.id,i]));
    return state.locations.map(l=>locationHealth(l,probeAt(l.id),cameras.get(l.id)||[]))
        .sort((a,b)=>order.get(a.level)-order.get(b.level)||a.location.name.localeCompare(b.location.name,'pl',{numeric:true}));
}
function overviewRow(item){
    const level=overviewLevels.find(x=>x.id===item.level);
    return `<button type="button" class="overview-row" data-action="location-open" data-id="${esc(item.location.id)}">
        <span class="overview-state">${stateMark(item.level)}</span>
        <span class="overview-name"><strong>${esc(item.location.name)}</strong><small>${esc(orgName(item.location.organization_id))}</small></span>
        <span class="overview-reason">${esc(item.reason)}</span>
        <span class="overview-cameras">${item.total?`${item.working} / ${item.total} kamer`:'Brak kamer'}</span></button>`;
}
// Etap 7: krótkie nazwy przyczyn i rada w zwykłych słowach. Reszta przyczyn bierze opis z centrali.
const alarmNames={image_covered:'Zakrycie kamery',image_moved:'Kamera obrócona',image_frozen:'Obraz zamrożony',image_blurry:'Obraz rozmazany',
    device_offline:'Kamera nie odpowiada',stream_error:'Brak obrazu',auth_error:'Błędne hasło',unknown:'Brak diagnozy',data_stale:'Brak pomiarów',
    probe_offline:'Sonda bez łączności',probe_conflict:'Konflikt sondy',probe_never_seen:'Sonda nie ruszyła',probe_health:'Problem sondy',drill:'Próbny alarm'};
const alarmAdvice={
    image_covered:'Ktoś mógł zasłonić, zamalować albo oślepić kamerę. Zobacz obraz na żywo i sprawdź miejsce przy kamerze.',
    image_moved:'Kamera patrzy gdzie indziej niż zwykle. Jeśli przestawiono ją celowo, w karcie kamery ustaw pilnowanie obrazu od nowa.',
    image_frozen:'Kamera wysyła ciągle tę samą klatkę. Zwykle pomaga ponowne uruchomienie kamery.',
    image_blurry:'Obraz jest mniej ostry niż zwykle. Sprawdź, czy obiektyw nie jest brudny, zaparowany albo zasłonięty pajęczyną.',
    device_offline:'Sprawdź zasilanie kamery i jej kabel sieciowy.',
    stream_error:'Kamera odpowiada, ale nie wysyła obrazu. Uruchom ją ponownie albo sprawdź ustawienia strumienia.',
    auth_error:'Kamera odrzuca hasło. Sprawdź dane logowania i odblokuj testy w karcie kamery.'};
// Pierwsze alarmy w dużych kartach z miejscem na obraz, kolejne w zwartych wierszach.
const bigAlarms=3;
const cameraIcon='<svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3Z"/></svg>';
const blindIcon='<svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3l18 18"/><path d="M10.6 6H14a2 2 0 0 1 2 2v3.4l5-3.4v10"/><path d="M16 16v0a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2"/></svg>';
const probeIcon='<svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12h4l3-7 6 14 3-7h4"/></svg>';
function clock(iso){
    const at=new Date(iso),today=new Date().toDateString()===at.toDateString();
    return today?at.toLocaleTimeString('pl-PL',{hour:'2-digit',minute:'2-digit'}):fmt(iso);
}
function alarmOrder(a,b){
    // Najpierw te, których nikt nie przyjął, potem najstarsze.
    return (!!a.acknowledged_at-!!b.acknowledged_at)||String(a.opened_at).localeCompare(String(b.opened_at));
}
function alarmCard(i,index,here=null){
    const compact=index>=bigAlarms;
    const device=i.device_id?state.devices.find(d=>d.id===i.device_id):null;
    const live=device&&device.is_active&&!device.auth_suspended_at;
    const slow=i.severity==='warning'||i.drill;
    const picture=String(i.cause).startsWith('image_')||['device_offline','stream_error'].includes(i.cause);
    const symbol=picture?blindIcon:String(i.cause).startsWith('probe')?probeIcon:cameraIcon;
    // Alarm całej lokalizacji (sonda nie widzi żadnej kamery) nie ma kamery: wtedy opis z centrali.
    const site=!i.device_id&&!i.recorder_id&&i.cause==='device_offline';
    const name=site?'Kamery nie odpowiadają':alarmNames[i.cause]||(i.recorder_id?'Rejestrator':'Alarm');
    const text=(site?'':alarmAdvice[i.cause])||i.description||'';
    const tab=i.recorder_id?'rejestrator':String(i.cause).startsWith('probe')?'sonda':'kamery';
    const go=device?'Zobacz kamery':i.recorder_id?'Zobacz rejestrator':tab==='sonda'?'Zobacz sondę':'Zobacz lokalizację';
    const since=secondsAgo(i.opened_at);
    const meta=[i.location,i.organization,'od '+clock(i.opened_at)+(since<86400?', czyli '+elapsedText(since):'')].filter(Boolean).join(' · ');
    const taken=i.acknowledged_at
        ?`<span class="now-taken"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M5 12l5 5 9-10"/></svg>Przyjął ${esc(i.acknowledged_by||'operator')} o ${esc(clock(i.acknowledged_at))}</span>`
        :`<button type="button" class="primary now-take" data-action="now-take" data-id="${esc(i.id)}">Przyjmuję, zajmę się tym</button>`;
    const watch=live?`<button type="button" class="secondary" data-action="live" data-id="${esc(device.id)}">Obraz na żywo</button>`:'';
    return `<article class="now-alarm ${slow?'warning':'fault'}${i.acknowledged_at?' taken':''}${compact?' compact':''}">
        ${compact?'':`<div class="now-media" ${live?W.thumbMedia(device.id,device.location_id):''}>${live?W.thumbImage(device.id):''}${symbol}${watch}</div>`}
        <div class="now-alarm-body">
            <span class="now-chip">${esc(name)}</span>
            <h3>${esc(i.subject||i.device||i.location||'Alarm')}</h3>
            <p class="now-meta">${esc(meta)}</p>
            ${text&&!compact?`<p class="now-advice">${esc(text)}</p>`:''}
            <div class="now-actions">${taken}${compact?watch:''}
                ${i.location_id&&!(here===i.location_id&&tab==='kamery')?button(go,'place-open',i.location_id+'/'+tab):''}
                ${sdk.hasPage('incidents')?button('Szczegóły','incident-open',i.id,'quiet'):''}
                ${i.acknowledged_at?'':'<span class="now-nobody">Nikt jeszcze nie przyjął</span>'}</div>
        </div></article>`;
}
function cameraBar(location,alarmed){
    const cameras=state.devices.filter(d=>d.location_id===location.id&&d.is_active);
    if(!cameras.length)return '';
    const level=d=>alarmed.get(d.id)||W.cameraWord(d)[0];
    const order={fault:0,warning:1,ok:2,setup:3};
    return `<span class="now-bar" aria-hidden="true">${cameras.map(level).sort((a,b)=>order[a]-order[b]).map(l=>`<i class="${l}"></i>`).join('')}</span>`;
}
function placeCard(item,open,alarmed){
    const here=open.filter(i=>!i.drill&&(i.location_ids||[i.location_id]).includes(item.location.id));
    const alarms=here.length;
    // Awaria lokalizacji bez alarmu (np. sonda bez dostępu) wygrywa z przyjętym ostrzeżeniem.
    const level=alarms&&here.some(i=>i.severity!=='warning')||item.level==='fault'?'fault':alarms?'warning':item.level;
    const word=alarms&&!(item.level==='fault'&&!here.some(i=>i.severity!=='warning'))?plural(alarms,'alarm','alarmy','alarmów'):{fault:'Awaria',warning:'Do sprawdzenia',ok:'Działa',setup:'Do ustawienia'}[item.level];
    const line=item.total?`${plural(item.total,'kamera','kamery','kamer')} · działa ${item.working}`:'Brak kamer';
    return `<button type="button" class="now-place ${level}" data-action="location-open" data-id="${esc(item.location.id)}">
        <span class="now-place-head"><span><strong>${esc(item.location.name)}</strong><small>${esc(orgName(item.location.organization_id))}</small></span><span class="now-pill ${level}">${esc(word)}</span></span>
        ${cameraBar(item.location,alarmed)}
        <span class="now-place-line">${esc(item.reason||line)}${item.reason&&item.total?` · ${esc(line)}`:''}</span></button>`;
}
function dashboard(){
    if(!state.organizations.length)return `<section class="welcome"><p class="eyebrow">ZACZNIJ TUTAJ</p><h2>Twoja pierwsza instalacja</h2><p>Dodaj klienta i lokalizację. Następnie połącz sondę i wpisz dane kamer. Pierwsze wyniki pojawią się automatycznie po uruchomieniu testów.</p>${button('Dodaj pierwszego klienta','new-organization','','primary')}<div class="steps"><div class="step"><b><span class="step-number">01</span>Klient</b>Dane firmy</div><div class="step"><b><span class="step-number">02</span>Lokalizacja</b>Obiekt i harmonogram</div><div class="step"><b><span class="step-number">03</span>Sonda</b>Połączenie z centralą</div><div class="step"><b><span class="step-number">04</span>Kamery</b>Adresy i profile połączenia</div></div></section>`;
    if(!state.locations.length)return empty('Tu pojawią się Twoje obiekty','Każda lokalizacja ma własną sondę i harmonogram testów.','Dodaj lokalizację','new-location');
    // Etap 7: najpierw alarmy (każdy osobno, z przyciskiem Przyjmuję), potem reszta do sprawdzenia, na końcu wszystkie miejsca.
    const health=overviewHealth();
    const open=[...(state.openIncidents||[])].sort(alarmOrder);
    const waiting=open.filter(i=>!i.acknowledged_at).length;
    const real=open.filter(i=>!i.drill);
    const alarmed=new Map(real.filter(i=>i.device_id).map(i=>[i.device_id,i.severity==='warning'?'warning':'fault']));
    // Lokalizacja znika z „Do sprawdzenia” tylko wtedy, gdy jej problem ma już alarm tej samej wagi:
    // awaria bez alarmu krytycznego (np. sonda bez dostępu przy przyjętym ostrzeżeniu) zostaje na liście.
    const critical=new Set(real.filter(i=>i.severity!=='warning').flatMap(i=>i.location_ids||[i.location_id]));
    const any=new Set(real.flatMap(i=>i.location_ids||[i.location_id]));
    const problems=health.filter(x=>(x.level==='fault'||x.level==='warning')&&!(x.level==='fault'?critical:any).has(x.location.id));
    const rest=S.nowAll?problems:problems.slice(0,nowPage);
    const total=health.reduce((n,x)=>n+x.total,0),working=health.reduce((n,x)=>n+x.working,0);
    const ok=health.filter(x=>x.level==='ok').length;
    const title=waiting?(waiting===1?'Jeden alarm czeka na Ciebie':plural(waiting,'alarm czeka','alarmy czekają','alarmów czeka')+' na Ciebie')
        :problems.some(x=>x.level==='fault')?plural(problems.filter(x=>x.level==='fault').length,'lokalizacja ma awarię','lokalizacje mają awarię','lokalizacji ma awarię')
        :open.length?(open.length===1?'Alarm jest w obsłudze':plural(open.length,'alarm','alarmy','alarmów')+' w obsłudze')
        :problems.length?'Wszystko działa, '+plural(problems.length,'rzecz','rzeczy','rzeczy')+' do sprawdzenia'
        :ok?'Wszystko działa':'Dokończ konfigurację';
    const color=waiting||problems.some(x=>x.level==='fault')?'red':open.length||problems.length?'yellow':ok?'calm':'blue';
    const shown=S.nowAll?open:open.slice(0,nowPage);
    return `<section class="now-head ${color}"><h2>${esc(title)}</h2>
        <p><i aria-hidden="true"></i>Działa ${working} z ${plural(total,'kamery','kamer','kamer')} w ${plural(health.length,'lokalizacji','lokalizacjach','lokalizacjach')}</p></section>
        <div id="dashboard-top" class="now-widgets" role="region" aria-label="Ostrzeżenia"></div>
        ${shown.length?`<section class="now-alarms" aria-label="Alarmy">${shown.map((i,n)=>alarmCard(i,n)).join('')}</section>`:''}
        ${open.length>shown.length?`<button type="button" class="now-fold" data-action="now-all">+ ${open.length-shown.length} kolejnych · pokaż wszystkie</button>`:''}
        ${rest.length?`<section class="now-section" aria-labelledby="now-check"><h2 id="now-check">Do sprawdzenia</h2><div class="now-list">${rest.map(item=>nowCard(item)).join('')}</div>
            ${problems.length>rest.length?`<button type="button" class="now-fold" data-action="now-all">+ ${problems.length-rest.length} kolejnych · pokaż wszystkie</button>`:''}</section>`:''}
        <section class="now-section" aria-labelledby="now-places"><h2 id="now-places">Twoje lokalizacje</h2>
        <div class="now-places">${health.map(item=>placeCard(item,open,alarmed)).join('')}</div></section>
        <div id="dashboard-widgets" class="now-widgets" role="region" aria-label="Centrala"></div>
        ${sdk.hasPage('incidents')?`<p class="now-links"><button type="button" class="quiet" data-nav="incidents">Wszystkie incydenty i historia →</button></p>`:''}`;
}
function nowCard(item,here=false,{ack=true,grid=true}={}){
    here=here===true;
    const open=(state.openIncidents||[]).filter(i=>(i.location_ids||[i.location_id]).includes(item.location.id));
    const since=open.reduce((a,i)=>!a||i.opened_at<a?i.opened_at:a,'');
    const waiting=open.filter(i=>!i.acknowledged_at);
    const taken=open.find(i=>i.acknowledged_at)?.acknowledged_by;
    const who=!open.length?'':waiting.length?(item.level==='fault'?'nikt nie przyjął':''):'przyjął '+taken;
    const meta=[here?'':orgName(item.location.organization_id),since&&'od '+elapsedText(secondsAgo(since)),who].filter(Boolean).join(' · ');
    return `<article class="now-card ${item.level}"><div class="now-text"><h3>${stateMark(item.level)}${here?'':`<span>${esc(item.location.name)}</span>`}</h3>
        <p class="now-reason">${esc(item.reason)}</p><p class="now-meta">${esc(meta)}${item.total?` · ${item.working} z ${item.total} kamer działa`:''}</p></div>
        <div class="now-actions">${ack&&waiting.length?button('Przyjmuję','now-ack',item.location.id,'primary'):''}${here?(grid&&liveCameras(item.location.id).length>1?button('Podgląd wszystkich kamer','live-grid',item.location.id):''):button('Otwórz','location-open',item.location.id)}</div></article>`;
}
function stateMark(level,word){const meta=overviewLevels.find(x=>x.id===level);return `<span class="state-mark ${level}"><i aria-hidden="true"></i>${esc(word||meta.one)}</span>`;}
Object.assign(W,{alarmCard, alarmNames, alarmOrder, blindIcon, cameraIcon, dashboard, locationHealth, nameList, nowCard, overviewHealth, overviewRow, plural, stateMark});
}
