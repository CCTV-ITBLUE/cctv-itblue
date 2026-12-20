// Dodawanie sond i formularze edycji.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
const {S, cameraProfiles, state}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const byId=(...a)=>W.byId(...a),
    loadParameters=(...a)=>W.loadParameters(...a),
    parameterSummary=(...a)=>W.parameterSummary(...a),
    previewMessage=(...a)=>W.previewMessage(...a),
    showImport=(...a)=>W.showImport(...a),
    waitForPreview=(...a)=>W.waitForPreview(...a);
const probeText=p=>[p.hostname,p.ip_address,...p.mac_addresses,p.fingerprint.slice(0,8)].join(' ').toLowerCase();
const plainMac=x=>x.toLowerCase().replace(/[^0-9a-z]/g,'');
const probeMatches=p=>{const q=S.probeSearch.trim().toLowerCase();return !q||probeText(p).includes(q)||(plainMac(q)&&plainMac(p.mac_addresses.join(' ')).includes(plainMac(q)));};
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
        <div class="toolbar"><label>Szukaj po adresie MAC, nazwie lub IP<input id="probe-search" data-keep-focus type="search" value="${esc(S.probeSearch)}" autocomplete="off"></label>${button('Szukaj ponownie','find-probes')}</div>
        <p id="probe-search-empty" class="note" ${found.some(probeMatches)?'hidden':''}>${found.length?'Żadna znaleziona sonda nie pasuje do wyszukiwania.':'Nie znaleziono nowych sond. Sprawdź, czy urządzenie jest włączone i podłączone do tej samej sieci.'}</p>
        ${info.incomplete?'<p class="note warn">Zgłasza się zbyt wiele urządzeń i lista jest niepełna. Nie dodawaj sond, dopóki nie wyjaśnisz przyczyny.</p>':''}
        <details><summary>Inne sposoby dodania</summary><div class="actions">
        ${button('Utwórz zaproszenie','invite-probe-v2','','quiet')}</div></details></section>${found.map(foundProbe).join('')}${cards.join('')}`;
}
function filterFoundProbes(value){
    S.probeSearch=value;
    const found=state.probeEnrollment?.discovered||[];
    for(const card of document.querySelectorAll('[data-found]'))card.hidden=!probeMatches(found.find(p=>p.fingerprint===card.dataset.found));
    const none=$('#probe-search-empty');
    none.hidden=found.some(probeMatches);
    if(found.length)none.textContent='Żadna znaleziona sonda nie pasuje do wyszukiwania.';
}
function edit(kind,id){const item=id?byId(kind,id):{};
if(kind==='organizations')formDialog(id?'Edytuj klienta':'Nowy klient',field('Nazwa firmy','name',item.name,'text','',true)+field('E-mail kontaktowy','contact_email',item.contact_email,'email')+field('Telefon','contact_phone',item.contact_phone)+field('Docelowe SLA (%)','sla_uptime_target',item.sla_uptime_target??99.5,'number'),async b=>{b.sla_uptime_target=Number(b.sla_uptime_target);await api('/organizations'+(id?'/'+id:''),id?'PUT':'POST',b);await saved('Klient zapisany');});
if(kind==='locations'){if(!state.organizations.length){toast('Najpierw dodaj klienta.');return edit('organizations');}formDialog(id?'Edytuj lokalizację':'Nowa lokalizacja',selectField('Klient','organization_id',state.organizations,item.organization_id)+field('Nazwa obiektu','name',item.name,'text','',true)+field('Adres','address',item.address)+field('Strefa czasowa','timezone_name',item.timezone_name||'Europe/Warsaw','text',id?'Klient i strefa są stałe, aby zachować historię raportów.':'Np. Europe/Warsaw',true)+(id?'<p class="field-hint">Co i jak często jest sprawdzane, ustawiasz na sondzie: zakładka Testy tej lokalizacji albo karta sondy.</p>':field('Pełny test kamer co (sekundy)','scan_interval_s',item.scan_interval_s||300,'number','Pełny test: logowanie i obraz. Od 30 do 86400 sekund. Później zmienisz go w ustawieniach testów sondy.',true)+field('Szybkie wykrywanie awarii co (sekundy)','quick_interval_s',item.quick_interval_s??10,'number','Od 5 do 300 sekund, 0 wyłącza. Nie zużywa internetu.',true)),async b=>{if(b.scan_interval_s!==undefined)b.scan_interval_s=Number(b.scan_interval_s);if(b.quick_interval_s!==undefined)b.quick_interval_s=Number(b.quick_interval_s);await api('/locations'+(id?'/'+id:''),id?'PUT':'POST',b);await saved('Lokalizacja zapisana');});if(id){$('[name="organization_id"]').disabled=true;$('[name="timezone_name"]').readOnly=true;$('#edit-form').addEventListener('formdata',e=>e.formData.set('organization_id',item.organization_id));}}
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
        selectField('Lokalizacja','location_id',state.locations,item.location_id||S.locationFilter)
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
Object.assign(W,{confirmAction, edit, filterFoundProbes, foundProbe, foundWarning, plainMac, probeMatches, probeText, probeV2Enrollment});
}
