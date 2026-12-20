// Miniatury z kamer w kaflach lokalizacji i na kartach alarmów (centrala 1.18.0, sonda 1.8.0).
// Zdjęcia są pobierane tylko, gdy ktoś patrzy na stronę: co 3 minuty i na przycisk „Odśwież obraz”.
// Trzymane tylko w pamięci tej karty przeglądarki, jako data: (CSP nie dopuszcza blob:).
export function install(W,sdk){
const {esc,api,toast}=sdk;
const EVERY=180000, POLL=5000, POLLS=24, OLD=600000;
const pictures=new Map();   // id kamery -> {at, url}
const asked=new Map();      // id lokalizacji -> czas ostatniego pytania
const polling=new Set();    // lokalizacje, na które sonda właśnie robi zdjęcia
const unsupported=new Set();// lokalizacje ze starszą sondą: zostaje ikona i „Podgląd”
const supported=new Set();  // lokalizacje, których sonda robi zdjęcia (przycisk „Odśwież obraz”)
function clock(iso){const d=new Date(iso);return isNaN(d)?'':d.toLocaleTimeString('pl-PL',{hour:'2-digit',minute:'2-digit'});}
// Fragment HTML do .cam-media / .now-media: zdjęcie, jeśli jest, i czas jego zrobienia.
function thumbImage(id){
    const p=pictures.get(id);
    // Starsze niż 10 minut: zdjęcie mogłoby wprowadzić w błąd (kamera mogła się zmienić).
    if(p&&Date.now()-Date.parse(p.at)>OLD){pictures.delete(id);return '';}
    return p?`<img class="thumb" src="${esc(p.url)}" alt=""><span class="thumb-at">zdjęcie z ${esc(clock(p.at))}</span>`:'';
}
function thumbMedia(id,location){thumbImage(id);return `data-thumb="${esc(id)}" data-thumb-location="${esc(location||'')}"${pictures.has(id)?' data-has-thumb="1"':''}`;}
function onScreen(){
    const places=new Map();
    for(const el of document.querySelectorAll('#page-body [data-thumb]')){
        const loc=el.dataset.thumbLocation;if(!loc)continue;
        if(!places.has(loc))places.set(loc,new Set());
        places.get(loc).add(el.dataset.thumb);
    }
    return places;
}
async function load(id,at){
    const response=await fetch(`/api/v1/devices/${encodeURIComponent(id)}/thumbnail`,{credentials:'same-origin',cache:'no-store'}).catch(()=>null);
    if(!response||!response.ok)return false;
    const blob=await response.blob();
    const url=await new Promise(done=>{const r=new FileReader();r.onload=()=>done(String(r.result));r.onerror=()=>done('');r.readAsDataURL(blob);});
    if(!url.startsWith('data:image/jpeg;base64,'))return false;
    pictures.set(id,{at:response.headers.get('X-Taken-At')||at,url});
    return true;
}
function paint(id){
    for(const el of document.querySelectorAll(`#page-body [data-thumb="${CSS.escape(id)}"]`)){
        el.querySelectorAll('.thumb,.thumb-at').forEach(x=>x.remove());
        el.insertAdjacentHTML('afterbegin',thumbImage(id));
        el.dataset.hasThumb='1';
    }
}
async function ask(location,ids,again=false){
    const body=again?{device_ids:ids,again:true}:{device_ids:ids};
    const answer=await api(`/locations/${location}/thumbnails`,'POST',body).catch(()=>null);
    if(!answer)return null;
    // null: sonda chwilowo nie pyta o pracę; o jej wersji nic nie wiadomo, spróbujemy później.
    if(answer.supported===false){unsupported.add(location);supported.delete(location);return answer;}
    if(answer.supported===true){unsupported.delete(location);supported.add(location);}
    const fresh=Object.entries(answer.thumbnails||{}).filter(([id,x])=>pictures.get(id)?.at!==x.at&&ids.includes(id));
    for(const [id,x] of fresh)if(await load(id,x.at))paint(id);
    return answer;
}
async function follow(location,ids,again=false){
    if(polling.has(location))return;
    polling.add(location);
    try{
        let answer=await ask(location,ids,again);
        for(let n=0;answer?.pending&&n<POLLS;n++){
            await new Promise(r=>setTimeout(r,POLL));
            if(document.hidden)break;
            answer=await ask(location,ids);
        }
    }finally{polling.delete(location);}
}
// Co kilkanaście sekund: lokalizacje na ekranie, o które nie pytano od 3 minut.
function tick(){
    if(document.hidden)return;
    const now=Date.now();
    for(const [location,ids] of onScreen()){
        if(unsupported.has(location)&&now-(asked.get(location)||0)<EVERY*5)continue;
        if(now-(asked.get(location)||0)<EVERY)continue;
        asked.set(location,now);
        follow(location,[...ids]);
    }
}
async function again(id){
    const el=document.querySelector(`#page-body [data-thumb="${CSS.escape(id)}"]`);
    const location=el?.dataset.thumbLocation;
    if(!location)return;
    if(unsupported.has(location))return toast('Zaktualizuj sondę do wersji 1.8.0, aby widzieć zdjęcia z kamer.');
    if(polling.has(location))return toast('Sonda właśnie robi zdjęcia w tej lokalizacji. Spróbuj za chwilę.');
    toast('Sonda robi zdjęcie. To potrwa kilka sekund.');
    await follow(location,[id],true);
}
// Po każdym narysowaniu strony: nowe kafle mogą potrzebować zdjęć.
function afterRender(){setTimeout(tick,0);}
document.addEventListener('visibilitychange',()=>{if(!document.hidden)tick();});
setInterval(tick,15000);
const thumbAgain=again, thumbsAfterRender=afterRender, thumbSupported=loc=>supported.has(loc);
Object.assign(W,{thumbImage,thumbMedia,thumbAgain,thumbsAfterRender,thumbSupported});
}
