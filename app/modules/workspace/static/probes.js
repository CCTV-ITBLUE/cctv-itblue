// Sondy: odliczanie, zużycie internetu, sprawdzenie sondy, ekran sondy i strona Sondy.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
const {S, checkLevels, gigabyte, probeIssueText, liveGbPerHour, netwatchPhases, netwatchSteps, overviewLevels, place, probeUi, screenStyles, state}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const ago=(...a)=>W.ago(...a),
    agoText=(...a)=>W.agoText(...a),
    byId=(...a)=>W.byId(...a),
    countdownText=(...a)=>W.countdownText(...a),
    locationHealth=(...a)=>W.locationHealth(...a),
    locationName=(...a)=>W.locationName(...a),
    plural=(...a)=>W.plural(...a),
    probeAt=(...a)=>W.probeAt(...a),
    probeHeartbeatS=(...a)=>W.probeHeartbeatS(...a),
    probePlaces=(...a)=>W.probePlaces(...a),
    probeV2Enrollment=(...a)=>W.probeV2Enrollment(...a),
    recorderCheck=(...a)=>W.recorderCheck(...a),
    secondsAgo=(...a)=>W.secondsAgo(...a);
function countdown(lastIso,intervalS){
    const text=countdownText(lastIso,intervalS);
    if(text==='—')return text;
    return `<span data-countdown-from="${esc(lastIso)}" data-countdown-interval="${esc(intervalS)}">${esc(text)}</span>`;
}
function tickCountdowns(){
    if(!['dashboard','probes','devices','location'].includes(S.page))return;
    for(const el of document.querySelectorAll('#page-body [data-countdown-from]')){
        const text=countdownText(el.dataset.countdownFrom,Number(el.dataset.countdownInterval));
        if(el.textContent!==text)el.textContent=text;
    }
    for(const el of document.querySelectorAll('#page-body [data-ago]'))el.textContent=agoText(el.dataset.ago);
}
function nextCameraTest(p){
    if(!p.activated_at)return 'po uruchomieniu monitoringu';
    if(p.draining_at)return 'monitoring wstrzymany';
    const cameras=state.devices.filter(d=>probePlaces(p).includes(d.location_id)&&d.is_active&&!d.auth_suspended_at);
    if(!cameras.length)return 'brak aktywnych kamer';
    const due=d=>d.last_tested_at?Date.parse(d.last_tested_at)+cameraInterval(d)*1000:0;
    const next=cameras.reduce((a,b)=>due(b)<due(a)?b:a);
    return next.last_tested_at?countdown(next.last_tested_at,cameraInterval(next))+' ('+esc(next.name)+')':'lada chwila ('+esc(next.name)+')';
}
function probeContact(p){
    const online=p.status==='online'&&!p.token_revoked;
    return `<div class="facts"><p><span>Ostatni kontakt</span>${ago(p.last_seen_at)}</p><p><span>Następny kontakt</span>${online?countdown(p.last_seen_at,probeHeartbeatS(p)):'—'}</p>
        <p><span>Następny test kamery</span>${online?nextCameraTest(p):'—'}</p></div>
        <p class="facts-line">${probeLoad(p.system_health||{})}</p>`;
}
function locationConnection(id){
    const p=probeAt(id);
    if(!p)return '<p>Brak sondy w tej lokalizacji. Dodaj ją w zakładce Sondy. Jeśli sieć tej lokalizacji jest dostępna dla innej sondy, wybierz przy niej: Więcej → Lokalizacje sondy.</p>';
    const deployment=p.draining_at?'Monitoring wstrzymany':p.activated_at?'Monitoring uruchomiony':'Monitoring nieuruchomiony';
    // A Użytkownik sees only whether the probe works; addresses and counters are for administrators.
    if(!sdk.isAdmin())return `<p>Sonda: <strong>${esc(p.name)}</strong> ${badge(p.status)} ${esc(deployment)}</p><div class="facts"><p><span>Ostatni kontakt</span>${ago(p.last_seen_at)}</p></div>`;
    return `<p>Sonda: <strong>${esc(p.name)}</strong>${p.location_id===id?'':' (stoi w: '+esc(locationName(p.location_id))+')'} ${badge(p.status,p.token_revoked?'Dostęp unieważniony':undefined)} ${esc(deployment)}</p>
        ${probeContact(p)}
        ${fold('place-technical:'+p.id,'Dane techniczne',`<div class="facts"><p><span>Adres IP</span>${esc(p.lan_ip||'—')}</p><p><span>MAC</span>${esc((p.mac_addresses||[]).join(', ')||'—')}</p><p><span>Wersja programu</span>${esc(p.software_version||'—')}</p><p><span>Wyniki do wysłania</span>${esc(p.system_health?.queue_pending??'—')}</p></div>${usageLine(p.id)}`)}`;
}
const decimal=(value,digits)=>value.toLocaleString('pl-PL',{minimumFractionDigits:digits,maximumFractionDigits:digits});
function bytesText(n){
    if(n==null)return '—';
    if(n>=gigabyte)return decimal(n/gigabyte,2)+' GB';
    return n>=1e6?decimal(n/1e6,1)+' MB':Math.ceil(n/1e3)+' kB';
}
const internetBytes=d=>d?d.monitoring+d.preview:null;
const usageEarly=u=>u.measured_hours<72; // Godzina podglądu pierwszego dnia bardzo zawyża prognozę.
const usageOf=id=>(state.usage||[]).find(u=>u.probe_id===id);
async function loadUsage(){
    try{state.usage=await api('/probe-usage');state.usageAt=new Date().toISOString();state.usageFailed=false;}
    catch{state.usageFailed=true;}
}
function countsUsage(p){
    const [major,minor]=String(p?.software_version||'').split('.').map(Number);
    return major>0||minor>=9;
}
function noUsageText(p){
    if(countsUsage(p))return 'Sonda nie przysłała jeszcze pomiaru internetu. Wysyła go co 10 minut.';
    return `Licznik internetu działa od wersji sondy 0.9.0${p?.software_version?`, ta ma ${esc(p.software_version)}`:''}.`;
}
function usageLine(id){
    const u=usageOf(id);
    const old=state.usageFailed?` · <strong>Nie udało się odczytać nowych danych</strong>, stan z ${esc(fmt(state.usageAt))}`:'';
    if(state.usageFailed&&!u)return '<p class="facts-line">Internet: nie udało się odczytać danych. Odśwież stronę.</p>';
    if(!u?.days.length)return `<p class="facts-line">${noUsageText(byId('probes',id))}${old}</p>`;
    return `<p class="facts-line">Internet dziś: ${bytesText(internetBytes(u.today)||0)} · Ten miesiąc: ${bytesText(u.month)}${u.forecast!=null?` · Prognoza ${usageEarly(u)?'wstępna ':''}na 30 dni: <strong>${bytesText(u.forecast)}</strong>`:' · Prognoza po godzinie pomiaru'}${old}</p>`;
}
function planFor(monitoringPerDay,hours,cameras){
    const total=monitoringPerDay*30+hours*cameras*30*liveGbPerHour*gigabyte;
    return {total,plan:Math.max(1,Math.ceil(total*1.3/gigabyte))};
}
async function showUsage(id){
    state.usage=await api('/probe-usage');
    state.usageAt=new Date().toISOString();
    state.usageFailed=false;
    const u=usageOf(id);
    if(!u)throw new Error('Tej sondy nie ma już w centrali.');
    const close='<div class="modal-actions"><button type="button" class="secondary" data-action="close">Zamknij</button></div>';
    if(!u.days.length)return modal('Zużycie internetu: '+u.name,`<p>${noUsageText(byId('probes',id))}</p>`+close);
    const early=usageEarly(u);
    const base=u.per_day?.monitoring;
    modal('Zużycie internetu: '+u.name,`
        <div class="facts"><p><span>Dziś</span>${bytesText(internetBytes(u.today)||0)}</p><p><span>Ten miesiąc</span>${bytesText(u.month)}</p>
            <p><span>Prognoza na 30 dni</span><strong>${bytesText(u.forecast)}</strong></p><p><span>Proponowany pakiet</span><strong>${u.plan_gb?u.plan_gb+' GB':'—'}</strong></p></div>
        ${u.per_day?`<p>Średnio na dobę: monitoring ${bytesText(base)}, podgląd i zdjęcia ${bytesText(u.per_day.preview)}. Pakiet zawiera 30% zapasu.</p>`:''}
        ${early?`<p class="note warn">${u.per_day?'Prognoza wstępna':'Za mało danych na prognozę'}: pomiar trwa ${decimal(u.measured_hours,1)} godz. Wiarygodna będzie po około 3 dniach.</p>`:''}
        ${base!=null?`<h3>Jaki pakiet przy częstszym podglądzie?</h3>
        <form id="usage-plan" class="field-grid">${field('Godziny podglądu dziennie','hours',1,'number')}${field('Kamery oglądane naraz','cameras',1,'number')}</form>
        <p id="usage-plan-result" role="status"></p>`:''}
        <h3>Dzień po dniu</h3>
        ${table(['Dzień','Monitoring','Podgląd i zdjęcia','Internet razem','Cała karta sieciowa'],u.days.slice(0,31).map(d=>[esc(d.day.split('-').reverse().join('.')),bytesText(d.monitoring),bytesText(d.preview),'<strong>'+bytesText(internetBytes(d))+'</strong>',bytesText(d.network)]))}
        <p class="field-hint">Internet to dane wymieniane z centralą, razem z szyfrowaniem i nagłówkami. Cała karta sieciowa obejmuje też obraz z kamer w sieci lokalnej, który nie zużywa pakietu. Poza licznikiem są aktualizacje systemu sondy i inne urządzenia za tym samym modemem.</p>${close}`);
    const form=$('#usage-plan');
    if(!form)return;
    const count=()=>{
        const value=name=>Math.max(0,Number(form.elements[name].value)||0);
        const {total,plan}=planFor(base,value('hours'),value('cameras'));
        $('#usage-plan-result').innerHTML=`Zużycie około <strong>${bytesText(total)}</strong> na 30 dni, pakiet <strong>${plan} GB</strong>. Godzina podglądu jednej kamery to około ${decimal(liveGbPerHour,2)} GB.`;
    };
    form.addEventListener('submit',e=>e.preventDefault());
    form.addEventListener('input',count);
    count();
}
// Monitor zasobów (centrala 1.17.0): obciążenie sondy i ile kamer jeszcze się zmieści.
const limitNames={cpu:'procesor',ram:'pamięć',temp:'temperatura'};
function roomText(c){
    if(!c)return 'Brak pomiarów. Sonda zacznie je wysyłać po aktualizacji programu do wersji 1.7.0.';
    if(c.limit==='temp'&&!c.more_guard)return `Sonda jest za gorąca (${Math.round(c.temp_max_c)} °C): nie dodawaj teraz kamer. Sprawdź chłodzenie i miejsce montażu.`;
    const guard=plural(c.more_guard,'kamerę','kamery','kamer'),patrol=plural(c.more_patrol,'kamerę','kamery','kamer');
    return `Można dodać jeszcze około ${guard} oglądanych bez przerwy albo ${patrol} oglądanych co wybrany czas. Ogranicza: ${limitNames[c.limit]||c.limit}.`
        +(c.measured?'':' To szacunek: koszt jednej kamery zostanie zmierzony po pół godzinie sprawdzania obrazu.');
}
async function showLoad(id){
    const p=byId('probes',id);
    const data=await api(`/probes/${id}/load?days=1`);
    const c=data.capacity,s=data.series;
    const close='<div class="modal-actions"><button type="button" class="secondary" data-action="close">Zamknij</button></div>';
    const facts=c?`<div class="facts"><p><span>Procesor (90% czasu poniżej)</span>${decimal(c.cpu,1)}% z ${c.cpu_limit}% dozwolonych</p>
        <p><span>Pamięć</span>${esc(String(c.ram_used_mb))} MB z ${c.ram_limit_mb} MB dozwolonych (całość ${c.ram_total_mb} MB)</p>
        <p><span>Najwyższa temperatura</span>${c.temp_max_c==null?'—':Math.round(c.temp_max_c)+' °C z '+c.temp_limit_c+' °C'}</p>
        <p><span>Kamery: obraz bez przerwy / co wybrany czas</span>${c.guarded} / ${c.patrolled}</p>
        <p><span>Koszt jednej kamery oglądanej bez przerwy</span>${decimal(c.per_guard.cpu,1)}% procesora, ${esc(String(c.per_guard.ram_mb))} MB${c.measured?'':' (szacunek)'}</p>
        <p><span>Obraz z kamer do sondy</span>${c.lan_rx_kbps==null?'—':decimal(c.lan_rx_kbps/1000,1)+' Mb/s (sieć lokalna, nie internet)'}</p>
        <p><span>Zerwane strumienie w dobie</span>${c.stream_drops}</p></div>`:'';
    const charts=s.length>1?W.spark(s.map(x=>x.cpu_avg),'Procesor w ostatniej dobie (%)')+W.spark(s.map(x=>x.ram_pct),'Pamięć w ostatniej dobie (%)')
        +W.spark(s.map(x=>x.temp_max_c),'Temperatura w ostatniej dobie (°C)')+W.spark(s.map(x=>x.guarded+x.patrolled),'Pilnowane kamery'):'';
    modal('Zasoby sondy · '+(p?.name||''),`<p class="note${c&&(c.hot||!c.more_guard)?' warn':''}" role="status">${esc(roomText(c))}</p>${facts}${charts}
        <p class="field-hint">Pomiar co 5 minut. Do limitów zostaje zapas: procesor do ${c?.cpu_limit??70}%, pamięć do 70%, temperatura do ${c?.temp_limit_c??75} °C, żeby testy, podgląd na żywo i aktualizacje zawsze miały miejsce.</p>${close}`);
}
function probeLoad(h){
    return [h.cpu_percent!=null&&'CPU '+Math.round(h.cpu_percent)+'%',h.ram_percent!=null&&'RAM '+Math.round(h.ram_percent)+'%',
        h.cpu_temp_c!=null&&'Temperatura '+Math.round(h.cpu_temp_c)+' °C',h.disk_free_mb!=null&&'Wolne miejsce '+(h.disk_free_mb/1024).toFixed(1)+' GB']
        .filter(Boolean).map(esc).join(' · ')||'Brak danych z urządzenia';
}
function netwatchCheck(n,skew){
    if(!n||typeof n!=='object')return null;
    const written=Date.parse(n.written_at),received=Date.parse(n.received_at);
    const age=received-written-skew;  // bez różnicy zegarów sondy i centrali
    if(!written||!received||Math.abs(age)>120000)return['warn','nie działa'];
    const [level,text]=netwatchPhases[n.phase]||['none','stan nieznany'];
    const last=n.last_action||{};
    return [level,text+(netwatchSteps[last.step]&&last.at?'; ostatnio '+netwatchSteps[last.step]+' '+agoText(last.at):'')];
}
function cameraInterval(d){return d.scan_interval_s||byId('locations',d.location_id)?.scan_interval_s||null;}
function probeChecks(p,cameras){
    const h=p.system_health||{},link=h.link||{},out=[];
    const add=(name,level,value,hint='')=>out.push({name,level,value,hint:['warn','bad'].includes(level)?hint:''});
    const online=p.status==='online'&&!p.token_revoked;
    if(p.token_revoked)add('Dostęp','bad','Certyfikat unieważniony','Usuń sondę i dodaj ją ponownie.');
    else if(p.status==='conflict')add('Dostęp','bad','Tej tożsamości używa inne urządzenie','Sprawdź, czy karta pamięci sondy nie została skopiowana.');
    add('Centrala',online?'ok':'bad',p.last_seen_at?'Ostatni kontakt '+agoText(p.last_seen_at):'Sonda jeszcze się nie zgłosiła',
        'Sprawdź zasilanie i sieć sondy. Na jej ekranie zobacz wiersze Sieć i Centrala.');
    add('Sieć',p.lan_ip?'ok':'none',p.lan_ip?'Adres '+p.lan_ip:'Nieznana');
    if(link.rtt_ms!=null)add('Łącze',link.rtt_ms>1000?'warn':'ok','Opóźnienie '+Math.round(link.rtt_ms)+' ms','Bardzo wolne łącze. Podgląd i polecenia mogą się opóźniać.');
    if((link.capabilities||[]).includes('wait'))add('Stałe połączenie','ok','Obsługiwane, polecenia docierają od razu');
    else add('Stałe połączenie','none','Starsza wersja agenta, polecenia docierają do 60 s');
    if(h.clock_ok!=null)add('Zegar',h.clock_ok?'ok':'bad',h.clock_ok?'Zgodny z centralą':'Różni się od centrali','Testy są wstrzymane. Sprawdź na sondzie dostęp do internetu.');
    add('Przypisanie',p.draining_at||!p.activated_at?'warn':'ok',p.draining_at?'Monitoring wstrzymany':p.activated_at?'Monitoring uruchomiony':p.location_id?'Monitoring nieuruchomiony':'Bez lokalizacji',
        p.draining_at?'Sonda kończy pracę w tej lokalizacji.':p.location_id?'Kliknij Uruchom monitoring.':'Kliknij Przypisz.');
    const failed=cameras.filter(c=>c.hint).length,tested=cameras.filter(c=>c.last).length;
    if(!cameras.length)add('Kamery',p.activated_at?'warn':'none','Brak aktywnych kamer','Dodaj kamerę w tej lokalizacji albo ją włącz.');
    else if(failed)add('Kamery','bad','Problem: '+failed+' z '+cameras.length,'Przyczyna i rada są przy kamerze.');
    else add('Kamery',tested?'ok':'none','Działa '+tested+' z '+cameras.length+(tested<cameras.length?', reszta czeka na pierwszy test':''));
    if(h.queue_rejected)add('Wysyłka wyników','warn','Odrzucone: '+h.queue_rejected,'Powód odrzucenia jest na ekranie sondy. Nowe wyniki są wysyłane normalnie.');
    else if(h.queue_pending!=null)add('Wysyłka wyników',h.queue_full?'bad':h.queue_pending>20?'warn':'ok','Czeka '+h.queue_pending,h.queue_full?'Kolejka na sondzie jest pełna. Przywróć łączność.':'Wyniki są bezpieczne na sondzie i zostaną wysłane.');
    if(h.cycle_overdue)add('Tempo testów','warn','Testy trwają dłużej niż ich odstęp','Zwiększ odstęp testów w lokalizacji.');
    const hot=h.cpu_temp_c>=70,full=h.ram_percent>=85,low=h.disk_free_mb!=null&&h.disk_free_mb<1024;
    add('Urządzenie',hot||full||low?'warn':h.cpu_percent==null&&h.ram_percent==null?'none':'ok',probeLoad(h),
        low?'Brakuje miejsca na dysku sondy.':hot?'Sonda się przegrzewa. Popraw chłodzenie.':'Kończy się pamięć sondy.');
    const guard=netwatchCheck(h.netwatch,(h.link||{}).skew_ms||0);
    if(guard)add('Strażnik sieci',guard[0],guard[1],guard[0]==='warn'?'Szczegóły na ekranie sondy i w: journalctl -u cctv-probe-netwatch -n 30':'');
    return out;
}
function cameraCheck(c){
    const t=c.last||{};
    const stage=(label,value)=>value==null?label+' —':value?label+' ✓':`<strong class="red">${label} ✗</strong>`;
    const stages=[stage('Ping',t.ping_ok),stage('Port '+esc(c.rtsp_port),t.tcp_rtsp_ok),stage('Hasło',t.auth_ok),stage('Obraz',t.frame_ok)].join(' · ');
    return `<li>${c.last?badge(t.outcome):badge('unknown','Czeka na test')}<strong>${esc(c.name)}<small>${esc(c.ip_address)}</small></strong>
        <span>${c.last?stages+`<small>Test ${esc(agoText(t.tested_at))}${t.latency_ms==null?'':', '+Math.round(t.latency_ms)+' ms'}</small>`:'Jeszcze bez pomiaru'}${c.hint?`<em>${esc(c.hint)}</em>`:''}</span></li>`;
}
const probeOnline=p=>p.status==='online'&&!p.token_revoked;
const probeDevices=p=>{const places=probePlaces(p);return state.devices.filter(d=>places.includes(d.location_id));};
const probeCameras=p=>probeDevices(p).filter(d=>d.is_active)
    .map(d=>({last:d.last_tested_at,hint:Boolean(d.last_tested_at)&&!['online','skipped_maintenance'].includes(d.status)}));
const probeLocation=p=>{
    const all=probePlaces(p).map(id=>locationHealth(byId('locations',id),p,state.devices.filter(d=>d.location_id===id)));
    if(!all.length)return null;
    const rank=x=>overviewLevels.findIndex(level=>level.id===x.level);
    const worst=all.reduce((a,b)=>rank(b)<rank(a)?b:a),sum=key=>all.reduce((n,x)=>n+x[key],0);
    const reason=all.length>1&&worst.reason?worst.location.name+': '+worst.reason:worst.reason;
    return {...worst,reason,working:sum('working'),total:sum('total')};
};
function probeSummary(p){
    const checks=probeChecks(p,probeCameras(p)).filter(c=>c.name!=='Kamery');
    const bad=checks.find(c=>c.level==='bad'),warn=checks.find(c=>c.level==='warn'),place=probeLocation(p);
    const contact=p.last_seen_at?'Ostatni kontakt '+ago(p.last_seen_at):'Jeszcze się nie zgłosiła';
    if(bad?.name==='Centrala')return {rank:0,level:'bad',word:'Brak łączności',text:'Sonda nie odpowiada. '+contact+'. '+esc(bad.hint)};
    const tell=c=>esc(c.name+': '+c.value+'. '+c.hint);
    if(bad)return {rank:0,level:'bad',word:'Problem',text:tell(bad)};
    if(warn)return {rank:1,level:'warn',word:'Uwaga',text:tell(warn)};
    // Kamery mają własny stan na stronie lokalizacji; sonda odpowiada tylko za siebie (audyt, pkt 4).
    const cams=place?.total?` Kamery: ${place.working} z ${place.total} działa.`:'';
    return {rank:2,level:'ok',word:'Działa',text:'Sonda działa. '+contact+'.'+cams};
}
const openProbe=()=>{
    const id=probeUi.open===undefined&&state.probes.length===1?state.probes[0].id:probeUi.open;
    return state.probes.find(p=>p.id===id);
};
const probeScreenSupported=p=>(p.system_health?.link?.capabilities||[]).includes('screen');
async function loadProbeDetails(){
    const p=openProbe();
    if(!p){probeUi.diagnostics=null;return;}
    try{
        const data=await api(`/probes/${p.id}/diagnostics`);
        if(openProbe()?.id!==p.id)return; // W międzyczasie otwarto inną sondę.
        probeUi.diagnostics={id:p.id,...data};probeUi.diagnosticsError='';
    }catch(error){probeUi.diagnosticsError=error.message;}
}
const fold=(key,title,html)=>`<details class="probe-fold" data-fold="${esc(key)}" ${probeUi.expanded.has(key)?'open':''}><summary id="fold-${esc(key)}" data-keep-focus>${esc(title)}</summary>${html}</details>`;
document.addEventListener('toggle',e=>{
    const key=e.target.dataset?.fold;
    if(key)probeUi.expanded[e.target.open?'add':'delete'](key);
},true);
function probeMenu(p,drained){
    // Trzy grupy: co można obejrzeć, co zmienia pracę sondy, i osobno to, czego nie da się łatwo cofnąć.
    const look=[
        button('Zasoby sondy','probe-load',p.id),
        button('Zużycie internetu','probe-usage',p.id),
        button('Historia poleceń','commands',p.id),
        p.location_id?button('Kamery w lokalizacji','location-open',p.location_id):'',
    ].join('');
    const manage=[
        button('Ustawienia testów','tests-probe',p.id),
        button('Aktualizacja programu','probe-update',p.id),
        !p.token_revoked&&p.location_id&&!p.draining_at&&state.locations.length>1?button('Lokalizacje sondy','probe-locations',p.id):'',
        !p.token_revoked&&p.location_id&&(!p.activated_at||drained)?button('Zmień przypisanie','assign-probe-v2',p.id):'',
    ].join('');
    const risky=[
        !p.token_revoked&&p.activated_at&&!p.draining_at?button('Wstrzymaj monitoring','drain-probe-v2',p.id):'',
        p.token_revoked?'':button('Unieważnij certyfikat','revoke-probe-v2',p.id,'danger'),
        button('Usuń sondę','archive-probe',p.id,'danger'),
    ].join('');
    const group=(title,html,cls='')=>html?`<div class="probe-group ${cls}"><span>${title}</span><div class="actions">${html}</div></div>`:'';
    return fold('menu:'+p.id,'Działania',group('Sprawdź',look)+group('Zarządzaj',manage)+group('Nie do cofnięcia',risky,'probe-risky'));
}
// Etap 9: sprawdzenia w trzech grupach; to, co działa, jest zwinięte.
const checkGroups=[
    ['Łączność',['Dostęp','Centrala','Sieć','Łącze','Stałe połączenie','Zegar','Certyfikat','Strażnik sieci']],
    ['Praca',['Przypisanie','Kamery','Wysyłka wyników','Tempo testów']],
    ['Urządzenie',['Urządzenie']],
];
const checkRow=c=>`<li><span class="badge ${checkLevels[c.level][1]}">${checkLevels[c.level][0]}</span><strong>${esc(c.name)}</strong><span>${esc(c.value)}${c.hint?`<em>${esc(c.hint)}</em>`:''}</span></li>`;
const needsCare=c=>c.level==='bad'||c.level==='warn';
function probeChecksFor(p,data){
    const checks=probeChecks(p,data?data.cameras:probeCameras(p));
    if(data?.certificate_until&&!p.token_revoked){
        const days=Math.floor((Date.parse(data.certificate_until)-Date.now())/86400000);
        checks.push({name:'Certyfikat',level:days<0?'bad':days<14?'warn':'ok',value:days<0?'Wygasł':`Ważny jeszcze ${days} dni`,hint:days<14?'Odnawia się sam 30 dni przed końcem. Sprawdź łączność sondy.':''});
    }
    return checks;
}
// view: 'state' (sprawdzenia), 'cameras' (kamery i rejestratory), 'history' (przerwy i polecenia).
function probeState(p,view='state'){
    const data=probeUi.diagnostics?.id===p.id?probeUi.diagnostics:null;
    const h=p.system_health||{},link=h.link||{},u=usageOf(p.id);
    const checks=probeChecksFor(p,data);
    const notes=(probeOnline(p)?'':'<p class="note warn">Sonda nie odpowiada. Poniżej są ostatnie znane dane.</p>')
        +(probeUi.diagnosticsError?`<p class="note warn">Nie udało się odczytać szczegółów: ${esc(probeUi.diagnosticsError)}</p>`:'');
    if(view==='cameras'){
        const cameras=[...(data?.cameras||[])].sort((a,b)=>Boolean(b.hint)-Boolean(a.hint));
        const places=probePlaces(p);
        const groups=places.map(id=>{
            const mine=cameras.filter(c=>(c.location_id||p.location_id)===id),theirs=state.recorders.filter(r=>r.location_id===id);
            const head=places.length>1?`<h3>${esc(locationName(id))}</h3>`:'';
            if(!mine.length&&!theirs.length)return head+'<p class="muted">Brak urządzeń.</p>';
            return head+(mine.length?`<h4 class="probe-sub">Kamery (${mine.length})</h4><ul class="checks">${mine.map(cameraCheck).join('')}</ul>`:'<p class="muted">Brak aktywnych kamer.</p>')
                +(theirs.length?`<h4 class="probe-sub">Rejestratory (${theirs.length})</h4><ul class="checks">${theirs.map(recorderCheck).join('')}</ul>`:'');
        }).join('');
        return notes+(data?groups||'<p class="muted">Sonda nie ma przypisanej lokalizacji.</p>':'<p class="muted">Wczytywanie…</p>')
            +`<p class="facts-line">Następny test kamery: ${probeOnline(p)?nextCameraTest(p):'—'}</p>`;
    }
    if(view==='history'){
        const lasted=o=>{const s=(Date.parse(o.ended_at||new Date())-Date.parse(o.started_at))/1000;return s<120?Math.round(s)+' s':s<7200?Math.round(s/60)+' min':(s/3600).toFixed(1).replace('.',',')+' godz.';};
        if(!data)return notes+'<p class="muted">Wczytywanie…</p>';
        const outages=data.outages||[];
        return notes+`<h3 class="probe-first">Przerwy w łączności (${outages.length})</h3>`
            +(outages.length?table(['Początek','Koniec','Czas trwania'],outages.map(o=>[esc(fmt(o.started_at)),o.ended_at?esc(fmt(o.ended_at)):'<strong class="red">trwa</strong>',esc(lasted(o))])):'<p class="muted">Nie zapisano żadnej przerwy.</p>')
            +`<div class="actions probe-more">${button('Historia poleceń','commands',p.id)}</div>`;
    }
    const place=probeLocation(p);
    const tile=(label,value,foot)=>`<div class="stat"><div class="stat-top">${label}</div><div class="stat-number">${value}</div><div class="stat-foot">${foot}</div></div>`;
    const care=checks.filter(needsCare);
    const attention=care.length
        ?`<div class="probe-attention"><h3 class="probe-first">Wymaga uwagi (${care.length})</h3><ul class="checks">${care.map(checkRow).join('')}</ul></div>`
        :'<p class="probe-allgood"><span aria-hidden="true">✓</span> Wszystko w porządku</p>';
    const groups=checkGroups.map(([title,names])=>{
        const mine=checks.filter(c=>names.includes(c.name));
        if(!mine.length)return '';
        const worst=mine.find(c=>c.level==='bad')||mine.find(c=>c.level==='warn');
        const word=worst?checkLevels[worst.level][0].toLowerCase():'w porządku';
        return fold(`checks:${title}:${p.id}`,`${title} · ${word}`,`<ul class="checks">${mine.map(checkRow).join('')}</ul>`);
    }).join('');
    const temp=h.cpu_temp_c==null?'temperatura —':'temperatura '+Math.round(h.cpu_temp_c)+' °C';
    return `${notes}${attention}
        <div class="stats">
            ${tile('Kamery',`${place?.working||0} z ${place?.total||0}`,place?.total?'działa prawidłowo':'brak aktywnych kamer')}
            ${tile('Procesor',h.cpu_percent==null?'—':Math.round(h.cpu_percent)+'%',temp)}
            ${tile('Łącze',link.rtt_ms==null?'—':Math.round(link.rtt_ms)+' ms','opóźnienie do centrali')}
            ${tile('Internet dziś',u?.days.length?bytesText(internetBytes(u.today)||0):'—','dane wymienione z centralą')}
        </div>
        <p class="facts-line">Następny test kamery: ${probeOnline(p)?nextCameraTest(p):'—'}${data?` · przerwy w łączności: ${(data.outages||[]).length}`:''}</p>
        <h3>Wszystkie sprawdzenia</h3>${groups}
        ${fold('technical:'+p.id,'Dane techniczne',`<div class="facts"><p><span>Adres IP</span>${esc(p.lan_ip||'—')}</p><p><span>MAC</span>${esc((p.mac_addresses||[]).join(', ')||'—')}</p><p><span>Wersja programu</span>${esc(p.software_version||'—')}</p><p><span>Odrzucone wyniki</span>${esc(h.queue_rejected??'—')}</p></div>${usageLine(p.id)}`)}`;
}
function probeScreen(p){
    if(!probeScreenSupported(p))return `<p class="note">Podgląd ekranu działa od wersji sondy 1.1.0${p.software_version?`, ta ma ${esc(p.software_version)}`:''}.</p>`;
    const shown=probeUi.screen?.id===p.id?probeUi.screen:null;
    const stopped=Date.now()>S.screenUntil;
    const status=stopped?'Podgląd zatrzymany po 5 minutach, aby nie zużywać internetu sondy.'
        :probeUi.screenError?'Nie udało się odczytać ekranu: '+esc(probeUi.screenError)
        :!shown?'Łączenie z sondą…'
        :!shown.lines.length?(probeOnline(p)?'Czekam na obraz z sondy…':'Sonda nie odpowiada, a centrala nie ma zapisanego obrazu.')
        :secondsAgo(shown.received_at)>15?`<strong class="red">Obraz nieaktualny</strong>, stan z ${esc(fmt(shown.received_at))}`
        :'Na żywo, odświeżono '+ago(shown.received_at);
    const lines=(shown?.lines||[]).map(line=>line.map(([text,style])=>`<span class="${screenStyles.has(style)?'screen-'+style:''}">${esc(text)}</span>`).join('')).join('\n');
    return `<p class="facts-line" role="status">${status}</p>${stopped?button('Oglądam dalej','probe-screen-resume',p.id,'primary'):''}${lines?`<pre class="probe-screen" tabindex="0" aria-label="Ekran sondy ${esc(p.name)}">${lines}</pre>`:''}`;
}
const onProbesPage=()=>/^#\/probes\b/.test(location.hash);
async function pollProbeScreen(){
    const p=S.page==='probes'&&$('#probe-screen')?openProbe():null;
    if(!p||document.hidden||S.screenLoading||probeUi.view!=='screen'||!probeScreenSupported(p))return;
    if(Date.now()>S.screenUntil)return drawProbeScreen();
    S.screenLoading=true;
    try{probeUi.screen={id:p.id,...await api(`/probes/${p.id}/screen`)};probeUi.screenError='';}
    catch(error){probeUi.screenError=error.message;}
    finally{S.screenLoading=false;}
    drawProbeScreen();
}
function drawProbeScreen(){
    const host=$('#probe-screen'),p=openProbe();
    // Zaznaczony tekst zostaje do skopiowania.
    if(!host||!p||host.dataset.id!==p.id||(!getSelection().isCollapsed&&host.contains(getSelection().anchorNode)))return;
    const old=$('.probe-screen',host),left=old?.scrollLeft||0,focused=old&&old===document.activeElement;
    host.innerHTML=probeScreen(p);
    const next=$('.probe-screen',host);
    if(next){next.scrollLeft=left;if(focused)next.focus({preventScroll:true});}
}
function probeCard(p){
    const drained=p.drained_at&&Date.now()-Date.parse(p.drained_at)<180000;
    const summary=probeSummary(p),opened=openProbe()?.id===p.id;
    const main=p.token_revoked?'':!p.location_id?button('Przypisz','assign-probe-v2',p.id,'primary')
        :!p.activated_at?button('Uruchom monitoring','activate-probe',p.id,'primary')
        :p.draining_at?(drained?button('Przypisz','assign-probe-v2',p.id,'primary'):'')
        :probeOnline(p)?button('Testuj teraz','run-tests',p.id,'primary'):'';
    const shown=['state','cameras','screen','history'].includes(probeUi.view)?probeUi.view:'state';
    const view=(id,label)=>`<button type="button" class="secondary" data-action="probe-view" data-id="${id}" aria-pressed="${shown===id}">${label}</button>`;
    const body=opened?`<div class="probe-body"><div class="probe-views" role="group" aria-label="Widok sondy">${view('state','Stan')}${view('cameras','Kamery i rejestratory')}${view('screen','Ekran sondy')}${view('history','Historia')}</div>
        ${shown==='screen'?`<div id="probe-screen" data-id="${esc(p.id)}">${probeScreen(p)}</div>`:probeState(p,shown)}${probeMenu(p,drained)}</div>`:'';
    return `<article class="probe-card"><div class="probe-head"><div class="probe-title"><h3>${esc(p.name)} <span class="badge ${summary.level}">${esc(summary.word)}</span></h3>
        <span hidden>${esc([p.lan_ip,...(p.mac_addresses||[])].join(' '))}</span>
        <p>${esc(probePlaces(p).map(locationName).join(', ')||locationName(p.location_id))} · wersja ${esc(p.software_version||'—')}</p><p class="probe-summary">${summary.text}</p></div>
        <div class="actions">${main}<button type="button" class="secondary" data-action="probe-open" data-id="${esc(p.id)}" aria-expanded="${opened}">${opened?'Zwiń':'Szczegóły'}</button></div></div>${body}</article>`;
}
// Start · Lokalizacje: każda sonda w jednym wierszu pod listą lokalizacji. Te same pola są w /probes/brief
// Użytkownika, więc oboje widzą to samo; tylko Administrator otwiera kartę sondy.
function probeBrief(p){
    const contact=p.last_seen_at?'kontakt '+agoText(p.last_seen_at):'jeszcze się nie zgłosiła';
    if(p.token_revoked)return ['fault','Certyfikat unieważniony'];
    if(p.status==='conflict')return ['fault','Tej tożsamości używa inne urządzenie'];
    if(p.status!=='online')return ['fault','Brak łączności, '+contact];
    if(p.draining_at)return ['warning','Monitoring wstrzymany'];
    if(!p.activated_at)return ['setup',p.location_id?'Monitoring nieuruchomiony':'Bez lokalizacji'];
    const issue=(p.health_issues||[])[0];
    if(issue)return ['warning',probeIssueText[issue]||'problem działania'];
    return ['ok','Działa, '+contact];
}
function probeRows(){
    if(!state.probes?.length)return '';
    const order={fault:0,warning:1,setup:2,ok:3};
    const rows=state.probes.map(p=>[p,probeBrief(p)]).sort((a,b)=>order[a[1][0]]-order[b[1][0]]||a[0].name.localeCompare(b[0].name,'pl',{numeric:true}));
    const admin=sdk.isAdmin();
    const row=([p,[level,text]])=>{
        const inner=`<span class="overview-state">${W.stateMark(level)}</span>
            <span class="overview-name"><strong>${esc(p.name)}</strong><small>${esc(probePlaces(p).map(locationName).join(', ')||'Bez lokalizacji')}</small></span>
            <span class="overview-reason">${esc(text)}</span><span class="overview-cameras">${admin?'Karta sondy ›':''}</span>`;
        return admin?`<button type="button" class="overview-row" data-action="probe-go" data-id="${esc(p.id)}">${inner}</button>`
            :`<div class="overview-row">${inner}</div>`;
    };
    return `<div class="section-title"><h2>Sondy</h2></div><div class="overview-list probe-list">${rows.map(row).join('')}</div>`;
}
function probesPage(){
    const info=state.probeEnrollment;
    const waiting=(info?.discovered||[]).length+(info?.pending||[]).length;
    const adding=info?.enabled&&(probeUi.adding||waiting||!state.probes.length);
    const ranked=state.probes.map(p=>[probeSummary(p).rank,p]).sort((a,b)=>a[0]-b[0]||a[1].name.localeCompare(b[1].name,'pl')).map(x=>x[1]);
    return (adding?'<div class="card-list enrollment">'+probeV2Enrollment()+'</div>':'')
        +'<div class="section-title"><h2>Sondy w systemie</h2>'+button('Archiwum sond','probe-archive-history','','quiet')+'</div>'
        +(ranked.length?'<div class="card-list">'+ranked.map(probeCard).join('')+'</div>':info?.enabled?'':empty('Rejestracja sond jest wyłączona','Skonfiguruj bramę sond w ustawieniach centrali.'));
}
Object.assign(W,{probeRows, showLoad, roomText, bytesText, cameraCheck, cameraInterval, countdown, countsUsage, decimal, drawProbeScreen, fold, internetBytes, loadProbeDetails, loadUsage, locationConnection, netwatchCheck, nextCameraTest, noUsageText, onProbesPage, openProbe, planFor, pollProbeScreen, probeCameras, probeCard, probeChecks, probeContact, probeDevices, probeLoad, probeLocation, probeMenu, probeOnline, probeScreen, probeScreenSupported, probeState, probeSummary, probesPage, showUsage, tickCountdowns, usageEarly, usageLine, usageOf});
}
