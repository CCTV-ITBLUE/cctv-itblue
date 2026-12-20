// Obsługa przycisków modułu.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
const {S, commandDetails, nowOpen, place, probeUi, screenLimit, state}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const byId=(...a)=>W.byId(...a),
    chooseLiveStream=(...a)=>W.chooseLiveStream(...a),
    confirmAction=(...a)=>W.confirmAction(...a),
    edit=(...a)=>W.edit(...a),
    editChannel=(...a)=>W.editChannel(...a),
    editProbeLocations=(...a)=>W.editProbeLocations(...a),
    editRecorder=(...a)=>W.editRecorder(...a),
    foundWarning=(...a)=>W.foundWarning(...a),
    loadProbeDetails=(...a)=>W.loadProbeDetails(...a),
    locationName=(...a)=>W.locationName(...a),
    onProbesPage=(...a)=>W.onProbesPage(...a),
    openProbe=(...a)=>W.openProbe(...a),
    pollProbeScreen=(...a)=>W.pollProbeScreen(...a),
    render=(...a)=>W.render(...a),
    showChannels=(...a)=>W.showChannels(...a),
    showImport=(...a)=>W.showImport(...a),
    showLive=(...a)=>W.showLive(...a),
    showLiveGrid=(...a)=>W.showLiveGrid(...a),
    showRecorderInspection=(...a)=>W.showRecorderInspection(...a),
    showUsage=(...a)=>W.showUsage(...a),
    showPicture=(...a)=>W.showPicture(...a),
    showLoad=(...a)=>W.showLoad(...a);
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
if(name==='location-drill')return formDialog('Próbny alarm · '+locationName(id),'<p>Wysłać próbny alarm? Dostaną go wszyscy, którzy dostają awarie tej lokalizacji, według swoich ustawień kanałów, tak jak awarię sondy (ta przychodzi także w ciszy nocnej). Po wysłaniu zobaczysz, komu i po ilu sekundach dotarł. Próba trwa 10 minut, także po przyjęciu.</p>',async()=>{const r=await api(`/locations/${id}/drill`,'POST');$('#modal').close();toast('Próbny alarm wysłany.');navigate('incidents/'+r.id);},'Wyślij próbę');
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
if(name==='overview-incidents')return navigate('incidents');
if(name==='now-all'){S.nowAll=true;return render();}
if(name==='now-fold'){nowOpen.has(id)?nowOpen.delete(id):nowOpen.add(id);return render();}
if(name==='thumb-again')return W.thumbAgain(id);
if(name==='load-history')return W.loadHistory(id);
if(name==='place-filter'){place.problems=!!id;return render();}
if(name==='now-take'){
    try{await api(`/incidents/${id}/ack`,'POST');}catch(error){return toast(error.message||'Nie udało się przyjąć alarmu. Spróbuj ponownie.');}
    return sdk.saved('Przyjęto alarm');
}
if(name==='now-ack'){
    const waiting=(state.openIncidents||[]).filter(i=>!i.acknowledged_at&&(i.location_ids||[i.location_id]).includes(id));
    const results=await Promise.allSettled(waiting.map(incident=>api(`/incidents/${incident.id}/ack`,'POST')));
    const done=results.filter(r=>r.status==='fulfilled').length;
    return sdk.saved(done===waiting.length?(done>1?`Przyjęto ${done} awarie`:'Przyjęto awarię'):`Przyjęto ${done} z ${waiting.length}. Spróbuj ponownie.`);
}
if(name==='tests-probe')return W.probeTestsDialog(id);
if(name==='tests-device')return W.ownTestsDialog('devices',id);
if(name==='tests-recorder')return W.ownTestsDialog('recorders',id);
if(name==='trial-open')return W.trialOpen(id);
if(name==='trial-start')return W.trialStart(id);
if(name==='trial-stop')return W.trialStop(id);
if(name==='probe-go'){probeUi.open=id;probeUi.view='state';probeUi.diagnostics=null;probeUi.scrollTo=true;return navigate('probes');}
if(name==='location-open'){S.locationFilter=id;return navigate('location/'+id);}
if(name==='place-open'){const [loc,tab]=id.split('/');S.locationFilter=loc;return navigate(`location/${loc}/${tab||'kamery'}`);}
if(name==='place-tab'){place.focus=id;return navigate(`location/${place.id}/${id}`);}
if(name==='place-back')return navigate('locations');
if(name==='place-report')return navigate('reports');
if(name==='place-probe-screen'){probeUi.open=id;probeUi.view='screen';S.screenUntil=Date.now()+screenLimit;return navigate('probes');}
if(name.startsWith('archive-')){const kind=mapping[name.split('-')[1]],item=byId(kind,id);return confirmAction('Archiwizuj: '+item.name,'Obiekt przestanie być monitorowany i zniknie z aktywnych list. Historia pozostanie w bazie.',()=>api(`/${kind}/${id}/archive`,'POST'),item.name);}
if(name==='unfreeze')return confirmAction('Wznów testy kamery','Upewnij się, że dane logowania są poprawne. Ponowne dwa odrzucenia autoryzacji znów zawieszą testy.',()=>api(`/devices/${id}/unfreeze`,'POST'));
if(name==='location-maintenance-plan')return formDialog('Zaplanuj serwis · '+locationName(id),field('Początek','starts_at','','datetime-local','Czas według strefy tej przeglądarki.',true)+field('Koniec','ends_at','','datetime-local','',true)+field('Powód','reason','','text','',true)+'<p class="note">Okno obejmuje wszystkie kamery w lokalizacji. Zaplanowane pomiary pokrywające się z serwisem są wyłączane z SLA.</p>',async b=>{b.starts_at=new Date(b.starts_at).toISOString();b.ends_at=new Date(b.ends_at).toISOString();await api(`/locations/${id}/maintenance`,'POST',b);await saved('Zaplanowano serwis lokalizacji');});
if(name==='history'){const rows=await api(`/devices/${id}/history`);return modal('Historia: '+byId('devices',id).name,`<p class="subtle">Ostatnie 200 pomiarów; czas według strefy przeglądarki.</p>`+(rows.length?table(['Czas','Diagnoza','Ping','TCP','RTSP','Klatka'],rows.map(r=>[esc(fmt(r.tested_at)),badge(r.outcome),...[r.ping_ok,r.tcp_rtsp_ok,r.auth_ok,r.frame_ok].map(x=>x===null?'—':x?'✓':'×')])):empty('Czekamy na pierwszy pomiar','Sprawdź, czy sonda jest połączona i przypisana do lokalizacji.')));}
if(name==='probe-open'){
    probeUi.open=openProbe()?.id===id?null:id;
    probeUi.diagnostics=null;
    await render();
    S.screenUntil=Date.now()+screenLimit;
    await loadProbeDetails();
    return onProbesPage()?render():undefined;
}
if(name==='probe-screen-resume'){S.screenUntil=Date.now()+screenLimit;return pollProbeScreen();}
if(name==='probe-view'){probeUi.view=id;S.screenUntil=Date.now()+screenLimit;await render();return pollProbeScreen();}
if(name==='add-probe'){
    if(!state.probeEnrollment?.enabled)return toast('Rejestracja sond jest wyłączona w ustawieniach centrali.');
    probeUi.adding=!probeUi.adding;
    await render();
    return $('#probe-search')?.focus();
}
if(name==='probe-usage')return showUsage(id);
if(name==='probe-load')return showLoad(id);
if(name==='picture')return showPicture(id);
if(name==='picture-learn')return confirmAction('Ucz się obrazu od nowa',
    'Zrób to po celowym przestawieniu kamery albo zmianie oświetlenia. Alarm o obróceniu i rozmazaniu tej kamery się zamknie, a nauka normalnego obrazu zacznie się od nowa.',
    ()=>api(`/devices/${id}/image/learn`,'POST'));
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
Object.assign(W,{action});
}
