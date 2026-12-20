// Etap 10: co i jak często jest sprawdzane. Trzy grupy testów ustawiane na sondzie, wyjątki przy
// kamerze i rejestratorze, zakładka Testy w lokalizacji oraz próba sabotażu jednej kamery.
// Część modułu workspace; index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,button,modal,field,formDialog,api,toast} = sdk;
const {place, state}=W;  // wspólne dane z base.js
const agoText=(...a)=>W.agoText(...a),
    byId=(...a)=>W.byId(...a);

// Co sprawdza każda część: krótko, zwykłymi słowami (pytanie właściciela: „co jest sprawdzane”).
const partHelp={
    'basic.ping':'Czy kamera odpowiada w sieci (ping). Część kamer blokuje ping: wtedy o łączności decyduje port.',
    'basic.port':'Czy kamera przyjmuje połączenie na porcie strumienia wideo (RTSP; przy ONVIF także port ONVIF).',
    'basic.quick':'Co kilka sekund krótkie sprawdzenie, czy kamera jest osiągalna. Gdy zniknie albo wróci, sonda od razu robi pełny test. Sama nie daje wyniku i nie zużywa internetu.',
    'advanced.auth':'Czy kamera przyjmuje login i hasło.',
    'advanced.frame':'Czy ze strumienia da się pobrać klatkę obrazu, czyli czy wideo naprawdę płynie.',
    'picture.covered':'Zasłonięcie, zamalowanie albo oślepienie kamery.',
    'picture.moved':'Kamera patrzy gdzie indziej niż zwykle (obrócona lub przesunięta).',
    'picture.frozen':'Obraz stoi w miejscu: ciągle ta sama klatka.',
    'picture.blurry':'Obraz wyraźnie mniej ostry niż zwykle dla tej kamery. Działa po 7 dniach nauki.',
    'recorder.disks':'Stan dysków rejestratora.',
    'recorder.recording':'Czy pilnowane kanały są nagrywane.',
    'recorder.playback':'Czy nagrania da się odtworzyć (sprawdzane co 6 godzin).',
    'recorder.retention':'Czy nagrania sięgają tak daleko wstecz, jak ustawiono.',
};
const everyText=s=>s===0?'bez przerwy':s<60?`co ${s} s`:s<3600?`co ${s/60} min`:'co godzinę';
const intervalText=s=>!s?'—':s<60?`co ${s} s`:s%3600===0?`co ${s/3600} godz.`:`co ${Math.round(s/60)} min`;
const sourceWords={own:'własne',probe:'z sondy',default:'z sondy'};
const trialWords={covered:'wykryto zakrycie',moved:'wykryto obrót lub przesunięcie',frozen:'wykryto zamrożenie obrazu',ok:'obraz wrócił do normy'};

// Jedna komórka tabeli: które części grupy działają i czy to ustawienie własne kamery.
function groupCell(group,values,sources,extra=''){
    const parts=group.parts.filter(p=>values[group.id]&&values[p.id]);
    const own=[group.id,...group.parts.map(p=>p.id),...(group.id==='picture'?['picture_every_s']:[])].some(k=>sources[k]==='own');
    const text=!values[group.id]||!parts.length?'<span class="muted">wyłączone</span>'
        :parts.length===group.parts.length?'wszystkie':esc(parts.map(p=>p.label).join(', '));
    return `${text}${extra&&parts.length&&values[group.id]?`<small>${esc(extra)}</small>`:''}${own?'<small class="tests-own">własne ustawienie</small>':''}`;
}
const step=(label,value)=>value==null?`<span class="muted">${label} —</span>`:value?`${label} ✓`:`<strong class="red">${label} ✗</strong>`;
function lastCell(c){
    const l=c.last;
    if(!l)return '<span class="muted">jeszcze bez testu</span>';
    return `${step('Ping',l.ping)} · ${step('Port',l.port)} · ${step('Hasło',l.auth)} · ${step('Obraz',l.frame)}<small>${esc(agoText(l.at))}</small>`;
}
async function loadPlaceTests(id){
    try{place.tests=await api(`/locations/${id}/tests`);place.testsError='';}
    catch(error){place.tests=null;place.testsError=error.message;}
}
function placeTests(loc){
    if(place.testsError)return `<p class="note warn">Nie udało się wczytać testów: ${esc(place.testsError)}</p>`;
    const t=place.tests;
    if(!t||t.location_id!==loc.id)return '<p class="muted">Wczytywanie…</p>';
    const groups=Object.fromEntries(t.groups.map(g=>[g.id,g]));
    const head=t.probe
        ?`<div class="tests-head"><p>Ustawienia sondy <strong>${esc(t.probe.name)}</strong> obowiązują wszystkie jej kamery. Przy kamerze możesz je zmienić.
            Pełny test ${esc(intervalText(t.scan_interval_s))}, szybkie wykrywanie awarii ${t.quick_interval_s?esc(intervalText(t.quick_interval_s)):'wyłączone'}, rejestrator ${esc(intervalText(t.recorder_every_s))}.</p>
            <div class="actions">${button('Ustawienia testów sondy','tests-probe',t.probe.id,'primary')}</div></div>`
        :'<p class="note">Ta lokalizacja nie ma sondy: nic nie jest sprawdzane.</p>';
    const rows=t.cameras.map(c=>[
        `<strong>${esc(c.name)}</strong>${c.is_active?'':'<small class="muted">wyłączona</small>'}${c.trial?'<small class="tests-trial">trwa próba sabotażu</small>':''}`,
        groupCell(groups.basic,c.values,c.sources,c.values['basic.quick']&&t.quick_interval_s?'szybkie '+intervalText(t.quick_interval_s):''),
        groupCell(groups.advanced,c.values,c.sources),
        groupCell(groups.picture,c.values,c.sources,'obraz '+everyText(c.values.picture_every_s)),
        esc(intervalText(c.scan_interval_s))+(c.own_interval?'<small class="tests-own">własny odstęp</small>':''),
        lastCell(c),
        `<div class="actions tests-actions">${button('Ustaw','tests-device',c.id)}${c.is_active?button('Sprawdź teraz','test-device',c.id):''}${c.is_active?button('Próba sabotażu','trial-open',c.id):''}</div>`,
    ]);
    const cams=rows.length?`<div class="table-wrap tests-table"><table><thead><tr><th>Kamera</th><th>Podstawowe</th><th>Zaawansowane</th><th>Perymetryczne obrazu</th><th>Pełny test</th><th>Ostatni test</th><th><span class="hidden-title">Działania</span></th></tr></thead>
        <tbody>${rows.map(r=>`<tr>${r.map(x=>`<td>${x}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:'<p class="muted">Brak kamer w tej lokalizacji.</p>';
    const recs=t.recorders.length?`<h3>Rejestratory</h3><div class="table-wrap tests-table"><table><thead><tr><th>Rejestrator</th><th>Testy rejestratora</th><th>Ostatnie sprawdzenie</th><th><span class="hidden-title">Działania</span></th></tr></thead><tbody>
        ${t.recorders.map(r=>`<tr><td><strong>${esc(r.name)}</strong></td><td>${groupCell(groups.recorder,r.values,r.sources)}</td><td>${r.last_checked_at?esc(agoText(r.last_checked_at)):'<span class="muted">—</span>'}</td><td><div class="actions tests-actions">${button('Ustaw','tests-recorder',r.id)}</div></td></tr>`).join('')}</tbody></table></div>`:'';
    const help=`<details class="probe-fold"><summary>Co sprawdza każdy test</summary>${t.groups.map(g=>`<h4 class="probe-sub">${esc(g.label)}</h4><ul class="tests-help">${g.parts.map(p=>`<li><strong>${esc(p.label)}</strong> — ${esc(partHelp[p.id]||'')}</li>`).join('')}</ul>`).join('')}
        <p class="muted">„Sprawdź teraz” zleca pełny test kamery ze wszystkimi krokami, także wyłączonymi; wynik pojawi się w kolumnie Ostatni test. Miniatury w panelu nie są testem.</p></details>`;
    return head+cams+recs+help;
}

// Ustawienia sondy: pola wyboru grup i ich części.
async function probeTestsDialog(id){
    const t=await api(`/probes/${id}/tests`);
    const box=(key,label,checked,cls='')=>`<label class="tests-check ${cls}"><input type="checkbox" data-key="${esc(key)}" ${checked?'checked':''}> ${esc(label)}</label>`;
    const sets=t.groups.map(g=>`<fieldset class="tests-group"><legend>${box(g.id,g.label,t.profile[g.id],'tests-group-name')}</legend>
        ${g.parts.map(p=>box(p.id,p.label,t.profile[p.id])+`<small class="field-hint">${esc(partHelp[p.id]||'')}</small>`).join('')}
        ${g.id==='picture'?`<label>Jak często sprawdzać obraz<select name="picture_every_s">${t.every_choices.map(s=>`<option value="${s}" ${s===t.profile.picture_every_s?'selected':''}>${esc(everyText(s))}${s===0?' (wykrycie w kilka sekund, większe obciążenie sondy)':''}</option>`).join('')}</select></label>`:''}</fieldset>`).join('');
    const where=t.locations.map(x=>x.name).join(', ')||'brak lokalizacji';
    formDialog('Testy sondy · '+t.name,`<p class="field-hint">Obowiązują ${t.cameras} kamer w: ${esc(where)}. Przy każdej kamerze można je zmienić.</p>${sets}
        ${field('Pełny test kamery co (sekundy)','scan_interval_s',t.scan_interval_s,'number','Od 30 do 86400 sekund. Pełny test to kolejno: ping, port, logowanie, klatka obrazu (te, które są włączone).',true)}
        ${field('Szybkie wykrywanie awarii co (sekundy)','quick_interval_s',t.quick_interval_s,'number','Od 5 do 300 sekund, 0 wyłącza dla całej sondy.',true)}`,
        async values=>{
            const profile={};
            for(const el of document.querySelectorAll('#edit-form [data-key]'))profile[el.dataset.key]=el.checked;
            profile.picture_every_s=Number(values.picture_every_s);
            await api(`/probes/${id}/tests`,'PUT',{profile,scan_interval_s:Number(values.scan_interval_s),quick_interval_s:Number(values.quick_interval_s)});
            $('#modal').close();
            toast('Zapisano. Sonda zastosuje nowe testy w ciągu minuty.');
            await reloadTests();
        });
}
// Wyjątki kamery lub rejestratora: „jak sonda”, włączone albo wyłączone.
function choice(key,label,t,hint=''){
    const inherited=t.base[key]?'włączone':'wyłączone';
    const own=key in t.own?(t.own[key]?'on':'off'):'';
    return `<label class="tests-choice">${esc(label)}<select name="${esc(key)}">
        <option value="" ${own===''?'selected':''}>Jak sonda (${inherited})</option>
        <option value="on" ${own==='on'?'selected':''}>Włączone</option>
        <option value="off" ${own==='off'?'selected':''}>Wyłączone</option></select>${hint?`<small class="field-hint">${esc(hint)}</small>`:''}</label>`;
}
async function ownTestsDialog(kind,id){
    const t=await api(`/${kind}/${id}/tests`);
    const sets=t.groups.map(g=>`<fieldset class="tests-group"><legend>${esc(g.label)}</legend>${choice(g.id,'Cała grupa',t)}
        ${g.parts.map(p=>choice(p.id,p.label,t,partHelp[p.id])).join('')}
        ${g.id==='picture'?`<label>Jak często sprawdzać obraz<select name="picture_every_s"><option value="">Jak sonda (${esc(everyText(t.base.picture_every_s))})</option>
            ${t.every_choices.map(s=>`<option value="${s}" ${t.own.picture_every_s===s?'selected':''}>${esc(everyText(s))}</option>`).join('')}</select></label>`:''}</fieldset>`).join('');
    const interval=kind==='devices'?field('Własny odstęp pełnego testu (sekundy)','scan_interval_s',t.scan_interval_s??'','number',`Puste: jak sonda (${intervalText(t.location_scan_interval_s)}).`):'';
    formDialog(`Testy · ${t.name}`,`<p class="field-hint">${t.probe?`Ustawienia sondy ${esc(t.probe.name)} obowiązują, dopóki nie wybierzesz inaczej.`:'Ta lokalizacja nie ma sondy.'}</p>${sets}${interval}`,
        async values=>{
            const own={};
            for(const [key,value] of Object.entries(values)){
                if(key==='scan_interval_s'||value==='')continue;
                own[key]=key==='picture_every_s'?Number(value):value==='on';
            }
            const body={own};
            if(kind==='devices')body.scan_interval_s=values.scan_interval_s?Number(values.scan_interval_s):null;
            await api(`/${kind}/${id}/tests`,'PUT',body);
            $('#modal').close();
            toast('Zapisano. Sonda zastosuje zmianę w ciągu minuty.');
            await reloadTests();
        });
}
async function reloadTests(){
    if(place.tab==='testy'&&place.id){await loadPlaceTests(place.id);await W.render?.();}
}

// Próba sabotażu: 10 minut oglądania bez przerwy, wynik na żywo, powiadomienie tylko do Ciebie.
let trialTimer=null;
function trialBody(t){
    const left=t.until?Math.max(0,Math.round((Date.parse(t.until)-Date.now())/1000)):0;
    const found=t.found.length?`<ul class="tests-found">${t.found.map(x=>`<li><time>${esc(fmt(x.at))}</time> ${esc(trialWords[x.kind]||x.kind)}</li>`).join('')}</ul>`:'<p class="muted">Jeszcze nic nie wykryto.</p>';
    const l=t.latest;
    const numbers=l?`<p class="facts-line">Ostatni obraz ${esc(agoText(l.at))}: jasność ${Math.round(l.brightness)}, kontrast ${Math.round(l.contrast)}${l.change==null?'':', zmiana '+Math.round(l.change)}</p>`:'';
    return `${t.running?`<p class="note" role="status">Próba trwa jeszcze ${Math.floor(left/60)} min ${left%60} s. Zasłoń kamerę, obróć ją albo zatrzymaj obraz.
        Sonda patrzy bez przerwy, więc wynik pojawi się tu w kilka sekund. Powiadomienie dostaniesz tylko Ty; nie powstaje alarm i nie liczy się do SLA.</p>`
        :'<p class="note">Próba zakończona. Kamera wróciła do swoich ustawień testów.</p>'}
        <h3 class="probe-first">Co wykryła sonda</h3>${found}${numbers}
        <p class="field-hint">Rozmazanie nie jest częścią próby: wymaga 7 dni nauki normalnej ostrości.</p>
        <div class="modal-actions">${t.running?button('Zakończ próbę','trial-stop',t.device_id,'danger'):button('Nowa próba','trial-start',t.device_id,'primary')}<button type="button" class="secondary" data-action="close">Zamknij</button></div>`;
}
function showTrial(t){
    modal('Próba sabotażu · '+t.name,trialBody(t));
    clearInterval(trialTimer);
    if(!t.running)return;
    trialTimer=setInterval(async()=>{
        if(!$('#modal').open){clearInterval(trialTimer);return;}
        try{const next=await api(`/devices/${t.device_id}/trial`);$('#modal-body').innerHTML=trialBody(next);if(!next.running)clearInterval(trialTimer);}
        catch{/* następna próba odczytu za 2 s */}
    },2000);
}
async function trialOpen(id){
    const t=await api(`/devices/${id}/trial`);
    if(t.running)return showTrial(t);
    const name=byId('devices',id)?.name||t.name;
    modal('Próba sabotażu · '+name,`<p>Przez 10 minut sonda będzie oglądać kamerę <strong>${esc(name)}</strong> bez przerwy i sprawdzać zakrycie, obrót i zamrożenie obrazu, niezależnie od ustawień testów.</p>
        <p>Gdy coś wykryje, zobaczysz to tu, a powiadomienie dostaniesz tylko Ty. Nikt inny nie dostanie alarmu i próba nie liczy się do SLA.</p>
        <div class="modal-actions"><button type="button" class="secondary" data-action="close">Anuluj</button>${button('Zacznij próbę','trial-start',id,'primary')}</div>`);
}
async function trialStart(id){showTrial(await api(`/devices/${id}/trial`,'POST'));await reloadTests();}
async function trialStop(id){showTrial(await api(`/devices/${id}/trial`,'DELETE'));await reloadTests();}

Object.assign(W,{loadPlaceTests, ownTestsDialog, placeTests, probeTestsDialog, trialOpen, trialStart, trialStop});
}
