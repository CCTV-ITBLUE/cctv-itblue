// Kamery i rejestratory: karty, odczyty, import i ustawienia rejestratora.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
const {S, advice, answerLevels, cameraProfiles, channelStates, diskStates, playbackStates, previewMessages, state}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const ago=(...a)=>W.ago(...a),
    agoText=(...a)=>W.agoText(...a),
    byId=(...a)=>W.byId(...a),
    cameraInterval=(...a)=>W.cameraInterval(...a),
    countdown=(...a)=>W.countdown(...a),
    edit=(...a)=>W.edit(...a),
    elapsedText=(...a)=>W.elapsedText(...a),
    locationName=(...a)=>W.locationName(...a),
    orgName=(...a)=>W.orgName(...a),
    pause=(...a)=>W.pause(...a),
    plural=(...a)=>W.plural(...a),
    previewMessage=(...a)=>W.previewMessage(...a),
    probeAt=(...a)=>W.probeAt(...a),
    recorderTitle=(...a)=>W.recorderTitle(...a),
    waitForPreview=(...a)=>W.waitForPreview(...a);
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
// Pilnowanie obrazu (centrala 1.17.0): tryb kamery, liczby obrazu i nauka normalnego obrazu.
const imageModes={off:'wyłączone',patrol:'obchód (co około 45 s)',guard:'ochrona (stały podgląd, alarm po około 10 s)'};
function spark(values,label){
    const points=values.filter(v=>v!=null);
    if(points.length<2)return '';
    const top=Math.max(...points)||1,w=300,h=48;
    const path=values.map((v,i)=>v==null?null:`${(i/(values.length-1)*w).toFixed(1)},${(h-2-(v/top)*(h-4)).toFixed(1)}`).filter(Boolean).join(' ');
    return `<figure class="spark"><svg viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(label)}"><polyline points="${path}" fill="none" stroke="currentColor" stroke-width="2"/></svg><figcaption>${esc(label)}</figcaption></figure>`;
}
function pictureFacts(p){
    const l=p.latest;
    const state=p.mode==='off'?'Sprawdzanie obrazu jest wyłączone dla tej kamery.'
        :p.learning?`Uczy się normalnego obrazu: ${p.learned_days} z ${p.learn_days} dni. Obrócenie, zamrożenie i zakrycie jasną lub płaską zasłoną są wykrywane od razu. Zakrycie, które daje ciemny obraz, po 2 dniach (wtedy wiadomo już, kiedy kamera ma noc), rozmazanie po 7 dniach.`
        :'Obraz jest pilnowany: zakrycie, obrócenie, zamrożenie i rozmazanie.';
    const numbers=l?`<div class="facts"><p><span>Jasność</span>${Math.round(l.brightness)} z 255</p><p><span>Kontrast</span>${esc(String(Math.round(l.contrast)))}</p>
        <p><span>Ostrość</span>${esc(String(Math.round(l.sharpness)))}</p><p><span>Tryb kamery</span>${l.night?'nocny (podczerwień)':l.night===false?'dzienny':'—'}</p>
        <p><span>Pomiar</span>${esc(fmt(l.at))}</p></div>${spark(p.day.map(x=>x.sharpness),'Ostrość w ostatniej dobie')}`
        :'<p>Brak liczb obrazu. Pojawią się po aktualizacji programu sondy do wersji 1.7.0.</p>';
    return `<p class="advice">${esc(state)}</p>${numbers}`;
}
async function showPicture(id){
    const device=byId('devices',id);
    if(!device)return;
    const p=await api(`/devices/${id}/image`);
    const title='Obraz · '+device.name;
    if(!sdk.isAdmin())return modal(title,pictureFacts(p)+'<div class="modal-actions"><button type="button" class="secondary" data-action="close">Zamknij</button></div>');
    const room=p.more_guard==null?'':`<p class="field-hint">Sonda tej lokalizacji udźwignie jeszcze ${esc(plural(p.more_guard,'kamerę','kamery','kamer'))} w ochronie.</p>`;
    formDialog(title,pictureFacts(p)
        +selectField('Pilnowanie obrazu','mode',Object.entries(imageModes).map(([key,name])=>({id:key,name})),p.mode)
        +room+'<p class="field-hint">Ochrona utrzymuje stałe połączenie z kamerą: wybieraj ją dla wejść, kas i miejsc narażonych na sabotaż. Po przestawieniu kamery użyj przycisku „Obraz zmienił się celowo”.</p>'
        +`<div class="actions">${button('Obraz zmienił się celowo, ucz się od nowa','picture-learn',id,'quiet')}</div>`,
        async values=>{
            await api(`/devices/${id}/image`,'PUT',{mode:values.mode});
            $('#modal').close();
            toast('Zapisano. Sonda zmieni sposób pilnowania w ciągu minuty.');
            await refresh();
        });
}
const stateLabel = (codes,code)=>codes[code] || (code==null?'Brak danych':'Kod '+code);
const diskCapacity = mb=>mb==null?'—':new Intl.NumberFormat('pl-PL').format(mb)+' MB';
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
        selectField('Lokalizacja','location_id',state.locations,item.location_id || S.locationFilter)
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
Object.assign(W,{showPicture, imageModes, spark, channelCamera, channelName, channelNames, clockText, daysBack, daysText, deviceCard, diskAnswer, diskCapacity, editChannel, editProbeLocations, editRecorder, importable, playbackAnswer, problemTexts, recorderBadge, recorderCard, recorderCheck, recorderWord, recordingAnswer, recordingLine, runImport, showChannels, showImport, showRecorderInspection, stateLabel});
}
