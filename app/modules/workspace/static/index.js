export function register(sdk) {
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
let page='dashboard', locationFilter='';
let state={organizations:[],locations:[],devices:[],recorders:[],probes:[],events:[],dashboard:{}};
const eventLabels={'login':'Logowanie','login_failed':'Nieudane logowanie','organization.create':'Dodano klienta','organization.update':'Zmieniono klienta','location.create':'Dodano lokalizację','location.update':'Zmieniono lokalizację','device.create':'Dodano kamerę','probe.locations':'Zmieniono lokalizacje sondy','recorder.create':'Dodano rejestrator','recorder.update':'Zmieniono rejestrator','recorder.archive':'Usunięto rejestrator','recorder.channel':'Zmieniono kanał rejestratora','recorder.disks':'Przyjęto obecne dyski rejestratora','device.update':'Zmieniono kamerę','device.unfreeze':'Odblokowano testy','maintenance.create':'Zaplanowano serwis','probe.create':'Dodano sondę','probe.assign':'Przypisano sondę','probe.revoke':'Unieważniono certyfikat sondy','probe.command':'Zlecono zadanie sondzie','incident.ack':'Przyjęto incydent','command.ack':'Potwierdzono zadanie','probe.conflict':'Wykryto konflikt sondy','devices.archive':'Zarchiwizowano kamerę','probes.archive':'Zarchiwizowano sondę','locations.archive':'Zarchiwizowano lokalizację','organizations.archive':'Zarchiwizowano klienta'};
const commandDetails={test_completed:'Testy zakończone',test_requested:'Testy zlecone',delivery_limit:'Brak potwierdzenia',unsupported:'Nieobsługiwane zadanie',expired:'Wygasło',
    update_installed:'Zainstalowano',update_rolled_back:'Nowa wersja nie połączyła się z centralą, wrócono do poprzedniej',update_signature:'Podpis paczki niepoprawny',update_key:'Brak lub zły klucz podpisu na sondzie',update_package:'Paczka uszkodzona',update_not_newer:'Paczka nie jest nowsza',update_check:'Nowa wersja nie uruchamia się, nic nie zmieniono',update_unavailable:'Na sondzie brak programu instalującego',update_download:'Nie udało się pobrać paczki',update_timeout:'Instalacja nie zgłosiła wyniku',update_failed:'Nieudana'};
const cameraProfiles = [{id:'rtsp',name:'RTSP (ręcznie)'},{id:'bcs',name:'BCS (RTSP)'},{id:'hikvision',name:'Hikvision (RTSP)'},{id:'onvif',name:'ONVIF'}];
const previewMessages = {
    online:'Połączenie działa. Sonda odczytała klatkę obrazu.',
    offline:'Sonda nie może połączyć się z kamerą. Sprawdź adres, port i dostęp z sieci sondy.',
    auth_error:'Kamera odrzuciła logowanie RTSP. Sprawdź nazwę użytkownika i hasło.',
    stream_error:'Logowanie działa, ale sonda nie odczytała obrazu. Sprawdź strumień i kodek.',
    unknown:'Sonda nie potwierdziła połączenia. Sprawdź profil, port i ustawienia kamery.',
    onvif_auth:'Usługa ONVIF odrzuciła logowanie. Sprawdź konto ONVIF i uprawnienia w kamerze.',
    onvif_response:'Kamera odpowiedziała w formacie, którego sonda nie rozpoznała.',
    onvif_fault:'Kamera odrzuciła operację ONVIF.',
    onvif_clock:'Kamera odrzuciła znacznik czasu logowania. Sprawdź zegar kamery i sondy.',
    onvif_no_media:'Kamera odpowiedziała przez ONVIF, ale nie podała dostępnego adresu usługi wideo.',
    onvif_timeout:'Kamera nie odpowiedziała na żądanie ONVIF w wyznaczonym czasie.',
    onvif_transport:'Sonda nie zestawiła połączenia z usługą ONVIF. Sprawdź port i tryb HTTPS.',
    onvif_unsupported:'Kamera nie obsługuje tej operacji ONVIF.',
    onvif_no_profile:'Kamera nie udostępniła przez ONVIF profilu z wideo.',
    onvif_no_stream:'Kamera nie podała przez ONVIF poprawnego adresu RTSP.',
    rtsp_unreachable:'ONVIF zwrócił adres strumienia, ale port RTSP jest niedostępny z sondy.',
    rtsp_response:'Nie udało się potwierdzić logowania RTSP. Sprawdź ścieżkę, port i metodę uwierzytelniania.',
};
function previewMessage(result){
    const text = previewMessages[result.detail] || previewMessages[result.outcome];
    const stage = [result.onvif_operation, result.onvif_http_status && 'HTTP '+result.onvif_http_status]
        .filter(Boolean).join(', ');
    return stage ? text+' ('+stage+')' : text;
}
const advice = {online:'Odebrano klatkę obrazu.',offline:'Sprawdź zasilanie kamery i połączenie z siecią.',auth_error:'Sprawdź dane logowania i odblokuj testy.',stream_error:'Sprawdź ścieżkę RTSP, strumień i zgodność kodeka.',unknown:'Poczekaj na pomiar lub sprawdź profil połączenia.'};
const byId=(kind,id)=>state[kind].find(x=>x.id===id);
const locationName=id=>byId('locations',id)?.name || 'Nieprzypisana / archiwum';
// Jedna sonda może obsługiwać też lokalizacje, w których nie stoi.
const probePlaces=p=>[p.location_id,...(p.extra_location_ids||[])].filter(id=>byId('locations',id));
const probeAt=id=>state.probes.find(p=>p.location_id===id)||state.probes.find(p=>(p.extra_location_ids||[]).includes(id));
const orgName=id=>byId('organizations',id)?.name || 'Klient zarchiwizowany';
const secondsAgo=iso=>iso?Math.max(0,Math.round((Date.now()-new Date(iso))/1000)):null;
const probeHeartbeatS=p=>p.system_health?.link?.heartbeat_s||60;
function countdownText(lastIso,intervalS){
    if(!lastIso||!intervalS)return '—';
    const remaining=intervalS-secondsAgo(lastIso);
    // Dane w panelu odświeżają się co 15 s, więc krótkie przekroczenie to nie awaria.
    return remaining>0?'za '+remaining+' s':remaining>-30?'lada chwila':'opóźniony o '+elapsedText(-remaining);
}
function elapsedText(s){
    return s<120?s+' s':s<7200?Math.floor(s/60)+' min':s<172800?Math.floor(s/3600)+' godz.':Math.floor(s/86400)+' dni';
}
const agoText=iso=>elapsedText(secondsAgo(iso))+' temu';
const ago=iso=>iso?`<span data-ago="${esc(iso)}" title="${esc(fmt(iso))}">${esc(agoText(iso))}</span>`:'jeszcze nie było';
// Licznik jest aktualizowany co sekundę wyłącznie przez zmianę textContent
// (tickCountdowns), bez przebudowy kart i bez zapytań API.
function countdown(lastIso,intervalS){
    const text=countdownText(lastIso,intervalS);
    if(text==='—')return text;
    return `<span data-countdown-from="${esc(lastIso)}" data-countdown-interval="${esc(intervalS)}">${esc(text)}</span>`;
}
function tickCountdowns(){
    if(!['dashboard','probes','devices'].includes(page))return;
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
        <p>IP: ${esc(p.lan_ip||'—')} · MAC: ${esc((p.mac_addresses||[]).join(', ')||'—')} · Wersja ${esc(p.software_version||'—')}</p>
        ${probeContact(p)}
        <p>Wyniki do wysłania: ${esc(p.system_health?.queue_pending??'—')}</p>
        ${usageLine(p.id)}`;
}
// Zużycie internetu: sonda liczy dane wymieniane z centralą. Obraz z kamer płynie tylko w sieci lokalnej.
const liveGbPerHour=0.42; // Zmierzone na kamerze 2688×1520 z lżejszym strumieniem, 13.12.2026.
const gigabyte=1e9;
const decimal=(value,digits)=>value.toLocaleString('pl-PL',{minimumFractionDigits:digits,maximumFractionDigits:digits});
function bytesText(n){
    if(n==null)return '—';
    if(n>=gigabyte)return decimal(n/gigabyte,2)+' GB';
    return n>=1e6?decimal(n/1e6,1)+' MB':Math.ceil(n/1e3)+' kB';
}
const internetBytes=d=>d?d.monitoring+d.preview:null;
const usageEarly=u=>u.measured_hours<72; // Godzina podglądu pierwszego dnia bardzo zawyża prognozę.
const usageOf=id=>(state.usage||[]).find(u=>u.probe_id===id);
// The last known numbers stay on screen when the central cannot read new ones.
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
function probeLoad(h){
    return [h.cpu_percent!=null&&'CPU '+Math.round(h.cpu_percent)+'%',h.ram_percent!=null&&'RAM '+Math.round(h.ram_percent)+'%',
        h.cpu_temp_c!=null&&'Temperatura '+Math.round(h.cpu_temp_c)+' °C',h.disk_free_mb!=null&&'Wolne miejsce '+(h.disk_free_mb/1024).toFixed(1)+' GB']
        .filter(Boolean).map(esc).join(' · ')||'Brak danych z urządzenia';
}
// Strażnik sieci: te same stany co na ekranie sondy (app/kernel/watchdog.py).
const netwatchPhases={ok:['ok','czuwa'],router_ok:['ok','czuwa; router odpowiada, więc łącze sondy działa'],unknown:['none','czeka, aż sonda połączy się z centralą'],
    no_program:['none','czeka na program sondy'],update_running:['ok','czeka na koniec aktualizacji'],router_unknown:['warn','router tej sieci nigdy nie odpowiedział; strażnik nie zadziała'],
    lost:['warn','sonda nie widzi routera; strażnik czeka'],reconnect:['warn','ponownie łączy sieć'],restart_network:['warn','restartuje obsługę sieci'],
    reboot:['warn','restartuje sondę'],reboot_held:['warn','restart sondy wstrzymany (najwyżej raz na 6 godzin)']};
const netwatchSteps={reconnect:'ponowne połączenie',restart_network:'restart sieci',reboot:'restart sondy'};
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
const checkLevels={ok:['Dobrze','ok'],warn:['Uwaga','warn'],bad:['Błąd','bad'],none:['Brak danych','info']};
// Same names and order as on the probe's own screen, so both can be compared by phone.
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
// --- Zakładka Sondy: jedno zdanie o stanie, a po otwarciu Stan albo Ekran sondy.
const probeUi={open:undefined,view:'state',adding:false,diagnostics:null,diagnosticsError:'',screen:null,screenError:'',expanded:new Set()};
const probeOnline=p=>p.status==='online'&&!p.token_revoked;
// Ta sama lista kontrolna bez dodatkowego zapytania, więc zwinięte sondy też mają swoje zdanie.
const probeDevices=p=>{const places=probePlaces(p);return state.devices.filter(d=>places.includes(d.location_id));};
const probeCameras=p=>probeDevices(p).filter(d=>d.is_active)
    .map(d=>({last:d.last_tested_at,hint:Boolean(d.last_tested_at)&&!['online','skipped_maintenance'].includes(d.status)}));
// O kamerach decyduje ta sama ocena co na ekranie Teraz, razem z brakiem świeżych pomiarów.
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
// Rozwinięte sekcje przetrwają odświeżenie strony co 15 s.
const fold=(key,title,html)=>`<details class="probe-fold" data-fold="${esc(key)}" ${probeUi.expanded.has(key)?'open':''}><summary id="fold-${esc(key)}" data-keep-focus>${esc(title)}</summary>${html}</details>`;
document.addEventListener('toggle',e=>{
    const key=e.target.dataset?.fold;
    if(key)probeUi.expanded[e.target.open?'add':'delete'](key);
},true);
function probeMenu(p,drained){
    const safe=[
        p.location_id?button('Kamery w lokalizacji','location-open',p.location_id):'',
        !p.token_revoked&&p.location_id&&!p.draining_at&&state.locations.length>1?button('Lokalizacje sondy','probe-locations',p.id):'',
        button('Zużycie internetu','probe-usage',p.id),
        button('Historia poleceń','commands',p.id),
        button('Aktualizacja programu','probe-update',p.id),
        !p.token_revoked&&p.location_id&&(!p.activated_at||drained)?button('Zmień przypisanie','assign-probe-v2',p.id):'',
    ].join('');
    const risky=[
        !p.token_revoked&&p.activated_at&&!p.draining_at?button('Wstrzymaj monitoring','drain-probe-v2',p.id):'',
        p.token_revoked?'':button('Unieważnij certyfikat','revoke-probe-v2',p.id,'danger'),
        button('Usuń sondę','archive-probe',p.id,'danger'),
    ].join('');
    return fold('menu:'+p.id,'Więcej',`<div class="actions">${safe}</div><div class="actions probe-risky">${risky}</div>`);
}
function probeState(p){
    const data=probeUi.diagnostics?.id===p.id?probeUi.diagnostics:null;
    const h=p.system_health||{},link=h.link||{},u=usageOf(p.id);
    const list=data?data.cameras:probeCameras(p);
    const checks=probeChecks(p,list);
    if(data?.certificate_until&&!p.token_revoked){
        const days=Math.floor((Date.parse(data.certificate_until)-Date.now())/86400000);
        checks.push({name:'Certyfikat',level:days<0?'bad':days<14?'warn':'ok',value:days<0?'Wygasł':`Ważny jeszcze ${days} dni`,hint:days<14?'Odnawia się sam 30 dni przed końcem. Sprawdź łączność sondy.':''});
    }
    const place=probeLocation(p);
    const tile=(label,value,foot)=>`<div class="stat"><div class="stat-top">${label}</div><div class="stat-number">${value}</div><div class="stat-foot">${foot}</div></div>`;
    const lasted=o=>{const s=(Date.parse(o.ended_at||new Date())-Date.parse(o.started_at))/1000;return s<120?Math.round(s)+' s':s<7200?Math.round(s/60)+' min':(s/3600).toFixed(1).replace('.',',')+' godz.';};
    const outages=data?.outages||[];
    const cameras=[...(data?.cameras||[])].sort((a,b)=>Boolean(b.hint)-Boolean(a.hint));
    const places=probePlaces(p);
    // Przy jednej lokalizacji nazwa w nagłówku byłaby powtórzeniem.
    const groups=places.map(id=>{
        const mine=cameras.filter(c=>(c.location_id||p.location_id)===id),theirs=state.recorders.filter(r=>r.location_id===id);
        if(places.length>1&&!mine.length&&!theirs.length)return `<h3>${esc(locationName(id))}</h3><p class="muted">Brak urządzeń.</p>`;
        return (places.length>1?`<h3>${esc(locationName(id))}</h3>`:'<h3>Kamery</h3>')
            +(mine.length?`<ul class="checks">${mine.map(cameraCheck).join('')}</ul>`:'<p class="muted">Brak aktywnych kamer.</p>')
            +(theirs.length?(places.length>1?'':'<h3>Rejestratory</h3>')+`<ul class="checks">${theirs.map(recorderCheck).join('')}</ul>`:'');
    }).join('');
    return `${probeOnline(p)?'':'<p class="note warn">Sonda nie odpowiada. Poniżej są ostatnie znane dane.</p>'}
        ${probeUi.diagnosticsError?`<p class="note warn">Nie udało się odczytać szczegółów: ${esc(probeUi.diagnosticsError)}</p>`:''}
        <div class="stats">
            ${tile('Kamery',`${place?.working||0} z ${place?.total||0}`,place?.total?'działa prawidłowo':'brak aktywnych kamer')}
            ${tile('Opóźnienie łącza',link.rtt_ms==null?'—':Math.round(link.rtt_ms)+' ms','między sondą a centralą')}
            ${tile('Temperatura',h.cpu_temp_c==null?'—':Math.round(h.cpu_temp_c)+' °C','procesor sondy')}
            ${tile('Internet dziś',u?.days.length?bytesText(internetBytes(u.today)||0):'—','dane wymienione z centralą')}
        </div>
        ${data?groups:'<h3>Kamery</h3><p class="muted">Wczytywanie…</p>'}
        <p class="facts-line">Następny test kamery: ${probeOnline(p)?nextCameraTest(p):'—'}</p>
        <h3>Sprawdzenie sondy</h3><ul class="checks">${checks.map(c=>`<li><span class="badge ${checkLevels[c.level][1]}">${checkLevels[c.level][0]}</span><strong>${esc(c.name)}</strong><span>${esc(c.value)}${c.hint?`<em>${esc(c.hint)}</em>`:''}</span></li>`).join('')}</ul>
        ${fold('outages:'+p.id,`Przerwy w łączności (${outages.length})`,outages.length?table(['Początek','Koniec','Czas trwania'],outages.map(o=>[esc(fmt(o.started_at)),o.ended_at?esc(fmt(o.ended_at)):'<strong class="red">trwa</strong>',esc(lasted(o))])):'<p>Nie zapisano żadnej przerwy.</p>')}
        ${fold('technical:'+p.id,'Dane techniczne',`<div class="facts"><p><span>Adres IP</span>${esc(p.lan_ip||'—')}</p><p><span>MAC</span>${esc((p.mac_addresses||[]).join(', ')||'—')}</p><p><span>Wersja programu</span>${esc(p.software_version||'—')}</p><p><span>Odrzucone wyniki</span>${esc(h.queue_rejected??'—')}</p></div>${usageLine(p.id)}`)}`;
}
const screenStyles=new Set(['dim','ok','warn','bad','title','head','frame','bar','infobar','okbar','warnbar','badbar']);
function probeScreen(p){
    if(!probeScreenSupported(p))return `<p class="note">Podgląd ekranu działa od wersji sondy 1.1.0${p.software_version?`, ta ma ${esc(p.software_version)}`:''}.</p>`;
    const shown=probeUi.screen?.id===p.id?probeUi.screen:null;
    const stopped=Date.now()>screenUntil;
    const status=stopped?'Podgląd zatrzymany po 5 minutach, aby nie zużywać internetu sondy.'
        :probeUi.screenError?'Nie udało się odczytać ekranu: '+esc(probeUi.screenError)
        :!shown?'Łączenie z sondą…'
        :!shown.lines.length?(probeOnline(p)?'Czekam na obraz z sondy…':'Sonda nie odpowiada, a centrala nie ma zapisanego obrazu.')
        :secondsAgo(shown.received_at)>15?`<strong class="red">Obraz nieaktualny</strong>, stan z ${esc(fmt(shown.received_at))}`
        :'Na żywo, odświeżono '+ago(shown.received_at);
    const lines=(shown?.lines||[]).map(line=>line.map(([text,style])=>`<span class="${screenStyles.has(style)?'screen-'+style:''}">${esc(text)}</span>`).join('')).join('\n');
    return `<p class="facts-line" role="status">${status}</p>${stopped?button('Oglądam dalej','probe-screen-resume',p.id,'primary'):''}${lines?`<pre class="probe-screen" tabindex="0" aria-label="Ekran sondy ${esc(p.name)}">${lines}</pre>`:''}`;
}
let screenLoading=false,screenUntil=0;
const screenLimit=5*60000; // Zapomniana karta nie może bez końca zużywać internetu sondy.
const onProbesPage=()=>/^#\/probes\b/.test(location.hash);
async function pollProbeScreen(){
    const p=page==='probes'&&$('#probe-screen')?openProbe():null;
    if(!p||document.hidden||screenLoading||probeUi.view!=='screen'||!probeScreenSupported(p))return;
    if(Date.now()>screenUntil)return drawProbeScreen();
    screenLoading=true;
    try{probeUi.screen={id:p.id,...await api(`/probes/${p.id}/screen`)};probeUi.screenError='';}
    catch(error){probeUi.screenError=error.message;}
    finally{screenLoading=false;}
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
    const view=(id,label)=>`<button type="button" class="secondary" data-action="probe-view" data-id="${id}" aria-pressed="${probeUi.view===id}">${label}</button>`;
    const body=opened?`<div class="probe-body"><div class="probe-views" role="group" aria-label="Widok sondy">${view('state','Stan')}${view('screen','Ekran sondy')}</div>
        ${probeUi.view==='screen'?`<div id="probe-screen" data-id="${esc(p.id)}">${probeScreen(p)}</div>`:probeState(p)}${probeMenu(p,drained)}</div>`:'';
    return `<article class="probe-card"><div class="probe-head"><div class="probe-title"><h3>${esc(p.name)} <span class="badge ${summary.level}">${esc(summary.word)}</span></h3>
        <span hidden>${esc([p.lan_ip,...(p.mac_addresses||[])].join(' '))}</span>
        <p>${esc(probePlaces(p).map(locationName).join(', ')||locationName(p.location_id))} · wersja ${esc(p.software_version||'—')}</p><p class="probe-summary">${summary.text}</p></div>
        <div class="actions">${main}<button type="button" class="secondary" data-action="probe-open" data-id="${esc(p.id)}" aria-expanded="${opened}">${opened?'Zwiń':'Szczegóły'}</button></div></div>${body}</article>`;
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
async function waitForPreview(id, current){
    const deadline = Date.now()+75000;
    while(current() && Date.now()<deadline){
        const result = await api('/camera-previews/'+id);
        if(result.state === 'completed') return result;
        await new Promise(resolve=>setTimeout(resolve,2000));
    }
    if(current()) throw new Error('Sonda nie zwróciła wyniku w wyznaczonym czasie.');
    return null;
}

function profileLabel(profile, index){
    const name = profile.name || 'Strumień '+(index+1);
    const resolution = profile.width && profile.height ? profile.width+' × '+profile.height : '';
    return [name, profile.codec, resolution, profile.fps && profile.fps+' kl./s',
        profile.bitrate_kbps && profile.bitrate_kbps+' kb/s'].filter(Boolean).join(' · ');
}

function parameterSummary(parameters){
    const values = [['Producent',parameters.manufacturer], ['Model',parameters.model],
        ['Firmware',parameters.firmware], ['Numer seryjny',parameters.serial_number]];
    return values.filter(([,value])=>value).map(([label,value])=>
        `<div class="detail-line"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('')
        + (parameters.profiles.length
            ? '<ul>'+parameters.profiles.map((profile,index)=>'<li>'+esc(profileLabel(profile,index))+'</li>').join('')+'</ul>'
            : '<p>Kamera nie zgłosiła profili wideo.</p>');
}

async function loadParameters(settings, current){
    const request = await api('/camera-previews','POST',{...settings,read_parameters:true});
    const result = await waitForPreview(request.id, current);
    if(result && !result.parameters) throw new Error(previewMessage(result));
    return result?.parameters;
}

function savedCameraConnection(device){
    const {id, location_id, ip_address, camera_profile, rtsp_port, rtsp_path,
        onvif_port, onvif_tls, username} = device;
    return {device_id:id, location_id, ip_address, camera_profile, rtsp_port, rtsp_path,
        onvif_port, onvif_tls, username};
}

async function chooseLiveStream(device){
    liveView?.abort();
    modal('Wybierz strumień · '+device.name,
        '<p id="camera-parameters-status" role="status">Sonda odczytuje dane ONVIF…</p>'
        + '<div id="camera-parameters-content"></div>'
        + '<div class="modal-actions"><button type="button" class="secondary" data-action="close">Zamknij</button>'
        + '<button type="button" class="primary" id="start-camera-live">Otwórz podgląd</button>'
        + '</div>');
    const content = $('#camera-parameters-content');
    const status = $('#camera-parameters-status');
    const current = ()=>content.isConnected && $('#modal').open;
    $('#start-camera-live').addEventListener('click',()=>{
        showLive(device, content.querySelector('[name="profile_token"]')?.value || null);
    });
    try {
        const parameters = await loadParameters(savedCameraConnection(device), current);
        if(!parameters || !current()) return;
        const profiles = parameters.profiles.map((profile,index)=>({id:profile.token,name:profileLabel(profile,index)}));
        content.innerHTML = profiles.length ? selectField('Strumień','profile_token',profiles,profiles[0].id) : '';
        status.textContent = profiles.length ? '' : 'Kamera nie zgłosiła profili. Podgląd użyje ustawienia domyślnego.';
    } catch(error) {
        if(current()) status.textContent = error.message;
    }
}

// Podgląd na żywo: jedno okno ma jeden wyłącznik (liveView), wspólny dla wszystkich kamer w siatce.
const liveGridSize=4, liveMinutes=5;
let liveView=null;
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
function openLiveWindow(title,tiles,extra=''){
    liveView?.abort();
    const view=new AbortController();
    // Sonda ma limit podglądów, więc nowe ruszają dopiero po zwolnieniu poprzednich.
    view.freed=Promise.allSettled(liveView?.players||[]);
    view.players=[];
    liveView=view;
    modal(title,`<div class="live-grid${tiles.length>1?' many':''}">${tiles.map(device=>`<figure class="live-tile">
            <canvas hidden role="img" aria-label="${esc('Obraz na żywo: '+device.name)}"></canvas>
            <p role="status">Sonda łączy się z kamerą…</p><figcaption>${esc(device.name)}</figcaption></figure>`).join('')}</div>
        <div class="note warn live-ask" hidden><p>Oglądasz dalej? Podgląd zatrzyma się za 30 s.</p>
            <button type="button" class="primary">Oglądam dalej</button></div>
        <div class="modal-actions">${extra}<button type="button" class="secondary" data-action="close">Zamknij</button></div>`);
    const dialog=$('#modal');
    dialog.classList.toggle('live-wide',tiles.length>1);
    dialog.addEventListener('close',()=>{view.abort();if(!dialog.open)dialog.classList.remove('live-wide');},{once:true});
    return view;
}
function askStillWatching(view,renew){
    const ask=$('#modal-body .live-ask');
    let timer;
    const arm=()=>{timer=setTimeout(()=>{ask.hidden=false;timer=setTimeout(()=>{
        view.abort();
        ask.querySelector('p').textContent='Podgląd zatrzymany po '+liveMinutes+' minutach.';
        ask.querySelector('button').textContent='Wznów';
    },30000);},liveMinutes*60000);};
    ask.querySelector('button').addEventListener('click',()=>{
        clearTimeout(timer);
        if(view.signal.aborted)return renew();
        ask.hidden=true;
        view.renewals=(view.renewals||0)+1;
        arm();
    });
    view.signal.addEventListener('abort',()=>clearTimeout(timer));
    arm();
}
function playLive(view,tile,device,profileToken=null){
    view.players.push(runLive(view,tile,device,profileToken));
}
async function runLive(view,tile,device,profileToken){
    const canvas=tile.querySelector('canvas'),status=tile.querySelector('p');
    const running=()=>!view.signal.aborted;
    const path=id=>'/camera-previews/'+encodeURIComponent(id);
    const leave=id=>id&&api(path(id)+'/watch','DELETE').catch(()=>{});
    const open=async()=>(await api('/devices/'+device.id+'/live','POST',profileToken?{profile_token:profileToken}:undefined)).id;
    let id=null,version=0,renewals=0,reopened=0,lost=0,expires=Date.now()+45000;
    const say=text=>{status.textContent=text;status.hidden=!text;};
    try{
        await view.freed;
        if(!running())return;
        id=await open();
        while(running()){
            if(document.hidden){await pause(500);continue;} // Ukryta karta nie pobiera obrazu.
            if(renewals!==(view.renewals||0)){
                // Nowy podgląd przed zamknięciem starego, więc sonda nie przerywa strumienia.
                const previous=id;
                id=await open();version=0;renewals=view.renewals;
                leave(previous);
            }
            const response=await fetch('/api/v1'+path(id)+'/frame?after='+version,
                {credentials:'same-origin',cache:'no-store',signal:view.signal}).catch(()=>null);
            if(!running())break;
            if(!response){ // Chwilowy brak sieci nie kończy podglądu.
                if(++lost>5){say('Brak połączenia z centralą. Zamknij okno i spróbuj ponownie.');break;}
                await pause(2000);continue;
            }
            lost=0;
            if(response.status===200){
                const next=Number(response.headers.get('X-Frame-Version'));
                const image=await createImageBitmap(await response.blob());
                if(!running())break;
                canvas.width=image.width;canvas.height=image.height;
                canvas.getContext('2d').drawImage(image,0,0);
                image.close();
                version=next;reopened=0;expires=Date.now()+15000;
                canvas.hidden=false;say('');
            }else if(response.status===404&&reopened<3){
                reopened++;await pause(1000*reopened);
                if(!running())break;
                id=await open();version=0;expires=Date.now()+45000;
            }else{
                const result=await api(path(id)+'/watch','POST');
                if(result.state==='completed'){
                    say(result.outcome==='online'?'Podgląd zakończony.':previewMessage(result));
                    break;
                }
                if(Date.now()>expires){say('Sonda nie przesyła obrazu. Zamknij okno i spróbuj ponownie.');break;}
                if(response.status!==204)await pause(1000);
            }
        }
    }catch(error){
        if(running())say(error.message);
    }finally{
        await leave(id);
    }
}
function showLive(device,profileToken=null){
    const other=device.camera_profile==='onvif'?`<button type="button" class="quiet" data-action="live-stream" data-id="${esc(device.id)}">Inny strumień</button>`:'';
    const view=openLiveWindow('Podgląd na żywo · '+device.name,[device],other);
    playLive(view,$('#modal-body .live-tile'),device,profileToken);
    askStillWatching(view,()=>showLive(device,profileToken));
}
const liveCameras=id=>state.devices.filter(d=>d.location_id===id&&d.is_active&&!d.auth_suspended_at);
function showLiveGrid(locationId,first=0){
    const cameras=liveCameras(locationId);
    if(first>=cameras.length)first=0;
    const shown=cameras.slice(first,first+liveGridSize);
    const next=first+liveGridSize<cameras.length?first+liveGridSize:0;
    const range=cameras.length>liveGridSize?` (${first+1}–${first+shown.length} z ${cameras.length})`:'';
    const view=openLiveWindow('Podgląd · '+locationName(locationId)+range,shown,
        cameras.length>liveGridSize?'<button type="button" class="primary" id="live-next">Następne kamery</button>':'');
    const tiles=document.querySelectorAll('#modal-body .live-tile');
    shown.forEach((device,i)=>playLive(view,tiles[i],device));
    $('#live-next')?.addEventListener('click',()=>showLiveGrid(locationId,next));
    askStillWatching(view,()=>showLiveGrid(locationId,first));
}
// Ten sam stan i te same słowa co na ekranie Teraz (locationHealth), z powodem w podpowiedzi.
// Wiersz lokalizacji (Teraz i Lokalizacje): jeden wiersz na lokalizację, najpilniejsze na górze. Szczegóły są po otwarciu lokalizacji.
const overviewLevels=[
    {id:'fault',label:'Awarie',one:'Awaria',color:'red'},{id:'warning',label:'Uwaga',one:'Uwaga',color:'yellow'},
    {id:'setup',label:'Do dokończenia',one:'Do dokończenia',color:'blue'},{id:'ok',label:'Działa',one:'Działa',color:'green'},
];
const overviewPage=50;
let overviewFilter='',overviewSearch='',overviewLimit=overviewPage;
const nowPage=8;let nowAll=false;const nowOpen=new Set();
const cameraFaults={offline:'brak łączności',auth_error:'błędne hasło',stream_error:'brak obrazu'};
function plural(n,one,few,many){
    const tens=n%100,unit=n%10;
    return n+' '+(n===1?one:unit>=2&&unit<=4&&(tens<12||tens>14)?few:many);
}
function nameList(items){
    return items.slice(0,2).map(d=>d.name).join(', ')+(items.length>2?` i ${items.length-2} więcej`:'');
}
const probeIssueText={clock_skew:'zegar jest rozregulowany, testy wstrzymane',disk_low:'kończy się miejsce na dysku',
    queue_backlog:'zalega dużo niewysłanych wyników',queue_quarantine:'część wyników odrzucona',queue_full:'kolejka wyników jest pełna',
    cycle_overdue:'testy nie nadążają za odstępem',cpu_hot:'przegrzewa się'};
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
function overviewList(health){
    const query=overviewSearch.trim().toLowerCase();
    const matching=health.filter(x=>(!overviewFilter||x.level===overviewFilter)
        &&(!query||[x.location.name,orgName(x.location.organization_id),x.location.address||''].join(' ').toLowerCase().includes(query)));
    if(!matching.length)return '<p class="note">Żadna lokalizacja nie pasuje do wyszukiwania lub filtra.</p>';
    const left=matching.length-overviewLimit;
    return `<div class="overview-list">${matching.slice(0,overviewLimit).map(overviewRow).join('')}</div>`
        +(left>0?`<div class="actions">${button('Pokaż więcej ('+left+')','overview-more')}</div>`:'');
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
    const shown=nowAll?problems:problems.slice(0,nowPage);
    const quiet=level=>{const items=health.filter(x=>x.level===level);if(!items.length)return '';const open=nowOpen.has(level);
        return `<button type="button" class="now-fold" data-action="now-fold" data-id="${level}" aria-expanded="${open}">${stateMark(level)} <span>${esc(plural(items.length,'lokalizacja','lokalizacje','lokalizacji'))} · ${open?'zwiń':'pokaż'}</span></button>`
            +(open?`<div class="overview-list">${items.map(overviewRow).join('')}</div>`:'');};
    return `<section class="overview-summary ${color}"><div><h2>${esc(title)}</h2>
        <p>Działa ${count('ok')} z ${plural(health.length,'lokalizacji','lokalizacji','lokalizacji')} · ${working} z ${plural(total,'kamery','kamer','kamer')}</p></div></section>
        ${shown.length?`<div class="now-list">${shown.map(item=>nowCard(item)).join('')}</div>`:''}
        ${problems.length>shown.length?`<button type="button" class="now-fold" data-action="now-all">+ ${problems.length-shown.length} kolejnych · pokaż wszystkie</button>`:''}
        ${quiet('setup')}${quiet('ok')}
        <div id="dashboard-widgets" class="now-widgets" role="region" aria-label="Centrala"></div>
        ${sdk.hasPage('incidents')?`<p class="now-links"><button type="button" class="quiet" data-nav="incidents">Wszystkie incydenty i historia →</button></p>`:''}`;
}
// One problem location: what is wrong, since when, who took it, and the two things to do.
// here: the card heads the location's own page, so it skips the name and the way in.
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
// Każdy stan ma własny kształt, nie tylko kolor (WCAG 1.4.1): kwadrat, trójkąt, kółko, kółko przerywane.
function stateMark(level,word){const meta=overviewLevels.find(x=>x.id===level);return `<span class="state-mark ${level}"><i aria-hidden="true"></i>${esc(word||meta.one)}</span>`;}
// --- Strona lokalizacji (etap C): wszystko o jednym miejscu, w zakładkach. Adres: #/location/<id>/<zakładka>.
const place={id:'',tab:'kamery',history:null,focus:''};
const recorderTitle=r=>/^rejestrator/i.test(r.name)?r.name:'Rejestrator '+r.name;
function placeTabs(id){
    const cameras=state.devices.filter(d=>d.location_id===id),recorders=state.recorders.filter(r=>r.location_id===id);
    return [['kamery','Kamery',cameras.length],['sonda','Sonda',0],recorders.length?['rejestrator',recorders.length>1?'Rejestratory':'Rejestrator',recorders.length]:null,
        sdk.hasPage('reports')||sdk.hasPage('incidents')?['historia','Historia i SLA',0]:null,sdk.isAdmin()?['ustawienia','Ustawienia',0]:null].filter(Boolean);
}
function locationPage(){
    const loc=byId('locations',place.id);
    if(!loc)return empty('Nie ma takiej lokalizacji','Mogła zostać zarchiwizowana albo nie masz do niej dostępu.','Wszystkie lokalizacje','place-back');
    const cameras=state.devices.filter(d=>d.location_id===loc.id);
    const health=locationHealth(loc,probeAt(loc.id),cameras);
    const tabs=placeTabs(loc.id);
    if(!tabs.some(([id])=>id===place.tab))place.tab='kamery';
    sdk.heading?.(loc.name,[orgName(loc.organization_id),loc.address].filter(Boolean).join(' · '));
    const card=health.level==='fault'||health.level==='warning'?nowCard(health,true)
        :`<section class="place-state ${health.level}"><h2><span class="hidden-title">Stan lokalizacji: </span>${stateMark(health.level)}</h2><p>${esc(health.reason||(health.total?`Działa ${health.working} z ${plural(health.total,'kamery','kamer','kamer')}`:''))}</p>
            ${liveCameras(loc.id).length>1?`<div class="actions">${button('Podgląd wszystkich kamer','live-grid',loc.id)}</div>`:''}</section>`;
    const tabList=`<nav class="place-tabs" aria-label="Części lokalizacji">${tabs.map(([id,label,count])=>
        `<button type="button" class="place-tab" aria-current="${place.tab===id?'page':'false'}" data-action="place-tab" data-id="${id}">${esc(label)}${count?` <span class="place-count">${count}</span>`:''}</button>`).join('')}</nav>`;
    const title=tabs.find(([id])=>id===place.tab)[1];
    const panel={kamery:placeCameras,sonda:placeProbe,rejestrator:placeRecorders,historia:placeHistory,ustawienia:placeSettings}[place.tab](loc);
    return `${card}${tabList}<section id="place-panel" aria-labelledby="place-panel-title"><h2 id="place-panel-title" class="hidden-title">${esc(title)}</h2>${panel}</section>`;
}
// Kamery: najpierw te z problemem. Na wierzchu tylko to, co potrzebne co dzień; reszta w „Szczegóły”.
function cameraWord(d){
    if(!d.is_active)return ['setup','Wyłączona'];
    if(d.auth_suspended_at)return ['warning','Testy wstrzymane'];
    if(d.stale)return ['warning',d.last_tested_at?'Brak świeżych danych':'Czeka na test'];
    if(cameraFaults[d.status])return ['fault',cameraFaults[d.status][0].toUpperCase()+cameraFaults[d.status].slice(1)];
    return d.status==='online'?['ok','Działa']:['warning','Nieustalony'];
}
function placeCameras(loc){
    const order={fault:0,warning:1,setup:3,ok:2};
    const cameras=state.devices.filter(d=>d.location_id===loc.id).map(d=>[cameraWord(d),d])
        .sort((a,b)=>order[a[0][0]]-order[b[0][0]]||a[1].name.localeCompare(b[1].name,'pl',{numeric:true}));
    const add=sdk.isAdmin()?`<div class="actions">${button('+ Dodaj kamerę','new-device','','secondary')}</div>`:'';
    if(!cameras.length)return empty('Brak kamer','Dodaj kamerę albo zaimportuj ją z rejestratora.',sdk.isAdmin()?'Dodaj kamerę':'',sdk.isAdmin()?'new-device':'');
    return `<div class="place-list">${cameras.map(([word,d])=>placeCamera(d,word)).join('')}</div>${add}`;
}
function placeCamera(d,[level,word]){
    const profile=cameraProfiles.find(p=>p.id===d.camera_profile)?.name||'RTSP';
    const port=d.camera_profile==='onvif'?d.onvif_port:d.rtsp_port;
    const advice=level==='fault'||level==='warning'?(d.auth_suspended_at?'Testy wstrzymane po błędnym logowaniu. Popraw hasło i odblokuj.'
        :d.stale?'Czekamy na aktualny pomiar z sondy.':previewMessages[d.status]||''):'';
    const interval=cameraInterval(d);
    const details=`<div class="facts"><p><span>Adres</span>${esc(d.ip_address)}:${esc(port)}</p><p><span>Sposób połączenia</span>${esc(profile)}</p>
        <p><span>Ostatni test</span>${esc(fmt(d.last_tested_at))}</p>${d.is_active?`<p><span>Kolejny test</span>${countdown(d.last_tested_at,interval)}</p>`:''}</div>${recordingLine(d)}
        <div class="actions">${button('Historia pomiarów','history',d.id)}${sdk.isAdmin()?button('Edytuj','edit-device',d.id,'quiet'):''}${sdk.isAdmin()&&d.auth_suspended_at?button('Odblokuj','unfreeze',d.id):''}</div>
        ${sdk.isAdmin()?`<div class="actions place-risky">${button('Usuń kamerę','remove-device',d.id,'danger')}</div>`:''}`;
    return `<article class="place-item ${level}"><div class="place-item-head"><div><h3>${esc(d.name)}</h3>
        <p>${stateMark(level,word)} · ${d.last_tested_at?'test '+esc(agoText(d.last_tested_at)):'bez pomiaru'}</p>
        ${advice?`<p class="advice">${esc(advice)}</p>`:''}</div>
        <div class="actions">${d.is_active&&!d.auth_suspended_at?button('Podgląd','live',d.id):''}${d.is_active?button('Testuj','test-device',d.id):''}</div></div>
        ${fold('cam:'+d.id,'Szczegóły',details)}</article>`;
}
function placeProbe(loc){
    const p=probeAt(loc.id);
    if(!p)return `<p class="note">${sdk.isAdmin()?'Ta lokalizacja nie ma sondy. Dodaj ją w Ustawienia → Sondy albo przypisz istniejącą sondę do tej lokalizacji.':'Ta lokalizacja nie ma jeszcze sondy.'}</p>`;
    if(!sdk.isAdmin())return locationConnection(loc.id);
    const drained=p.drained_at&&Date.now()-Date.parse(p.drained_at)<180000;
    const summary=probeSummary(p);
    return `<section class="place-probe"><h2>${esc(p.name)} <span class="badge ${summary.level}">${esc(summary.word)}</span></h2>
        <p class="probe-summary">${summary.text}</p>${p.location_id===loc.id?'':`<p class="muted">Sonda stoi w: ${esc(locationName(p.location_id))}</p>`}
        ${probeOnline(p)?`<div class="actions">${button('Testuj teraz','run-tests',p.id,'primary')}${button('Ekran sondy','place-probe-screen',p.id)}</div>`:''}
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
function deviceCard(d){
    const status = !d.is_active ? 'unknown' : d.auth_suspended_at ? 'skipped_auth_frozen' : d.stale ? 'unknown' : d.status;
    const profile = cameraProfiles.find(profile=>profile.id===d.camera_profile)?.name || 'RTSP';
    const port = d.camera_profile === 'onvif' ? d.onvif_port : d.rtsp_port;
    const message = d.auth_suspended_at ? 'Testy wstrzymane po błędnym logowaniu. Wymagane ręczne odblokowanie.'
        : d.stale ? 'Czekamy na aktualny pomiar z sondy.' : advice[d.status];
    const interval = cameraInterval(d);
    const schedule = d.is_active
        ? `<p>Kolejny test: ${countdown(d.last_tested_at,interval)} · Odstęp: ${interval?esc(interval)+' s':'—'}</p>` : '';
    return `<article class="device-card">
        <div class="device-card-header"><div><h3>${esc(d.name)}</h3>
        <div class="address">${esc(d.ip_address)}:${port} · ${esc(profile)}</div></div>
        ${badge(status,!d.is_active?'Wyłączona':d.stale&&!d.auth_suspended_at?'Brak świeżych danych':null)}</div>
        <div class="device-card-body"><p>${esc(locationName(d.location_id))}</p>
        <p>Ostatni test: ${esc(fmt(d.last_tested_at))}</p>${schedule}${recordingLine(d)}<p class="advice">${esc(message)}</p></div>
        <div class="actions">
        ${d.is_active && !d.auth_suspended_at ? button('Podgląd na żywo','live',d.id) : ''}
        ${button('Testuj teraz','test-device',d.id)}${button('Historia','history',d.id)}
        ${button('Edytuj','edit-device',d.id,'quiet')}
        ${d.auth_suspended_at?button('Odblokuj','unfreeze',d.id):''}
        ${button('Usuń kamerę','remove-device',d.id,'quiet')}</div></article>`;
}
const diskStates = {0:'Brak dysku',1:'Niesformatowany',2:'Formatowanie',3:'Sprawny',
    4:'Uśpiony',5:'Błąd dysku',6:'W trakcie przełączenia',7:'Odłączony'};
const stateLabel = (codes,code)=>codes[code] || (code==null?'Brak danych':'Kod '+code);
const diskCapacity = mb=>mb==null?'—':new Intl.NumberFormat('pl-PL').format(mb)+' MB';
const answerLevels={ok:'green',warn:'yellow',bad:'red',unknown:'blue'};
const problemTexts=(recorder,cause)=>recorder.problems.filter(x=>x.cause===cause).map(x=>x.text).join('; ');
const channelCamera=channel=>state.devices.find(d=>d.id===channel.device_id);
const channelName=channel=>channelCamera(channel)?.name||channel.name||'Kanał '+channel.channel;
const channelNames=channels=>{
    const names=channels.slice(0,3).map(channelName).join(', ');
    return channels.length>3?names+' i '+(channels.length-3)+' więcej':names;
};
const daysBack=day=>Math.max(0,Math.floor((Date.now()-Date.parse(day))/86400000));
function recordingAnswer(recorder){
    const watched=recorder.channels.filter(x=>x.state!=='unwatched');
    const having=name=>watched.filter(x=>x.state===name);
    if(!watched.length)return ['unknown',recorder.channels.length?'Żaden kanał nie jest pilnowany':'Brak danych o kanałach'];
    if(having('stopped').length)return ['bad','Nie nagrywa: '+channelNames(having('stopped'))];
    if(having('unknown').length)return ['unknown',`Brak danych dla ${having('unknown').length} z ${plural(watched.length,'kanału','kanałów','kanałów')}`];
    if(having('quiet').length)return ['warn','Brak świeżego nagrania: '+channelNames(having('quiet'))];
    return ['ok',recorder.recording_mode==='motion'?`Nagrywa na ruch: ${plural(watched.length,'kanał','kanały','kanałów')}`:`Nagrywa ${watched.length} z ${plural(watched.length,'kanału','kanałów','kanałów')}`];
}
function diskAnswer(recorder){
    const failed=problemTexts(recorder,'disk_failed'),smart=problemTexts(recorder,'disk_smart');
    if(failed)return ['bad',failed];
    if(smart)return ['warn','Ostrzeżenie SMART, '+smart];
    if(recorder.status!=='online'||!recorder.disks)return ['unknown','Brak danych o dysku'];
    const present=recorder.disks.filter(d=>d.status_code!==0);
    if(!present.length)return ['unknown','Zapis poza lokalnymi dyskami'];
    if(present.some(d=>d.status_code==null))return ['unknown','Rejestrator nie podał stanu dysku'];
    // 3 = normal, 4 = asleep; only these two are known to be healthy.
    const unsure=present.find(d=>![3,4].includes(d.status_code));
    if(unsure)return ['unknown',`Dysk ${unsure.id} w nieustalonym stanie (kod ${unsure.status_code})`];
    const states=[...new Set(present.map(d=>d.smart_status||'brak danych'))].join(', ');
    return ['ok',`${plural(present.length,'dysk sprawny','dyski sprawne','dysków sprawnych')} · SMART: ${states}`];
}
function playbackAnswer(recorder){
    const failed=problemTexts(recorder,'playback_failed');
    if(failed)return ['bad',failed];
    const watched=recorder.channels.filter(x=>x.state!=='unwatched'),tested=watched.filter(x=>x.playback_at&&Date.now()-Date.parse(x.playback_at)<86400000);
    const bad=tested.filter(x=>x.playback_state==='failed');
    if(bad.length)return ['warn','Nie udało się odtworzyć: '+channelNames(bad)];
    const good=tested.filter(x=>x.playback_state==='ok');
    if(good.length){
        const last=good.map(x=>x.playback_at).sort().at(-1);
        return ['ok',`Odtworzono próbnie ${good.length} z ${plural(watched.length,'kanału','kanałów','kanałów')}, ostatnio ${agoText(last)}`];
    }
    if(tested.some(x=>x.playback_state==='unavailable'))return ['unknown','Rejestrator nie udostępnił nagrania do próby'];
    return ['unknown',watched.length?'Czeka na pierwszą próbę':'Brak danych'];
}
function daysText(recorder){
    const known=recorder.channels.filter(x=>x.state!=='unwatched'&&x.oldest_day);
    if(!known.length)return '';
    const shortest=known.reduce((a,b)=>a.oldest_day>b.oldest_day?a:b);
    const holes=Math.max(...known.map(x=>x.missing_days||0));
    const short=recorder.problems.some(x=>x.cause==='retention_short');
    return `<p class="${short?'yellow':''}">Nagrania sięgają ${plural(daysBack(shortest.oldest_day),'dzień','dni','dni')} wstecz${recorder.min_days?' (wymagane: '+esc(recorder.min_days)+')':''}${holes?', brakuje '+plural(holes,'dnia','dni','dni'):''}</p>`;
}
function clockText(recorder){
    const skew=recorder.clock_skew_s;
    return Math.abs(skew||0)>60?`<p class="yellow">Zegar rejestratora ${skew>0?'spieszy się':'spóźnia się'} o ${esc(elapsedText(Math.abs(skew)))}. Godziny na nagraniach są błędne.</p>`:'';
}
// [stan plakietki, słowo, poziom na skali lokalizacji]
function recorderWord(recorder,answers=[recordingAnswer(recorder),diskAnswer(recorder),playbackAnswer(recorder)]){
    const statuses={auth_error:['auth_error','Błąd logowania','fault'],unreachable:['offline','Brak połączenia','fault'],
        stale:['unknown','Brak świeżego odczytu','warning'],pending:['unknown','Czeka na odczyt','setup'],unconfigured:['unknown','Brak danych logowania','setup']};
    if(recorder.status!=='online')return statuses[recorder.status]||['unknown','Stan nieustalony','warning'];
    const levels=answers.map(([level])=>level);
    if(recorder.problems.some(x=>x.severity==='critical')||levels.includes('bad'))return ['offline','Awaria','fault'];
    if(recorder.problems.length||levels.includes('warn'))return ['auth_error','Uwaga','warning'];
    return levels.includes('unknown')?['unknown','Niepełne dane','warning']:['online','Działa','ok'];
}
const recorderBadge=(recorder,answers)=>{const [status,word]=recorderWord(recorder,answers);return badge(status,word);};
function recorderCard(recorder){
    const answers=[recordingAnswer(recorder),diskAnswer(recorder),playbackAnswer(recorder)];
    const rows=['Nagrywanie','Dysk','Odtwarzanie'].map((title,i)=>`<li><span class="${answerLevels[answers[i][0]]}" aria-hidden="true">●</span>
        <span><strong>${title}</strong>${esc(answers[i][1])}</span></li>`).join('');
    const other=recorder.problems.filter(x=>x.cause==='recorder_no_data').map(x=>`<p class="yellow">${esc(x.title)}. ${esc(x.text)}</p>`).join('');
    const gone=problemTexts(recorder,'disk_failed').includes('zniknął');
    return `<article class="device-card recorder-card">
        <div class="device-card-header"><div><h3>${esc(recorderTitle(recorder))}</h3>
        <div class="address">${esc(recorder.ip_address)}:${esc(recorder.onvif_port)}${recorder.model?' · '+esc(recorder.model):''}</div></div>
        ${recorderBadge(recorder,answers)}</div>
        <div class="device-card-body">
        <ul class="recorder-answers">${rows}</ul>${daysText(recorder)}${clockText(recorder)}${other}
        <p>Ostatni odczyt: ${recorder.last_checked_at?ago(recorder.last_checked_at):'jeszcze nie było'}</p></div>
        <div class="actions">${importable(recorder).length?button(`Importuj kamery (${importable(recorder).length})`,'recorder-import',recorder.id,'primary'):''}
        ${recorder.channels.length?button('Kanały','recorder-channels',recorder.id):''}
        ${gone?button('Przyjmij obecne dyski','recorder-accept-disks',recorder.id):''}
        ${button('Odczytaj dane','inspect-recorder',recorder.id)}
        ${button('Edytuj','edit-recorder',recorder.id,'quiet')}
        ${button('Usuń rejestrator','remove-recorder',recorder.id,'quiet')}</div></article>`;
}
function recorderCheck(recorder){
    const answers=[recordingAnswer(recorder),diskAnswer(recorder),playbackAnswer(recorder)];
    return `<li>${recorderBadge(recorder,answers)}<strong>${esc(recorder.name)}</strong><span>${esc(answers[0][1])}<em>Dysk: ${esc(answers[1][1])}</em></span></li>`;
}
// Import: nazwy i adresy zna rejestrator, haseł nie podaje.
const importable=recorder=>{
    const known=new Set(state.devices.filter(d=>d.location_id===recorder.location_id).map(d=>d.ip_address));
    const times=address=>recorder.channels.filter(x=>x.address===address).length;
    return recorder.channels.filter(x=>x.address&&!x.device_id&&!known.has(x.address)&&times(x.address)===1);
};
async function showImport(id){
    const opened=Date.now();
    modal('Importuj kamery','<p id="import-wait" role="status">Sonda odczytuje listę kamer z rejestratora. To może potrwać do dwóch minut…</p><p class="muted">Możesz zamknąć to okno i wrócić później przyciskiem „Importuj kamery” przy rejestratorze.</p>');
    const wait=$('#import-wait');
    let recorder;
    while(true){
        state.recorders=await api('/recorders');
        if(!wait.isConnected||!$('#modal').open)return;
        recorder=byId('recorders',id);
        if(!recorder)return $('#modal').close();
        if(recorder.channels.length)break;
        const refused={auth_error:'Rejestrator odrzucił logowanie. Popraw konto w edycji rejestratora.',unconfigured:'Wpisz konto rejestratora w jego edycji.'}[recorder.status];
        if(refused){wait.textContent=refused;return;}
        if(recorder.status==='online'){wait.textContent='Ten rejestrator nie podał listy kamer. Na razie działa to z rejestratorami BCS Point. Dodaj kamery ręcznie.';return;}
        if(Date.now()-opened>300000){wait.textContent='Sonda nadal nie odczytała rejestratora. Sprawdź adres rejestratora i sondę.';return;}
        await pause(5000);
    }
    state.devices=await api('/devices');
    if(!wait.isConnected||!$('#modal').open)return;
    const channels=importable(recorder),left=recorder.channels.filter(x=>!x.device_id&&!channels.includes(x)).length;
    if(!channels.length){
        modal('Importuj kamery · '+recorder.name,`<p>Nie ma kamer do dodania. ${left?'Pozostałe kanały mają kamerę już zapisaną w systemie albo wspólny adres. Powiąż je w oknie Kanały.':'Wszystkie są już w systemie.'}</p>`);
        return;
    }
    modal('Importuj kamery · '+recorder.name,`<form id="import-form">
        <p>Wpisz konto kamer. Rejestrator nie podaje haseł, więc trzeba je wpisać raz dla wszystkich. Sonda najpierw sprawdzi jedną kamerę.</p>
        <div class="field-grid">${field('Użytkownik kamer','username','admin','text','',true)}${field('Hasło kamer','password','','password','',true)}</div>
        <ul class="import-list">${channels.map(x=>`<li data-channel="${esc(x.channel)}">
            <label class="check-label"><input type="checkbox" name="take" aria-label="Dodaj kamerę z kanału ${esc(x.channel)}" ${x.online===false?'':'checked'}></label>
            <div><input name="name" aria-label="Nazwa kamery z kanału ${esc(x.channel)}" maxlength="200" value="${esc(x.name||'Kamera '+x.channel)}">
                <p>Kanał ${esc(x.channel)} · ${esc(x.address)}${x.online===false?' · <span class="red">rejestrator jej nie widzi</span>':''}</p>
                <details><summary>Inne konto tej kamery</summary><div class="field-grid"><input name="own-username" aria-label="Użytkownik kamery z kanału ${esc(x.channel)}" placeholder="Użytkownik" autocomplete="off"><input name="own-password" type="password" aria-label="Hasło kamery z kanału ${esc(x.channel)}" placeholder="Hasło" autocomplete="new-password"></div></details>
                <p class="import-state" role="status"></p></div></li>`).join('')}</ul>
        ${left?`<p class="muted">Pominięte kanały: ${left}. Ich kamery są już w systemie albo mają wspólny adres.</p>`:''}
        <p id="import-result" role="alert"></p>
        <div class="modal-actions"><button type="button" class="secondary" data-action="close">Zamknij</button><button type="submit" class="primary">Sprawdź i dodaj</button></div></form>`);
    const form=$('#import-form');
    form.addEventListener('submit',event=>{event.preventDefault();runImport(form,recorder,channels);});
}
async function runImport(form,recorder,channels){
    const result=$('#import-result'),submit=$('button[type="submit"]',form);
    const current=()=>form.isConnected&&$('#modal').open;
    const rows=channels.map(channel=>({channel,row:$(`[data-channel="${channel.channel}"]`,form)})).filter(x=>!x.row.dataset.done&&$('[name="take"]',x.row).checked);
    if(!rows.length){result.textContent='Zaznacz co najmniej jedną kamerę.';return;}
    const common={username:form.elements.namedItem('username').value.trim(),password:form.elements.namedItem('password').value};
    submit.disabled=true;result.textContent='';
    let trusted=false,stopped=false;
    for(const {channel,row} of rows){
        const note=$('.import-state',row),own=$('[name="own-username"]',row).value.trim(),ownPassword=$('[name="own-password"]',row).value;
        const tell=(text,color='')=>{note.textContent=text;note.className='import-state '+color;};
        if(Boolean(own)!==Boolean(ownPassword)){tell('Wpisz razem użytkownika i hasło tej kamery.','red');continue;}
        const account=own?{username:own,password:ownPassword}:common;
        let sent=false;
        try{
            tell('Sonda szuka kamery…');
            const base={location_id:recorder.location_id,ip_address:channel.address};
            const search=await api('/camera-previews/discover','POST',base);
            const found=await waitForPreview(search.id,current);
            if(!current())break;
            const onvif=(found?.connections||[]).find(x=>x.protocol==='onvif');
            if(!onvif){tell((found?.connections||[]).length?'Kamera odpowiada, ale bez ONVIF. Dodaj ją ręcznie.':'Sonda nie widzi kamery pod tym adresem.','red');continue;}
            tell('Sonda sprawdza hasło…');
            const settings={...base,...account,camera_profile:'onvif',rtsp_port:554,rtsp_path:'/',onvif_port:onvif.port,onvif_tls:onvif.tls};
            sent=account===common;
            const test=await api('/camera-previews','POST',{...settings,read_parameters:true});
            const answer=await waitForPreview(test.id,current);
            if(!current())break;
            if(!answer?.parameters){
                tell(previewMessage(answer),'red');
                // Kamery odmawiają na różne sposoby, a złe hasło na wszystkich mogłoby zablokować konta.
                if(sent&&!trusted){stopped=true;break;}
                continue;
            }
            if(account===common)trusted=true;
            const {model,serial_number}=answer.parameters;
            const name=$('[name="name"]',row).value.trim()||channel.name||'Kamera '+channel.channel;
            await api('/devices','POST',{...settings,name,model:(model||'').slice(0,100)||null,serial_number:(serial_number||'').slice(0,150)||null});
            await api(`/recorders/${recorder.id}/channels/${channel.channel}`,'PUT',{watched:channel.watched,device_id:null,automatic:true});
            row.dataset.done='1';$('[name="take"]',row).checked=false;$('[name="take"]',row).disabled=true;
            tell('Dodana i połączona z kanałem.','green');
        }catch(error){
            tell(error.message,'red');
            if(sent&&!trusted){stopped=true;break;}
        }
    }
    const added=form.querySelectorAll('[data-done]').length;
    await refresh(true);
    if(!form.isConnected)return;
    submit.disabled=false;
    result.textContent=stopped?'Pierwsza kamera nie potwierdziła tego konta. Pozostałych nie sprawdzano, żeby ich nie zablokować. Popraw hasło albo odznacz tę kamerę i spróbuj ponownie.'
        :`Dodane kamery: ${added} z ${channels.length}.`+(added<channels.length?' Przyczynę widać przy pozostałych.':'');
    result.scrollIntoView({block:'nearest'});
}
function editProbeLocations(id){
    const p=byId('probes',id);
    if(!p)return;
    const client=byId('locations',p.location_id)?.organization_id;
    const own=state.locations.filter(l=>l.id!==p.location_id&&l.organization_id===client);
    const free=own.filter(l=>(!probeAt(l.id)||probeAt(l.id).id===id));
    const busy=own.filter(l=>!free.includes(l));
    formDialog('Lokalizacje sondy · '+p.name,`<p>Sonda stoi w: <strong>${esc(locationName(p.location_id))}</strong>. Zaznacz inne lokalizacje, które ma też obsługiwać.</p>
        <p class="note">Sonda musi mieć dostęp do sieci tej lokalizacji, na przykład przez VPN. Adresy kamer i rejestratorów nie mogą się powtarzać. Widać tu lokalizacje tego samego klienta.</p>
        ${free.map(l=>`<label class="check-label"><input type="checkbox" name="place:${esc(l.id)}" ${(p.extra_location_ids||[]).includes(l.id)?'checked':''}>${esc(l.name)} · ${esc(orgName(l.organization_id))}</label>`).join('')||'<p>Ten klient nie ma innej lokalizacji bez sondy.</p>'}
        ${busy.length?`<p class="muted">Mają już sondę: ${esc(busy.map(l=>l.name).join(', '))}</p>`:''}`,
        async data=>{
            await api(`/probes/${id}/locations`,'PUT',{location_ids:Object.keys(data).filter(x=>x.startsWith('place:')).map(x=>x.slice(6))});
            await saved('Lokalizacje sondy zapisane');
        });
}
const channelStates={recording:['online','Nagrywa'],quiet:['auth_error','Brak świeżego nagrania'],stopped:['offline','Nie nagrywa'],
    unknown:['unknown','Brak danych'],unwatched:['unknown','Nie pilnujemy']};
const playbackStates={ok:'udana',failed:'nieudana',unavailable:'niedostępna',no_recording:'brak nagrania do próby'};
function showChannels(recorder){
    modal('Kanały · '+recorder.name,`<div class="card-list">${recorder.channels.map(channel=>{
        const camera=channelCamera(channel);
        return `<article class="row-card"><div><h3>${esc(channelName(channel))} ${badge(...channelStates[channel.state])}</h3>
            <p>Kanał ${esc(channel.channel)}${channel.name?' „'+esc(channel.name)+'”':''} · ${camera?'kamera '+esc(camera.name):'bez powiązanej kamery'}${channel.online===false?' · <span class="red">rejestrator nie widzi kamery</span>':''}</p>
            <p>Ostatnie nagranie: ${channel.recorded_at?esc(fmt(channel.recorded_at)):'nie znaleziono'}${channel.oldest_day?' · sięga '+plural(daysBack(channel.oldest_day),'dzień','dni','dni')+' wstecz'+(channel.missing_days?', bez '+plural(channel.missing_days,'dnia','dni','dni'):''):''}</p>
            <p>Próba odtworzenia: ${channel.playback_at?esc(playbackStates[channel.playback_state]||channel.playback_state)+', '+esc(agoText(channel.playback_at)):'jeszcze nie było'}</p></div>
            <div class="actions">${button('Zmień','recorder-channel',recorder.id+':'+channel.channel)}</div></article>`;
    }).join('')}</div>`);
}
function editChannel(key){
    const [id,number]=key.split(':');
    const recorder=byId('recorders',id),channel=recorder?.channels.find(x=>x.channel===Number(number));
    if(!channel)return;
    const cameras=state.devices.filter(d=>d.location_id===recorder.location_id);
    formDialog('Kanał '+channel.channel+' · '+recorder.name,
        selectField('Kamera na tym kanale','device_id',[{id:'auto',name:'Dobierz po adresie IP'},{id:'none',name:'Brak w systemie'},...cameras],
            channel.linked_by_hand?channel.device_id||'none':'auto')
        +`<label class="check-label"><input type="checkbox" name="watched" ${channel.watched?'checked':''}>Alarmuj, gdy ten kanał nie nagrywa</label>`,
        async data=>{
            const automatic=data.device_id==='auto';
            await api(`/recorders/${id}/channels/${channel.channel}`,'PUT',{watched:data.watched==='on',automatic,
                device_id:automatic||data.device_id==='none'?null:data.device_id});
            await saved('Kanał zapisany');
        });
}
function recordingLine(device){
    for(const recorder of state.recorders){
        const channel=recorder.channels.find(x=>x.device_id===device.id);
        if(!channel)continue;
        const [color,text]={recording:['green','tak'],quiet:['yellow','brak świeżego nagrania'],
            stopped:['red',channel.recorded_at?'nie, od '+fmt(channel.recorded_at):'nie'],unknown:['blue','brak danych'],unwatched:['blue','nie pilnujemy']}[channel.state];
        return `<p>Nagrywanie: <span class="${color}">${esc(text)}</span> · ${esc(recorder.name)}</p>`;
    }
    return '';
}

function editRecorder(id){
    const item = byId('recorders',id);
    if(!item) return;
    if(!state.locations.length){
        toast('Najpierw dodaj lokalizację.');
        return edit('locations');
    }
    formDialog('Edytuj rejestrator',
        selectField('Lokalizacja','location_id',state.locations,item.location_id || locationFilter)
        + field('Nazwa rejestratora','name',item.name,'text','',true)
        + `<div class="field-grid">${field('Adres IP','ip_address',item.ip_address,'text','',true)}
        ${field('Port ONVIF','onvif_port',item.onvif_port || 80,'number','',true)}</div>`
        + `<label class="check-label"><input type="checkbox" name="onvif_tls" ${item.onvif_tls?'checked':''}>ONVIF przez HTTPS</label>`
        + '<div><button type="button" class="secondary" id="discover-recorder">Wykryj ONVIF</button>'
        + '<p id="recorder-discovery-status" role="status"></p><div id="recorder-discovery-options"></div></div>'
        + `<div class="field-grid">${field('Użytkownik rejestratora','username',item.username)}
        ${field('Hasło rejestratora','password','','password','Puste pole zachowuje hasło.')}</div>`
        + selectField('Sposób nagrywania','recording_mode',[{id:'continuous',name:'Ciągle (alarm po 15 minutach przerwy)'},{id:'motion',name:'Tylko na ruch (alarm po dobie bez nagrań)'}],item.recording_mode)
        + field('Nagrania mają sięgać co najmniej (dni)','min_days',item.min_days,'number','Puste: nie sprawdzaj. Nowy rejestrator potrzebuje czasu, żeby zebrać tyle dni.'),
        async data=>{
            delete data.recorder_detected_port;
            data.onvif_port = Number(data.onvif_port);
            data.onvif_tls = data.onvif_tls === 'on';
            data.min_days = data.min_days ? Number(data.min_days) : null;
            if(!data.password) delete data.password;
            await api('/recorders/'+id,'PUT',data);
            await saved('Rejestrator zapisany');
        });
    const form = $('#edit-form');
    const discover = $('#discover-recorder');
    const status = $('#recorder-discovery-status');
    const content = $('#recorder-discovery-options');
    let revision = 0;
    form.addEventListener('input',event=>{
        if(['ip_address','location_id','onvif_port','onvif_tls'].includes(event.target.name)){
            revision++;
            status.textContent = '';
            content.replaceChildren();
        }
    });
    discover.addEventListener('click',async ()=>{
        if(!form.elements.namedItem('ip_address').reportValidity()
            || !form.elements.namedItem('location_id').reportValidity()) return;
        const started = revision;
        const current = ()=>form.isConnected && $('#modal').open && revision===started;
        const {location_id,ip_address,onvif_port,onvif_tls} = Object.fromEntries(new FormData(form));
        discover.disabled = true;
        content.replaceChildren();
        status.textContent = 'Sonda sprawdza adres rejestratora…';
        try {
            const job = await api('/camera-previews/discover','POST',{
                location_id,ip_address,onvif_port:Number(onvif_port||80),onvif_tls:onvif_tls==='on',
            });
            const result = await waitForPreview(job.id,current);
            if(!result || !current()) return;
            const matches = (result.connections || []).filter(option=>option.protocol==='onvif');
            if(!matches.length){
                status.textContent = 'Nie wykryto ONVIF na sprawdzonych portach.';
                return;
            }
            status.textContent = 'Wybierz port ONVIF rejestratora.';
            content.innerHTML = selectField('Wykryte porty','recorder_detected_port',matches.map((option,i)=>({
                id:i,name:(option.tls?'HTTPS':'HTTP')+' · '+option.port
                    +(option.certainty==='confirmed'?'':' · wymaga potwierdzenia'),
            })),0) + '<button type="button" class="secondary" id="apply-recorder-port">Użyj portu</button>';
            $('#apply-recorder-port').addEventListener('click',()=>{
                const option = matches[Number(form.elements.namedItem('recorder_detected_port').value)];
                form.elements.namedItem('onvif_port').value = option.port;
                form.elements.namedItem('onvif_tls').checked = option.tls;
                content.replaceChildren();
                status.textContent = 'Ustawiono port ONVIF '+option.port+'.';
            });
        } catch(error) {
            if(current()) status.textContent = error.message;
        } finally {
            discover.disabled = false;
        }
    });
}

async function showRecorderInspection(recorder){
    if(!recorder.password_configured || !recorder.username){
        return editRecorder(recorder.id);
    }
    modal('Dane rejestratora · '+recorder.name,
        '<div id="recorder-inspection" role="status">Sonda odczytuje rejestrator…</div>'
        + '<div class="modal-actions"><button type="button" class="secondary" data-action="close">Zamknij</button></div>');
    const content = $('#recorder-inspection');
    const current = ()=>content.isConnected && $('#modal').open;
    try {
        const job = await api('/recorders/'+recorder.id+'/inspect','POST');
        const result = await waitForPreview(job.id,current);
        if(!result || !current()) return;
        const data = result.recorder_inspection;
        if(!data) throw new Error('Sonda nie zwróciła danych rejestratora.');
        const values = [
            ['Producent',data.manufacturer], ['Model',data.model], ['Firmware',data.firmware],
            ['Źródła wideo',data.video_sources], ['Zadania nagrywania',data.recording_jobs],
            ['Nagrania zgłoszone przez ONVIF',data.recording_count],
            ['Najwcześniejsze dane',data.oldest_recording?.startsWith('1970-01-01')?'':data.oldest_recording],
            ['Najnowsze dane',data.latest_recording],
            ['Konfiguracje magazynu ONVIF',data.storage_configurations],
        ];
        const recordingStates = {0:'Nie nagrywa',1:'Nagrywa wg NVR'};
        const disks = data.disks?.length ? table(['Dysk','Stan','Pojemność','Wolne','SMART'],data.disks.map(disk=>[
            esc(disk.id),esc(stateLabel(diskStates,disk.status_code)),
            esc(diskCapacity(disk.total_mb)),esc(diskCapacity(disk.free_mb)),esc(disk.smart_status || 'Brak danych'),
        ])) : '<p>Rejestrator nie zwrócił danych fizycznych dysków.</p>';
        const statuses = data.channel_statuses || [];
        const reported = new Set(statuses.map(channel=>channel.id));
        const missing = data.video_sources == null ? 0
            : Math.max(0,data.video_sources-reported.size);
        const missingIds = data.model === 'P-NVR1601-4KE-III' && data.video_sources === 16
            && statuses.every(channel=>channel.id >= 1 && channel.id <= 16)
            ? Array.from({length:16},(_,index)=>index+1).filter(id=>!reported.has(id)).join(', ')
            : '';
        const channels = statuses.length ? table(['Kanał','Stan nagrywania'],statuses.map(channel=>[
            esc(channel.id),esc(stateLabel(recordingStates,channel.status_code)),
        ])) + (missing ? '<p>Brak stanu nagrywania dla '+esc(missing)+' zgłoszonych źródeł wideo'
            +(missingIds?' (kanały '+esc(missingIds)+')':'')+'.</p>' : '')
            : '<p>Rejestrator nie zwrócił bieżącego stanu nagrywania kanałów.</p>';
        content.innerHTML = values.filter(([,value])=>value !== null && value !== undefined && value !== '')
            .map(([label,value])=>`<div class="detail-line"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('')
            + '<h3>Dyski</h3>'+disks+'<h3>Nagrywanie kanałów</h3>'+channels
            + (data.recordings.length ? table(['Nagranie','Ostatni zapis','Stan'],data.recordings.map(row=>[
                esc(row.name),esc(row.latest_recording || '—'),esc(row.status || '—'),
            ])):'')
            + table(['Zapytanie','Wynik','HTTP'],data.checks.map(check=>[
                esc(check.operation),esc(check.state === 'ok' ? 'Odczytano' : previewMessages[check.state] || check.state),
                esc(check.http_status ?? '—'),
            ]));
    } catch(error) {
        if(current()) content.textContent = error.message;
    }
}
let probeSearch='';
const probeText=p=>[p.hostname,p.ip_address,...p.mac_addresses,p.fingerprint.slice(0,8)].join(' ').toLowerCase();
const plainMac=x=>x.toLowerCase().replace(/[^0-9a-z]/g,'');
const probeMatches=p=>{const q=probeSearch.trim().toLowerCase();return !q||probeText(p).includes(q)||(plainMac(q)&&plainMac(p.mac_addresses.join(' ')).includes(plainMac(q)));};
const foundWarning=p=>p.duplicate_mac?'<p class="red">Dwa urządzenia podają ten sam adres MAC. Jedno może się podszywać.</p>'
    :p.known_as?`<p class="red">Ten adres MAC ma już dodana sonda „${esc(p.known_as)}”. To urządzenie może się podszywać.</p>`:'';
function foundProbe(p){
    return `<article class="row-card" data-found="${esc(p.fingerprint)}" ${probeMatches(p)?'':'hidden'}><div><h3>${esc(p.hostname)} ${badge('unknown','Niedodana')}</h3>
        <p>MAC: <code>${p.mac_addresses.map(esc).join('</code>, <code>')}</code> · IP: ${esc(p.ip_address||'—')} · Kod: <code>${esc(p.fingerprint.slice(0,8))}</code> · Wersja ${esc(p.software_version)}</p>
        ${foundWarning(p)}</div>
        <div class="actions">${button('Dodaj','add-found-probe',p.fingerprint,'primary')}</div></article>`;
}
function probeV2Enrollment(){
    const info=state.probeEnrollment;
    if(!info?.enabled)return '';
    const found=info.discovered||[];
    const cards=info.pending.map(p=>`<article class="row-card"><div><h3>${esc(p.name)}</h3>
        <p>Odcisk klucza <code>${esc(p.fingerprint)}</code></p></div><div class="actions">
        ${button('Zatwierdź sondę','approve-probe-v2',p.id)}${button('Odrzuć','reject-probe-v2',p.id,'quiet')}</div></article>`);
    return `<section class="incident-detail"><h2>Sondy znalezione w sieci</h2>
        <p class="muted">Włączona i jeszcze niedodana sonda pojawia się tu sama, zwykle w ciągu kilkunastu sekund.</p>
        <div class="toolbar"><label>Szukaj po adresie MAC, nazwie lub IP<input id="probe-search" data-keep-focus type="search" value="${esc(probeSearch)}" autocomplete="off"></label>${button('Szukaj ponownie','find-probes')}</div>
        <p id="probe-search-empty" class="note" ${found.some(probeMatches)?'hidden':''}>${found.length?'Żadna znaleziona sonda nie pasuje do wyszukiwania.':'Nie znaleziono nowych sond. Sprawdź, czy urządzenie jest włączone i podłączone do tej samej sieci.'}</p>
        ${info.incomplete?'<p class="note warn">Zgłasza się zbyt wiele urządzeń i lista jest niepełna. Nie dodawaj sond, dopóki nie wyjaśnisz przyczyny.</p>':''}
        <details><summary>Inne sposoby dodania</summary><div class="actions">
        ${button('Utwórz zaproszenie','invite-probe-v2','','quiet')}</div></details></section>${found.map(foundProbe).join('')}${cards.join('')}`;
}
function filterFoundProbes(value){
    probeSearch=value;
    const found=state.probeEnrollment?.discovered||[];
    for(const card of document.querySelectorAll('[data-found]'))card.hidden=!probeMatches(found.find(p=>p.fingerprint===card.dataset.found));
    const none=$('#probe-search-empty');
    none.hidden=found.some(probeMatches);
    if(found.length)none.textContent='Żadna znaleziona sonda nie pasuje do wyszukiwania.';
}
function edit(kind,id){const item=id?byId(kind,id):{};
if(kind==='organizations')formDialog(id?'Edytuj klienta':'Nowy klient',field('Nazwa firmy','name',item.name,'text','',true)+field('E-mail kontaktowy','contact_email',item.contact_email,'email')+field('Telefon','contact_phone',item.contact_phone)+field('Docelowe SLA (%)','sla_uptime_target',item.sla_uptime_target??99.5,'number'),async b=>{b.sla_uptime_target=Number(b.sla_uptime_target);await api('/organizations'+(id?'/'+id:''),id?'PUT':'POST',b);await saved('Klient zapisany');});
if(kind==='locations'){if(!state.organizations.length){toast('Najpierw dodaj klienta.');return edit('organizations');}formDialog(id?'Edytuj lokalizację':'Nowa lokalizacja',selectField('Klient','organization_id',state.organizations,item.organization_id)+field('Nazwa obiektu','name',item.name,'text','',true)+field('Adres','address',item.address)+field('Strefa czasowa','timezone_name',item.timezone_name||'Europe/Warsaw','text',id?'Klient i strefa są stałe, aby zachować historię raportów.':'Np. Europe/Warsaw',true)+field('Pełny test kamer co (sekundy)','scan_interval_s',item.scan_interval_s||300,'number','Pełny test: logowanie i obraz. Od 30 do 86400 sekund.',true)+field('Szybkie sprawdzanie kamer (sekundy)','quick_interval_s',item.quick_interval_s??10,'number','Czy kamera odpowiada w sieci. Od 5 do 300 sekund, 0 wyłącza. Nie zużywa internetu.',true),async b=>{b.scan_interval_s=Number(b.scan_interval_s);b.quick_interval_s=Number(b.quick_interval_s);await api('/locations'+(id?'/'+id:''),id?'PUT':'POST',b);await saved('Lokalizacja zapisana');});if(id){$('[name="organization_id"]').disabled=true;$('[name="timezone_name"]').readOnly=true;$('#edit-form').addEventListener('formdata',e=>e.formData.set('organization_id',item.organization_id));}}
if(kind==='devices'){
    if(!state.locations.length){toast('Najpierw dodaj lokalizację.');return edit('locations');}
    const profile = item.camera_profile || 'rtsp';
    const defaultPaths = {rtsp:'/', bcs:'/cam/realmonitor?channel=1&subtype=0', hikvision:'/Streaming/Channels/101'};
    function connection(data){
        const {location_id, ip_address, camera_profile, username, password} = data;
        const settings = {
            location_id, ip_address, camera_profile, username,
            rtsp_port:Number(data.rtsp_port || 554), rtsp_path:data.rtsp_path || '/',
            onvif_port:Number(data.onvif_port || 80), onvif_tls:data.onvif_tls === 'on',
        };
        if(!id || password) settings.password = password;
        return settings;
    }
    formDialog(id?'Edytuj kamerę':'Dodaj urządzenie',
        selectField('Lokalizacja','location_id',state.locations,item.location_id||locationFilter)
        + field('Adres IP','ip_address',item.ip_address,'text','IPv4 lub IPv6',true)
        + '<div><div class="actions"><button type="button" class="primary" id="discover-camera">Wykryj połączenie</button>'
        + '<button type="button" class="quiet" id="manual-camera-setup">Wpisz ustawienia ręcznie</button></div>'
        + '<p id="camera-discovery-status" role="status"></p><div id="camera-discovery-options"></div></div>'
        + `<fieldset id="camera-setup" ${id?'':'hidden disabled'}>
        ${id?'':selectField('Rodzaj urządzenia','device_kind',[
            {id:'camera',name:'Kamera'},{id:'recorder',name:'Rejestrator NVR'}
        ],'camera')}
        <details id="camera-connection-settings" open><summary id="camera-settings-summary">Ustawienia połączenia</summary>
        <div class="camera-connection-fields">`
        + '<div id="camera-profile-setting">'+selectField('Profil połączenia','camera_profile',cameraProfiles,profile)+'</div>'
        + `<div id="camera-rtsp">${field('Port RTSP','rtsp_port',item.rtsp_port||554,'number','',true)}
            ${field('Ścieżka RTSP','rtsp_path',item.rtsp_path||'/','text','Zmień ścieżkę, jeśli kamera używa innego kanału lub strumienia.',true)}</div>`
        + `<details id="camera-onvif"><summary>ONVIF do odczytu danych</summary>
            ${field('Port ONVIF','onvif_port',item.onvif_port||80,'number','',true)}
            <label class="check-label"><input type="checkbox" name="onvif_tls" ${item.onvif_tls?'checked':''}>Użyj HTTPS dla ONVIF</label></details>
            </div></details>`
        + `<div class="field-grid">${field('Użytkownik urządzenia','username',item.username)}
            ${field('Hasło urządzenia','password','','password',id?'Puste pole zachowuje obecne hasło.':'')}</div>`
        + '<p class="muted" id="camera-login-hint"></p>'
        + '<div id="camera-check-actions"><div class="actions"><button type="button" class="primary" id="read-camera-parameters">Pobierz dane kamery</button>'
        + '<button type="button" class="secondary" id="test-camera-connection">Sprawdź połączenie</button></div>'
        + '<p id="camera-connection-status" role="status" aria-live="polite"></p><div id="camera-form-parameters"></div></div>'
        + field(id?'Nazwa kamery':'Nazwa urządzenia','name',item.name,'text','',true)
        + '<div id="camera-only-fields">'
        + field('Model (opcjonalnie)','model',item.model)
        + field('Numer seryjny','serial_number',item.serial_number)
        + `<details class="camera-extra-settings" ${id?'open':''}><summary>Ustawienia monitoringu</summary>`
        + field('Notatki serwisowe','service_notes',item.service_notes)
        + field('Odstęp testów kamery (s)','scan_interval_s',item.scan_interval_s,'number','Puste: użyj harmonogramu lokalizacji.')
        + `<label class="check-label"><input type="checkbox" name="is_active" ${item.is_active!==false?'checked':''}>Monitoruj tę kamerę</label>
            </details></div></fieldset>`,
        async b=>{
            if($('#camera-setup').hidden) throw new Error('Najpierw wybierz połączenie z urządzeniem.');
            const settings = connection(b);
            if(b.device_kind === 'recorder'){
                const {location_id,ip_address,onvif_port,onvif_tls,username,password} = settings;
                const created=await api('/recorders','POST',{name:b.name,location_id,ip_address,onvif_port,onvif_tls,username,password});
                await saved('Rejestrator zapisany');
                if(username&&password)showImport(created.id).catch(error=>toast(error.message));
                return;
            }
            delete b.password;
            delete b.detected_connection;
            delete b.device_kind;
            Object.assign(b, settings);
            b.scan_interval_s = b.scan_interval_s ? Number(b.scan_interval_s) : null;
            b.is_active = b.is_active === 'on';
            const result = await api('/devices'+(id?'/'+id:''),id?'PUT':'POST',b);
            await saved(result.restored?'Kamera przywrócona wraz z historią pomiarów':'Kamera zapisana');
        },id?'Zapisz':'Dodaj urządzenie');
    const picker = $('[name="camera_profile"]');
    const rtspPath = $('[name="rtsp_path"]');
    const form = $('#edit-form');
    const kindPicker = form.elements.namedItem('device_kind');
    const isRecorder = ()=>kindPicker?.value === 'recorder';
    const setup = $('#camera-setup');
    const manualButton = $('#manual-camera-setup');
    const settingsPanel = $('#camera-connection-settings');
    const saveButton = $('button[type="submit"]',form);
    const onvifSettings = $('#camera-onvif');
    const rtspPort = form.elements.namedItem('rtsp_port');
    const onvifPort = form.elements.namedItem('onvif_port');
    const onvifTls = form.elements.namedItem('onvif_tls');
    for(const port of [rtspPort,onvifPort]){
        port.min = '1';
        port.max = '65535';
        port.step = '1';
    }
    function updateSummary(){
        const onvif = isRecorder() || picker.value === 'onvif';
        const profileName = isRecorder() ? 'ONVIF' : cameraProfiles.find(option=>option.id===picker.value).name;
        const port = onvif ? onvifPort.value : rtspPort.value;
        $('#camera-settings-summary').textContent = 'Ustawienia połączenia · '+profileName
            +(port?' · port '+port:'')+(onvif && onvifTls.checked?' · HTTPS':'');
    }
    let rtspProfile = profile === 'onvif' ? 'rtsp' : profile;
    function showConnectionFields(){
        const recorder = isRecorder();
        const onvif = recorder || picker.value === 'onvif';
        $('#camera-profile-setting').hidden = recorder;
        $('#camera-check-actions').hidden = recorder;
        $('#camera-only-fields').hidden = recorder;
        $('#camera-rtsp').hidden = onvif;
        onvifSettings.open = onvif;
        $('summary',onvifSettings).hidden = onvif;
        rtspPath.required = !onvif;
        rtspPort.required = !onvif;
        onvifPort.required = onvif;
        $('#camera-login-hint').textContent = recorder
            ? 'Użyj konta rejestratora z uprawnieniami do odczytu ONVIF.'
            : onvif ? 'Użyj konta kamery z dostępem do ONVIF i strumienia RTSP.'
                : 'Użyj konta kamery z dostępem do strumienia RTSP.';
        if(!onvif && picker.value !== rtspProfile){
            rtspPath.value = defaultPaths[picker.value];
            rtspProfile = picker.value;
        }
        updateSummary();
    }
    picker.addEventListener('change',showConnectionFields);
    kindPicker?.addEventListener('change',()=>{
        showConnectionFields();
        settingsPanel.open = true;
    });
    for(const input of [rtspPort,onvifPort,onvifTls]) input.addEventListener('input',updateSummary);
    showConnectionFields();
    function revealSetup(openSettings){
        setup.hidden = false;
        setup.disabled = false;
        settingsPanel.open = openSettings;
        manualButton.hidden = true;
        saveButton.hidden = false;
        updateSummary();
    }
    if(id) revealSetup(true);
    else saveButton.hidden = true;
    form.addEventListener('invalid',event=>{
        let parent = event.target.parentElement;
        while(parent && parent !== form){
            if(parent.tagName === 'DETAILS') parent.open = true;
            parent = parent.parentElement;
        }
    },true);
    const testButton = $('#test-camera-connection');
    const readButton = $('#read-camera-parameters');
    const discoverButton = $('#discover-camera');
    const discoveryStatus = $('#camera-discovery-status');
    const discoveryOptions = $('#camera-discovery-options');
    const testStatus = $('#camera-connection-status');
    const parameterBox = $('#camera-form-parameters');
    const filledFromCamera = new Map();
    function fillEmpty(name, value){
        const input = form.elements.namedItem(name);
        if(value && !input.value.trim()){
            input.value = value;
            filledFromCamera.set(input, value);
        }
    }
    let testRevision = 0;
    let discoveryRevision = 0;
    const discoveryFields = new Set([
        'location_id','ip_address','camera_profile','rtsp_port','rtsp_path','onvif_port','onvif_tls',
    ]);
    const connectionFields = new Set([
        'location_id','ip_address','device_kind','camera_profile','username','password',
        'rtsp_port','rtsp_path','onvif_port','onvif_tls',
    ]);
    function clearTest(event){
        if(connectionFields.has(event.target.name)){
            testRevision++;
            testStatus.textContent = '';
            parameterBox.replaceChildren();
        }
        if(discoveryFields.has(event.target.name)){
            discoveryRevision++;
            discoveryStatus.textContent = '';
            discoveryOptions.replaceChildren();
        }
        if(!id && !setup.hidden && ['location_id','ip_address'].includes(event.target.name)){
            setup.hidden = true;
            setup.disabled = true;
            manualButton.hidden = false;
            saveButton.hidden = true;
            form.elements.namedItem('username').value = '';
            form.elements.namedItem('password').value = '';
            kindPicker.value = 'camera';
            for(const [input,value] of filledFromCamera){
                if(input.value === value) input.value = '';
            }
            filledFromCamera.clear();
            picker.value = 'rtsp';
            rtspPort.value = 554;
            rtspPath.value = '/';
            onvifPort.value = 80;
            onvifTls.checked = false;
            showConnectionFields();
        }
    }
    form.addEventListener('input',clearTest);
    form.addEventListener('change',clearTest);
    function disableConnectionActions(disabled){
        testButton.disabled = disabled;
        readButton.disabled = disabled;
        discoverButton.disabled = disabled;
        manualButton.disabled = disabled;
    }
    function targetIsValid(){
        return ['location_id','ip_address'].every(name=>form.elements.namedItem(name).reportValidity());
    }
    manualButton.addEventListener('click',()=>{
        if(!targetIsValid()) return;
        discoveryOptions.replaceChildren();
        discoveryStatus.textContent = '';
        revealSetup(true);
        picker.focus();
    });
    discoverButton.addEventListener('click',async ()=>{
        if(!targetIsValid()) return;
        const revision = discoveryRevision;
        const current = ()=>form.isConnected && $('#modal').open && revision === discoveryRevision;
        disableConnectionActions(true);
        discoveryOptions.replaceChildren();
        discoveryStatus.textContent = 'Sonda sprawdza typowe porty pod tym adresem…';
        try {
            const {location_id,ip_address,rtsp_port,rtsp_path,onvif_port,onvif_tls} =
                connection(Object.fromEntries(new FormData(form)));
            const job = await api('/camera-previews/discover','POST',
                {location_id,ip_address,rtsp_port,rtsp_path,onvif_port,onvif_tls});
            const result = await waitForPreview(job.id,current);
            if(!result || !current()) return;
            const options = result.connections || [];
            if(!options.length){
                discoveryStatus.textContent = 'Nie wykryto ONVIF ani RTSP. Sprawdź adres, porty lub wpisz ustawienia ręcznie.';
                return;
            }
            function discoveryLabel(option){
                if(option.certainty === 'auth_required') return 'logowanie wymagane, ścieżka niepotwierdzona';
                if(option.certainty === 'possible_onvif') return 'odpowiedź logowania, ONVIF niepotwierdzony';
                return option.requires_login === true ? 'logowanie wymagane'
                    : option.requires_login === false ? 'odpowiada bez logowania' : 'usługa wykryta';
            }
            discoveryStatus.textContent = 'Wybierz wykryte połączenie, aby przejść do logowania.';
            discoveryOptions.innerHTML = selectField('Wykryte połączenia','detected_connection',
                options.map((option,index)=>({
                    id:index,
                    name:option.protocol.toUpperCase()+(option.tls?' przez HTTPS':'')
                        +' · '+option.port+' · '+discoveryLabel(option)
                        +(option.suggested_kind==='recorder'?' · prawdopodobny NVR':''),
                })),0)
                + '<button type="button" class="primary" id="apply-camera-discovery">Użyj tego połączenia</button>';
            $('#apply-camera-discovery').addEventListener('click',()=>{
                const option = options[Number(form.elements.namedItem('detected_connection').value)];
                const previousPath = rtspPath.value;
                if(kindPicker && option.suggested_kind==='recorder') kindPicker.value = 'recorder';
                picker.value = option.protocol === 'onvif' ? 'onvif' : rtspProfile;
                showConnectionFields();
                if(option.protocol === 'onvif'){
                    form.elements.namedItem('onvif_port').value = option.port;
                    form.elements.namedItem('onvif_tls').checked = option.tls;
                } else {
                    form.elements.namedItem('rtsp_port').value = option.port;
                    rtspPath.value = option.path || previousPath || '/';
                }
                clearTest({target:picker});
                const needsPath = option.protocol === 'rtsp' && !option.path
                    && rtspPath.value === '/' && picker.value === 'rtsp';
                revealSetup(needsPath);
                if(needsPath){
                    discoveryStatus.textContent = 'Ustawiono port RTSP. Przed testem wybierz profil producenta lub wpisz ścieżkę strumienia.';
                    picker.focus();
                } else {
                    discoveryStatus.textContent = '';
                    form.elements.namedItem('username').focus();
                }
            });
        } catch(error) {
            if(current()) discoveryStatus.textContent = error.message;
        } finally {
            disableConnectionActions(false);
        }
    });
    async function runConnection(read){
        for(const name of connectionFields){
            const input = form.elements.namedItem(name);
            if(!input.reportValidity()) return;
        }
        const revision = testRevision;
        const current = ()=>form.isConnected && $('#modal').open && revision === testRevision;
        disableConnectionActions(true);
        testStatus.textContent = read ? 'Sonda odczytuje dane ONVIF…' : 'Sonda sprawdza połączenie…';
        try {
            const settings = connection(Object.fromEntries(new FormData(form)));
            if(id) settings.device_id = id;
            if(!settings.password) delete settings.password;
            if(read){
                const parameters = await loadParameters(settings, current);
                if(!parameters || !current()) return;
                const {manufacturer,model} = parameters;
                fillEmpty('name',model.toLowerCase().startsWith(manufacturer.toLowerCase())
                    ? model : [manufacturer,model].filter(Boolean).join(' '));
                fillEmpty('model',model);
                fillEmpty('serial_number',parameters.serial_number);
                parameterBox.innerHTML = parameterSummary(parameters);
                testStatus.textContent = 'Odczytano dane kamery.';
            } else {
                const test = await api('/camera-previews','POST',settings);
                const result = await waitForPreview(test.id, current);
                if(result && current()){
                    testStatus.textContent = result.detail === 'rtsp_response' && !settings.username
                        ? 'Sonda nie odczytała strumienia. Jeśli kamera wymaga logowania, wpisz użytkownika i hasło kamery.'
                        : previewMessage(result);
                }
            }
        } catch(error) {
            if(current()) testStatus.textContent = error.message;
        } finally {
            disableConnectionActions(false);
        }
    }
    testButton.addEventListener('click',()=>runConnection(false));
    readButton.addEventListener('click',()=>runConnection(true));
    if(id){
        $('[name="location_id"]').disabled=true;
        $('#edit-form').addEventListener('formdata',e=>e.formData.set('location_id',item.location_id));
    }
}
}
function confirmAction(title,message,execute,confirmName=''){formDialog(title,`<p class="note ${confirmName?'warn':''}">${esc(message)}</p>${confirmName?field('Wpisz dokładną nazwę: '+confirmName,'confirm','','text','',true):''}`,async b=>{if(confirmName&&b.confirm!==confirmName)throw new Error('Nazwa nie jest zgodna.');await execute();await saved();},'Potwierdź');}
async function action(name,id){
if(name==='probe-archive-history'){
    const records=await api('/probes?archived=true');
    return modal('Archiwum sond',records.length?table(['Nazwa','Lokalizacja','Usunięto z listy','Ostatni kontakt'],
        records.map(p=>[esc(p.name),esc(p.location_name||locationName(p.location_id)),esc(fmt(p.archived_at)),esc(fmt(p.last_seen_at))]))
        :'<p>Archiwum sond jest puste.</p>');
}
if(name==='archive-probe'){
    const probe=byId('probes',id);
    if(!probe)return;
    return confirmAction('Usuń sondę · '+probe.name,
        'Sonda utraci dostęp do centrali i zwolni lokalizację. Historia pomiarów pozostanie w archiwum.',
        ()=>api(`/probes/${id}/archive`,'POST'),probe.name);
}
if(name==='edit-recorder')return editRecorder(id);
if(name==='recorder-channels'){const recorder=byId('recorders',id);if(recorder)return showChannels(recorder);}
if(name==='recorder-channel')return editChannel(id);
if(name==='recorder-import')return showImport(id);
if(name==='probe-locations')return editProbeLocations(id);
if(name==='recorder-accept-disks')return confirmAction('Przyjmij obecne dyski',
    'Zrób to tylko wtedy, gdy dysk wyjęto lub wymieniono celowo. Alarm o brakującym dysku się zamknie.',
    ()=>api(`/recorders/${id}/accept-disks`,'POST'));
if(name==='inspect-recorder'){const recorder=byId('recorders',id);if(recorder)return showRecorderInspection(recorder);}
if(name==='remove-recorder'){
    const recorder=byId('recorders',id);
    if(recorder)return confirmAction('Usuń rejestrator · '+recorder.name,
        'Rejestrator zniknie z aktywnej listy urządzeń.',
        ()=>api('/recorders/'+id+'/archive','POST'),recorder.name);
}
if(name==='live'){const device=byId('devices',id);if(device)return showLive(device);}
if(name==='live-stream'){const device=byId('devices',id);if(device)return chooseLiveStream(device);}
if(name==='live-grid')return showLiveGrid(id);
if(name==='remove-device'){
    const device = byId('devices',id);
    if(device) return confirmAction('Usuń kamerę · '+device.name,
        'Kamera zniknie z aktywnej listy. Historia pomiarów zostanie zachowana.',
        ()=>api('/devices/'+id+'/archive','POST'),device.name);
}
if(name==='test-device'){await api(`/devices/${id}/test`,'POST');return toast('Zlecono test tej kamery. Sonda odbierze zadanie do 60 sekund.');}
if(name==='location-maintenance'){
    const rows = await api(`/locations/${id}/maintenance`);
    const history = rows.length ? table(['Od','Do','Zakres','Powód','Stan'],rows.map(w=>[
        esc(fmt(w.starts_at)),esc(fmt(w.ends_at)),esc(w.camera || 'Cała lokalizacja'),esc(w.reason),
        w.cancelled_at ? 'Anulowane' : new Date(w.ends_at)>new Date()
            ? button('Zakończ / anuluj','maintenance-cancel',w.id) : 'Zakończone',
    ])) : '<p>Brak okien serwisowych.</p>';
    return modal('Serwis · '+locationName(id),history
        +'<div class="modal-actions">'+button('Zaplanuj serwis','location-maintenance-plan',id,'primary')+'</div>');
}
if(name==='maintenance-cancel'){await api(`/maintenance/${id}/cancel`,'POST');return saved('Okno serwisowe zakończone');}
if(name==='location-alarm-settings'){
    const s = await api(`/locations/${id}/alarm-settings`);
    return formDialog('Alarmy · '+locationName(id),
        '<p class="note">Kamera, która jednoznacznie nie odpowiada (brak sieci, odrzucone logowanie, brak obrazu) '
        +'tworzy alarm natychmiast po jednym nieudanym teście — tych 3 ustawień to nie dotyczy. '
        +'Poniższe pola spowalniają/przyspieszają tylko dwa mniej oczywiste przypadki, opisane niżej.</p>'
        +field(
            'Niejasnych wyników z rzędu przed alarmem',
            'unknown_samples', s.unknown_samples, 'number',
            `Gdy sonda dostaje odpowiedź, której nie da się jednoznacznie uznać za "działa" ani "nie działa" `
            +`(np. chwilowy timeout RTSP, nieobsługiwany sposób logowania) — tyle takich wyników z rzędu musi się `
            +`powtórzyć, zanim pokażemy alarm "unknown". Mniejsza liczba = szybszy alarm, ale większe ryzyko `
            +`fałszywego alarmu przy jednorazowym zakłóceniu. Puste = wartość domyślna instalacji `
            +`(${s.defaults.unknown_samples}). Minimum 1.`)
        +field(
            'Minimalny czas trwania niejasnego stanu (s)',
            'unknown_after_s', s.unknown_after_s, 'number',
            `Drugi, równoległy warunek do pola wyżej: stan "niejasny" musi trwać co najmniej tyle sekund, `
            +`zanim pokażemy alarm "unknown" (nawet jeśli próg liczby wyników jeszcze nie minął, albo odwrotnie). `
            +`Puste = wartość domyślna instalacji (${s.defaults.unknown_after_s} s). Minimum 30 s.`)
        +field(
            'Ile cykli testowych ciszy przed alarmem "brak pomiarów"',
            'stale_intervals', s.stale_intervals, 'number',
            `Jeśli sonda przestaje w ogóle przysyłać wyniki dla tej kamery (np. zawiesił się proces testowy, `
            +`a sama sonda wciąż żyje) — ten mnożnik razy odstęp testów kamery/lokalizacji (pole "Pełny test kamer co" `
            +`w edycji lokalizacji/kamery) daje czas ciszy, po którym pokażemy alarm "brak pomiarów" (data_stale). `
            +`Np. odstęp 30 s × mnożnik 2 = alarm po 60 s ciszy. Mniej = szybsze wykrycie zawieszonej sondy, `
            +`ale większe ryzyko fałszywego alarmu przy jednym spóźnionym cyklu. `
            +`Puste = wartość domyślna instalacji (${s.defaults.stale_intervals}). Minimum 2.`)
        +'<p class="note">Dotyczy tylko kamer w tej lokalizacji. Nie wpływa na wykrywanie offline samej sondy '
        +'(to jest próg globalny dla całej instalacji).</p>',
        async b=>{
            await api(`/locations/${id}/alarm-settings`,'PUT',{
                unknown_samples: b.unknown_samples?Number(b.unknown_samples):null,
                unknown_after_s: b.unknown_after_s?Number(b.unknown_after_s):null,
                stale_intervals: b.stale_intervals?Number(b.stale_intervals):null,
            });
            await saved('Ustawienia alarmów zapisane');
        });
}
if(name==='close')return $('#modal').close();
if(name==='copy-secret'){try{await navigator.clipboard.writeText($('.token').textContent);toast('Skopiowano');}catch{toast('Zaznacz tekst i skopiuj go ręcznie.');}return;}
const mapping={organization:'organizations',location:'locations',device:'devices',probe:'probes'};
if(name.startsWith('new-')||name.startsWith('edit-'))return edit(mapping[name.split('-')[1]],id||undefined);
if(name==='overview-filter'){overviewLimit=overviewPage;return navigate(overviewFilter===id?'dashboard':'dashboard/'+id);}
if(name==='overview-more'){overviewLimit+=overviewPage;return render();}
if(name==='overview-incidents')return navigate('incidents');
if(name==='now-all'){nowAll=true;return render();}
if(name==='now-fold'){nowOpen.has(id)?nowOpen.delete(id):nowOpen.add(id);return render();}
if(name==='now-ack'){
    const waiting=(state.openIncidents||[]).filter(i=>!i.acknowledged_at&&(i.location_ids||[i.location_id]).includes(id));
    const results=await Promise.allSettled(waiting.map(incident=>api(`/incidents/${incident.id}/ack`,'POST')));
    const done=results.filter(r=>r.status==='fulfilled').length;
    return sdk.saved(done===waiting.length?(done>1?`Przyjęto ${done} awarie`:'Przyjęto awarię'):`Przyjęto ${done} z ${waiting.length}. Spróbuj ponownie.`);
}
if(name==='location-open'){locationFilter=id;return navigate('location/'+id);}
if(name==='place-open'){const [loc,tab]=id.split('/');locationFilter=loc;return navigate(`location/${loc}/${tab||'kamery'}`);}
if(name==='place-tab'){place.focus=id;return navigate(`location/${place.id}/${id}`);}
if(name==='place-back')return navigate('locations');
if(name==='place-report')return navigate('reports');
if(name==='place-probe-screen'){probeUi.open=id;probeUi.view='screen';screenUntil=Date.now()+screenLimit;return navigate('probes');}
if(name.startsWith('archive-')){const kind=mapping[name.split('-')[1]],item=byId(kind,id);return confirmAction('Archiwizuj: '+item.name,'Obiekt przestanie być monitorowany i zniknie z aktywnych list. Historia pozostanie w bazie.',()=>api(`/${kind}/${id}/archive`,'POST'),item.name);}
if(name==='unfreeze')return confirmAction('Wznów testy kamery','Upewnij się, że dane logowania są poprawne. Ponowne dwa odrzucenia autoryzacji znów zawieszą testy.',()=>api(`/devices/${id}/unfreeze`,'POST'));
if(name==='location-maintenance-plan')return formDialog('Zaplanuj serwis · '+locationName(id),field('Początek','starts_at','','datetime-local','Czas według strefy tej przeglądarki.',true)+field('Koniec','ends_at','','datetime-local','',true)+field('Powód','reason','','text','',true)+'<p class="note">Okno obejmuje wszystkie kamery w lokalizacji. Zaplanowane pomiary pokrywające się z serwisem są wyłączane z SLA.</p>',async b=>{b.starts_at=new Date(b.starts_at).toISOString();b.ends_at=new Date(b.ends_at).toISOString();await api(`/locations/${id}/maintenance`,'POST',b);await saved('Zaplanowano serwis lokalizacji');});
if(name==='history'){const rows=await api(`/devices/${id}/history`);return modal('Historia: '+byId('devices',id).name,`<p class="subtle">Ostatnie 200 pomiarów; czas według strefy przeglądarki.</p>`+(rows.length?table(['Czas','Diagnoza','Ping','TCP','RTSP','Klatka'],rows.map(r=>[esc(fmt(r.tested_at)),badge(r.outcome),...[r.ping_ok,r.tcp_rtsp_ok,r.auth_ok,r.frame_ok].map(x=>x===null?'—':x?'✓':'×')])):empty('Czekamy na pierwszy pomiar','Sprawdź, czy sonda jest połączona i przypisana do lokalizacji.')));}
if(name==='probe-open'){
    probeUi.open=openProbe()?.id===id?null:id;
    probeUi.diagnostics=null;
    await render();
    screenUntil=Date.now()+screenLimit;
    await loadProbeDetails();
    return onProbesPage()?render():undefined;
}
if(name==='probe-screen-resume'){screenUntil=Date.now()+screenLimit;return pollProbeScreen();}
if(name==='probe-view'){probeUi.view=id;screenUntil=Date.now()+screenLimit;await render();return pollProbeScreen();}
if(name==='add-probe'){
    if(!state.probeEnrollment?.enabled)return toast('Rejestracja sond jest wyłączona w ustawieniach centrali.');
    probeUi.adding=!probeUi.adding;
    await render();
    return $('#probe-search')?.focus();
}
if(name==='probe-usage')return showUsage(id);
if(name==='probe-update'){
    const offer=await api(`/probes/${id}/update`);
    const s={pending:'czeka na sondę',delivered:'w toku',completed:'zakończona',failed:'nieudana'};
    const last=offer.last?`<p>Ostatnia aktualizacja do ${esc(offer.last.version||'—')} (${esc(fmt(offer.last.created_at))}): ${esc(s[offer.last.status]||offer.last.status)}${offer.last.result_detail?' · '+esc(commandDetails[offer.last.result_detail]||offer.last.result_detail):''}</p>`:'';
    const facts=`<div class="facts"><p><span>Wersja sondy</span>${esc(offer.current||'—')}</p><p><span>Dostępna wersja</span>${esc(offer.available||'—')}</p></div>${last}`;
    if(offer.reason)return modal('Aktualizacja programu sondy',facts+`<p class="note">${esc(offer.message)}.</p><div class="modal-actions"><button type="button" class="secondary" data-action="close">Zamknij</button></div>`);
    return formDialog('Aktualizacja programu sondy',facts+'<p class="note">Sonda pobierze podpisaną paczkę, sprawdzi podpis i uruchomi nową wersję. Monitoring przerwie się na około minutę. Jeśli nowa wersja nie połączy się z centralą, sonda sama wróci do obecnej. Wynik pojawi się w historii poleceń.</p>',
        async()=>{await api(`/probes/${id}/update`,'POST');await saved('Aktualizacja zlecona');},'Aktualizuj do '+offer.available);
}
if(name==='commands'){const rows=await api(`/probes/${id}/commands`);const c={run_tests:'Testy kamer',ota_update:'Aktualizacja programu',reboot:'Restart'};const s={pending:'W kolejce',delivered:'Doręczona',completed:'Wykonana',failed:'Nieudana'};return modal('Zadania sondy',rows.length?table(['Polecenie','Stan','Utworzono','Wynik'],rows.map(r=>[esc(c[r.command]||r.command),esc(s[r.status]||r.status),esc(fmt(r.created_at)),esc(commandDetails[r.result_detail]||r.result_detail||'—')])):empty('Brak zdalnych zadań','Wysłane polecenia pojawią się tutaj.'));
}
if(name==='find-probes'){await refresh(true);const n=(state.probeEnrollment?.discovered||[]).length;return toast(n?`Znalezione sondy: ${n}`:'Nie znaleziono nowych sond w sieci.');}
if(name==='add-found-probe'){
    const found=(state.probeEnrollment?.discovered||[]).find(p=>p.fingerprint===id);
    if(!found)return toast('Ta sonda już się nie zgłasza. Odśwież listę.');
    return formDialog('Dodaj sondę',`<p class="note">MAC: <code>${found.mac_addresses.map(esc).join('</code>, <code>')}</code> · IP: ${esc(found.ip_address||'—')} · Kod: <code>${esc(id.slice(0,8))}</code></p>${foundWarning(found)}
        <p class="note warn">Porównaj kod z dziennikiem sondy: <code>sudo journalctl -u cctv-probe-v2 -n 20</code>. Nazwę i adres MAC można podrobić, a dodana sonda dostaje hasła kamer swojej lokalizacji.</p>`
        +field('Nazwa sondy','name',found.hostname,'text','',true)+selectField('Lokalizacja','location_id',state.locations,'',true)
        +'<p class="subtle">Testy kamer ruszą dopiero po kliknięciu „Uruchom monitoring”.</p>',async b=>{
        const added=await api('/probe-enrollment/found','POST',{fingerprint:id,name:b.name});
        let message='Sonda dodana. Połączy się w ciągu kilkunastu sekund.';
        if(b.location_id)try{await api(`/probes/${added.id}/assignment`,'PUT',{location_id:b.location_id});}
        catch(error){message='Sonda dodana, ale bez lokalizacji: '+error.message;}
        await saved(message);
    },'Dodaj sondę');
}
if(name==='invite-probe-v2')return formDialog('Zaproś sondę v2',field('Nazwa sondy','name','','text','',true),async b=>{
    const invite=await api('/probe-enrollment','POST',b);
    modal('Zaproszenie dla sondy v2',`<p>Adres rejestracji <code>${esc(invite.enrollment_url)}</code></p>
        <p>Identyfikator zaproszenia <code>${esc(invite.id)}</code></p>
        <p>Sekret zaproszenia</p><div class="token">${esc(invite.secret)}</div>
        <p>Wygasa ${esc(fmt(invite.expires_at))}. Przed parowaniem zatrzymaj usługę sondy, a po nim ją uruchom.</p>
        <div class="modal-actions">${button('Skopiuj sekret','copy-secret')}${button('Zamknij','close','','primary')}</div>`);
},'Utwórz zaproszenie');
if(name==='approve-probe-v2')return formDialog('Zatwierdź sondę v2',field('Odcisk klucza z sondy','fingerprint','','text','',true),
    async b=>{await api(`/probe-enrollment/${id}/approve`,'POST',{fingerprint:b.fingerprint.trim().toLowerCase()});await saved();},'Zatwierdź');
if(name==='reject-probe-v2')return confirmAction('Odrzuć zgłoszenie','Zaproszenie zostanie zamknięte.',
    ()=>api(`/probe-enrollment/${id}/reject`,'POST'));
if(name==='assign-probe-v2')return formDialog('Przypisz sondę',selectField('Lokalizacja','location_id',state.locations,byId('probes',id).location_id,true),
    async b=>{await api(`/probes/${id}/assignment`,'PUT',{location_id:b.location_id||null});await saved();});
if(name==='drain-probe-v2')return confirmAction('Wstrzymaj monitoring','Sonda zakończy rozpoczęty pomiar i wyśle wyniki z kolejki.',
    ()=>api(`/probes/${id}/drain`,'POST'));
if(name==='revoke-probe-v2')return confirmAction('Unieważnij certyfikat','Sonda utraci dostęp do centrali, skasuje niewysłane wyniki i wróci na listę znalezionych.',
    ()=>api(`/probes/${id}/revoke`,'POST'),byId('probes',id).name);
if(name==='run-tests'){await api(`/probes/${id}/commands`,'POST',{command:'run_tests'});return toast('Testy zlecone. Wynik pojawi się zwykle po kilku sekundach, w starszych sondach do minuty.');}
if(name==='activate-probe')return confirmAction('Uruchom monitoring w tej lokalizacji',
    'Sonda zacznie testować przypisane kamery. Wykonaj to tylko po potwierdzeniu, że urządzenie stoi w docelowej lokalizacji: '+locationName(byId('probes',id).location_id)+'.',
    ()=>api(`/probes/${id}/activate`,'POST'));
}
async function render(){
 let html='';
 if(page==='dashboard') html=dashboard();
 if(page==='organizations') html=state.organizations.length?'<div class="card-list">'+state.organizations.map(o=>`<article class="row-card"><div><h3>${esc(o.name)}</h3><p>${esc(o.contact_email||'')} · ${esc(o.contact_phone||'')}</p><p>Cel SLA: ${pct(o.sla_uptime_target)}</p></div><div class="actions">${button('Edytuj','edit-organization',o.id)}${button('Archiwizuj','archive-organization',o.id,'quiet')}</div></article>`).join('')+'</div>':empty('Dodaj pierwszego klienta','Zacznij od firmy, którą obsługujesz.','Dodaj klienta','new-organization');
 if(page==='locations') html=state.locations.length?`<div class="overview-list place-list">${overviewHealth().map(overviewRow).join('')}</div>`:empty('Dodaj lokalizację','Każdy obiekt ma własną sondę.','Dodaj lokalizację','new-location');
 if(page==='devices') {
    const where=id=>state.locations.find(l=>l.id===id)?.name||'—';
    const rows=[...state.devices.map(d=>{const [level,word]=cameraWord(d);return {d,kind:'Kamera',tab:'kamery',level,word};}),
        ...state.recorders.map(r=>{const [,word,level]=recorderWord(r);return {d:r,kind:'Rejestrator',tab:'rejestrator',level,word};})]
        .sort((a,b)=>where(a.d.location_id).localeCompare(where(b.d.location_id),'pl',{numeric:true})||a.d.name.localeCompare(b.d.name,'pl',{numeric:true}));
    html=rows.length?`<div class="table-wrap"><table class="device-table"><thead><tr><th>Nazwa</th><th>Lokalizacja</th><th>Typ</th><th>Stan</th></tr></thead><tbody>${rows.map(x=>
        `<tr><td>${x.d.location_id?`<button type="button" class="link" data-action="place-open" data-id="${esc(x.d.location_id+'/'+x.tab)}">${esc(x.d.name)}</button>`:esc(x.d.name)}</td><td>${esc(where(x.d.location_id))}</td><td>${x.kind}</td>
        <td>${stateMark(x.level,x.word)}</td></tr>`).join('')}</tbody></table></div>`
        :empty('Brak urządzeń','Dodaj kamerę lub rejestrator do lokalizacji.','Dodaj urządzenie','new-device');
 }
 if(page==='probes') html=probesPage();
 if(page==='location') html=locationPage();
 if(page==='events') html=state.events.length?table(['Czas','Operator','Działanie','Obiekt'],state.events.map(x=>[esc(fmt(x.occurred_at)),esc(x.actor),esc(eventLabels[x.action]||x.action),esc(x.target_id?.slice(0,8)||'—')])):empty('Dziennik jest pusty','Tu pojawią się działania operatorów i sond.');
 $('#page-body').innerHTML=html;
 if(page==='location'&&place.focus){$(`.place-tab[data-id="${place.focus}"]`)?.focus();place.focus='';}
 $('#overview-search')?.addEventListener('input',e=>{overviewSearch=e.target.value;overviewLimit=overviewPage;$('#overview-results').innerHTML=overviewList(overviewHealth());});
 $('#probe-search')?.addEventListener('input',e=>filterFoundProbes(e.target.value));
 if($('#dashboard-widgets'))await sdk.renderWidgets($('#dashboard-widgets'));
}
const titles={dashboard:'Teraz',location:'Lokalizacja',organizations:'Klienci',locations:'Lokalizacje',devices:'Urządzenia',probes:'Sondy',events:'Dziennik działań'};
for(const [id,title] of Object.entries(titles)) sdk.page({id,title,group:{dashboard:'Monitoring',events:'System'}[id]||'Instalacje',order:{dashboard:0,location:21,organizations:10,locations:20,devices:30,probes:40,events:90}[id],
 description:{dashboard:'Co wymaga uwagi w Twoich lokalizacjach.',organizations:'Klienci i ich lokalizacje.',locations:'Wszystkie miejsca, od tych z problemem.',devices:'Wszystkie kamery i rejestratory. Nazwa otwiera lokalizację.',probes:'Sondy, ich przypisanie i program.'}[id]||'',
 create:id==='probes'?()=>action('add-probe'):
    ['organizations','locations','devices'].includes(id)?()=>edit(id):null,
 createLabel:{organizations:'+ Dodaj klienta',locations:'+ Dodaj lokalizację',devices:'+ Dodaj urządzenie',probes:'+ Dodaj sondę'}[id],
 async render(args=[]){
    page=id;
    if(id==='dashboard')overviewFilter=overviewLevels.some(level=>level.id===args[0])?args[0]:'';
    if(id==='location'){if(place.id!==args[0])place.history=null;place.id=args[0]||'';place.tab=args[1]||'kamery';locationFilter=place.id;}
    // A Użytkownik gets only whether the probes work, not their addresses or controls.
    const keys=['dashboard','organizations','locations','devices',sdk.isAdmin()?'probes':'probes/brief','recorders'];
    if(id==='events')keys.push('events');
    if(id==='probes')keys.push('probe-enrollment');
    // Usage never holds back the rest of the page.
    const usage=(id==='probes'||id==='devices')&&sdk.isAdmin()?loadUsage():null;
    const values=await Promise.all(keys.map(k=>api('/'+k)));
    await usage;
    keys.forEach((k,i)=>state[{'probe-enrollment':'probeEnrollment','probes/brief':'probes'}[k]||k]=values[i]);
    // Teraz shows since when and who took each problem; without the alarm module it simply has no buttons.
    if(id==='dashboard')state.openIncidents=sdk.hasPage('incidents')?await api('/incidents?state=open&limit=1000').catch(()=>[]):[];
    if(id==='location'){
        // Not ?location_id: an incident of a probe serving several places is stored at one of them (location_ids has all).
        state.openIncidents=sdk.hasPage('incidents')&&place.id?await api('/incidents?state=open&limit=1000').catch(()=>[]):[];
        const p=probeAt(place.id);
        if(place.tab==='sonda'&&p&&sdk.isAdmin()){if(probeUi.open!==p.id){probeUi.open=p.id;probeUi.diagnostics=null;}await loadProbeDetails();}
        if(place.tab==='historia'&&place.id)await loadPlaceHistory(place.id);
    }
    sdk.navCount?.('dashboard',state.locations.length?overviewHealth().filter(x=>x.level==='fault').length:0);
    if(id==='probes')await loadProbeDetails();
    await render();
 }, action});
setInterval(tickCountdowns,1000);
setInterval(pollProbeScreen,3000);
}
