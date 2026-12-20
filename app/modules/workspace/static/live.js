// Podgląd obrazu: test połączenia z kamerą i podgląd na żywo.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
const {S, liveGridSize, liveMinutes, state}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const locationName=(...a)=>W.locationName(...a),
    previewMessage=(...a)=>W.previewMessage(...a);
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
    S.liveView?.abort();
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
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
function openLiveWindow(title,tiles,extra=''){
    S.liveView?.abort();
    const view=new AbortController();
    // Sonda ma limit podglądów, więc nowe ruszają dopiero po zwolnieniu poprzednich.
    view.freed=Promise.allSettled(S.liveView?.players||[]);
    view.players=[];
    S.liveView=view;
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
Object.assign(W,{askStillWatching, chooseLiveStream, liveCameras, loadParameters, openLiveWindow, parameterSummary, pause, playLive, profileLabel, runLive, savedCameraConnection, showLive, showLiveGrid, waitForPreview});
}
