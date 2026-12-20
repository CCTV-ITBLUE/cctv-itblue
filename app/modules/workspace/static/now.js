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
function dashboard(){
    if(!state.organizations.length)return `<section class="welcome"><p class="eyebrow">ZACZNIJ TUTAJ</p><h2>Twoja pierwsza instalacja</h2><p>Dodaj klienta i lokalizację. Następnie połącz sondę i wpisz dane kamer. Pierwsze wyniki pojawią się automatycznie po uruchomieniu testów.</p>${button('Dodaj pierwszego klienta','new-organization','','primary')}<div class="steps"><div class="step"><b><span class="step-number">01</span>Klient</b>Dane firmy</div><div class="step"><b><span class="step-number">02</span>Lokalizacja</b>Obiekt i harmonogram</div><div class="step"><b><span class="step-number">03</span>Sonda</b>Połączenie z centralą</div><div class="step"><b><span class="step-number">04</span>Kamery</b>Adresy i profile połączenia</div></div></section>`;
    if(!state.locations.length)return empty('Tu pojawią się Twoje obiekty','Każda lokalizacja ma własną sondę i harmonogram testów.','Dodaj lokalizację','new-location');
    // Teraz (etap B): only what needs attention, faults first, then the rest folded to one line.
    const health=overviewHealth();
    const count=id=>health.filter(x=>x.level===id).length;
    const faults=count('fault'),warnings=count('warning');
    const total=health.reduce((n,x)=>n+x.total,0),working=health.reduce((n,x)=>n+x.working,0);
    const title=faults||warnings?[faults&&plural(faults,'lokalizacja ma awarię','lokalizacje mają awarię','lokalizacji ma awarię'),
        warnings&&plural(warnings,'lokalizacja wymaga','lokalizacje wymagają','lokalizacji wymaga')+' uwagi'].filter(Boolean).join(', ')
        :count('ok')?'Wszystko działa':'Dokończ konfigurację';
    const color=faults?'red':warnings?'yellow':count('ok')?'calm':'blue';
    const problems=health.filter(x=>x.level==='fault'||x.level==='warning');
    const shown=S.nowAll?problems:problems.slice(0,nowPage);
    const quiet=level=>{const items=health.filter(x=>x.level===level);if(!items.length)return '';const open=nowOpen.has(level);
        return `<button type="button" class="now-fold" data-action="now-fold" data-id="${level}" aria-expanded="${open}">${stateMark(level)} <span>${esc(plural(items.length,'lokalizacja','lokalizacje','lokalizacji'))} · ${open?'zwiń':'pokaż'}</span></button>`
            +(open?`<div class="overview-list">${items.map(overviewRow).join('')}</div>`:'');};
    return `<section class="overview-summary ${color}"><div><h2>${esc(title)}</h2>
        <p>Działa ${count('ok')} z ${plural(health.length,'lokalizacji','lokalizacji','lokalizacji')} · ${working} z ${plural(total,'kamery','kamer','kamer')}</p></div></section>
        <div id="dashboard-top" class="now-widgets" role="region" aria-label="Ostrzeżenia"></div>
        ${shown.length?`<div class="now-list">${shown.map(item=>nowCard(item)).join('')}</div>`:''}
        ${problems.length>shown.length?`<button type="button" class="now-fold" data-action="now-all">+ ${problems.length-shown.length} kolejnych · pokaż wszystkie</button>`:''}
        ${quiet('setup')}${quiet('ok')}
        <div id="dashboard-widgets" class="now-widgets" role="region" aria-label="Centrala"></div>
        ${sdk.hasPage('incidents')?`<p class="now-links"><button type="button" class="quiet" data-nav="incidents">Wszystkie incydenty i historia →</button></p>`:''}`;
}
function nowCard(item,here=false){
    here=here===true;
    const open=(state.openIncidents||[]).filter(i=>(i.location_ids||[i.location_id]).includes(item.location.id));
    const since=open.reduce((a,i)=>!a||i.opened_at<a?i.opened_at:a,'');
    const waiting=open.filter(i=>!i.acknowledged_at);
    const taken=open.find(i=>i.acknowledged_at)?.acknowledged_by;
    const who=!open.length?'':waiting.length?(item.level==='fault'?'nikt nie przyjął':''):'przyjął '+taken;
    const meta=[here?'':orgName(item.location.organization_id),since&&'od '+elapsedText(secondsAgo(since)),who].filter(Boolean).join(' · ');
    return `<article class="now-card ${item.level}"><div class="now-text"><h3>${stateMark(item.level)}${here?'':`<span>${esc(item.location.name)}</span>`}</h3>
        <p class="now-reason">${esc(item.reason)}</p><p class="now-meta">${esc(meta)}${item.total?` · ${item.working} z ${item.total} kamer działa`:''}</p></div>
        <div class="now-actions">${waiting.length?button('Przyjmuję','now-ack',item.location.id,'primary'):''}${here?(liveCameras(item.location.id).length>1?button('Podgląd wszystkich kamer','live-grid',item.location.id):''):button('Otwórz','location-open',item.location.id)}</div></article>`;
}
function stateMark(level,word){const meta=overviewLevels.find(x=>x.id===level);return `<span class="state-mark ${level}"><i aria-hidden="true"></i>${esc(word||meta.one)}</span>`;}
Object.assign(W,{dashboard, locationHealth, nameList, nowCard, overviewHealth, overviewRow, plural, stateMark});
}
