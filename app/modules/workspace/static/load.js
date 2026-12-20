// Obciążenie na żywo (centrala 1.19.0, sonda 1.9.0): serwer centrali i każda sonda, z podziałem na prace.
// Odczyty przychodzą tylko, gdy ta strona jest otwarta i widoczna: centrala co 5 s, sondy co 2 s.
// Historia: próbka co minutę z ostatnich 7 dni.
export function install(W,sdk){
const {esc,api,button}=sdk;
const {S,state}=W;
const probeParts={tests:'Testy kamer',watch:'Testy perymetryczne obrazu',live:'Podgląd na żywo',thumbs:'Miniatury',on_demand:'Zdjęcia i testy na żądanie',
    recorders:'Rejestratory',central:'Łączność z centralą',screen:'Pomiary i ekran',program:'Program sondy (pozostałe)',system:'Reszta systemu'};
const serverParts={api:'Panel i API',database:'Baza danych',alarms:'Alarmy',notifications:'Powiadomienia',reports:'Raporty',
    telegram_bot:'Bot Telegram',gateway:'Brama HTTPS',system:'Reszta systemu'};
const ranges=[['1h','Godzina',1],['24h','Doba',24],['7d','7 dni',168]];
const live={central:[],probes:{},supported:{},online:{},history:{},range:{},busy:false,last:0,centralAt:0};
const pct=v=>v==null?'—':`${Math.round(v)}%`;
const mb=v=>v==null?'—':v>=1024?`${(v/1024).toFixed(1)} GB`:`${Math.round(v)} MB`;
const kbps=v=>v==null?'—':v>=1000?`${(v/1000).toFixed(1)} Mb/s`:`${Math.round(v)} kb/s`;
const clock=iso=>{const d=new Date(iso);return isNaN(d)?'':d.toLocaleTimeString('pl-PL',{hour:'2-digit',minute:'2-digit',second:'2-digit'});};
function level(v,warn,bad){return v==null?'':v>=bad?'bad':v>=warn?'warn':'ok';}
// Pasek: udział każdej pracy w procesorze całego urządzenia, największe najpierw.
function split(parts,names){
    const items=Object.entries(parts||{}).filter(([,v])=>v>=0.05).sort((a,b)=>b[1]-a[1]);
    if(!items.length)return '<p class="hint">Brak odczytu.</p>';
    const bar=items.map(([k,v])=>`<i class="load-part p-${esc(k)}" style="width:${Math.min(100,v).toFixed(2)}%" title="${esc(names[k]||k)}: ${v.toFixed(1)}%"></i>`).join('');
    const rows=items.map(([k,v])=>`<li><i class="load-dot p-${esc(k)}" aria-hidden="true"></i><span>${esc(names[k]||k)}</span><b>${v<1?v.toFixed(1):Math.round(v)}%</b></li>`).join('');
    return `<div class="load-bar" role="img" aria-label="Podział procesora">${bar}</div><ul class="load-legend">${rows}</ul>`;
}
// Wykres liniowy: procesor (i pamięć) w czasie; wartości w procentach 0–100.
function chart(series,label){
    const lines=series.filter(s=>s.values.filter(v=>v!=null).length>1);
    if(!lines.length)return `<p class="hint">${esc(label)}: za mało odczytów na wykres.</p>`;
    const w=600,h=120;
    const paths=lines.map(s=>{
        const n=s.values.length;
        const pts=s.values.map((v,i)=>v==null?null:`${(i/(n-1)*w).toFixed(1)},${(h-2-Math.min(100,v)/100*(h-4)).toFixed(1)}`).filter(Boolean).join(' ');
        return `<polyline class="load-line ${s.cls}" points="${pts}" fill="none" stroke-width="2"/>`;
    }).join('');
    const grid=[25,50,75].map(y=>`<line x1="0" x2="${w}" y1="${(h-2-y/100*(h-4)).toFixed(1)}" y2="${(h-2-y/100*(h-4)).toFixed(1)}" class="load-grid"/>`).join('');
    const legend=lines.map(s=>`<span><i class="load-key ${s.cls}"></i>${esc(s.name)}</span>`).join('');
    return `<figure class="load-chart"><svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${esc(label)}">${grid}${paths}</svg><figcaption>${esc(label)} ${legend}</figcaption></figure>`;
}
function stat(label,value,cls=''){return `<p class="load-stat ${cls}"><span>${esc(label)}</span><b>${esc(value)}</b></p>`;}
function centralCard(){
    const r=live.central[live.central.length-1];
    const head=`<div class="load-head"><h2>Centrala (serwer)</h2><span class="hint">${r?'odczyt z '+esc(clock(r.at))+', co 5 s':'czekam na pierwszy odczyt…'}</span></div>`;
    if(!r)return `<section class="load-card" id="load-central">${head}</section>`;
    const disk=r.disk_total_mb?100-100*r.disk_free_mb/r.disk_total_mb:null;
    return `<section class="load-card" id="load-central">${head}
        <div class="load-stats">${stat('Procesor',pct(r.cpu),level(r.cpu,70,85))}${stat('Pamięć',pct(r.ram_pct)+' · '+mb(r.ram_used_mb),level(r.ram_pct,80,90))}
        ${stat('Dysk wolny',mb(r.disk_free_mb),level(disk,80,90))}${stat('Zapytania',`${r.requests_per_s}/s`)}${stat('Czas odpowiedzi (95%)',r.slow_ms==null?'—':Math.round(r.slow_ms)+' ms',level(r.slow_ms,1000,2000))}${stat('Błędy',String(r.errors),r.errors?'warn':'')}</div>
        <h3>Co zajmuje procesor teraz</h3>${split(r.parts,serverParts)}
        ${chart([{name:'Procesor',cls:'l-cpu',values:live.central.map(x=>x.cpu)},{name:'Pamięć',cls:'l-ram',values:live.central.map(x=>x.ram_pct)}],'Ostatnie 20 minut')}
        ${historyBlock('central')}</section>`;
}
function probeCard(p){
    const readings=live.probes[p.id]||[],r=readings[readings.length-1];
    const head=`<div class="load-head"><h2>${esc(p.name)}</h2><span class="hint">${
        live.supported[p.id]===false?'Zaktualizuj sondę do wersji 1.9.0, aby widzieć obciążenie na żywo.'
        :live.online[p.id]===false?'Sonda jest niedostępna.'
        :r?'odczyt z '+esc(clock(r.at))+', co 2 s':'czekam na pierwszy odczyt…'}</span></div>`;
    if(!r)return `<section class="load-card" id="load-${esc(p.id)}">${head}${historyBlock(p.id)}</section>`;
    return `<section class="load-card" id="load-${esc(p.id)}">${head}
        <div class="load-stats">${stat('Procesor',pct(r.cpu),level(r.cpu,70,85))}${stat('Pamięć',pct(r.ram_pct)+' · '+mb(r.ram_used_mb),level(r.ram_pct,80,90))}
        ${stat('Temperatura',r.temp_c==null?'—':Math.round(r.temp_c)+' °C',level(r.temp_c,70,75))}${stat('Z kamer (sieć lokalna)',kbps(r.rx_kbps))}${stat('Wysyłane',kbps(r.tx_kbps))}${stat('Podglądy na żywo',String(r.live_streams))}</div>
        <h3>Co zajmuje procesor teraz</h3>${split(r.parts,probeParts)}
        ${chart([{name:'Procesor',cls:'l-cpu',values:readings.map(x=>x.cpu)},{name:'Pamięć',cls:'l-ram',values:readings.map(x=>x.ram_pct)},{name:'Temperatura (°C)',cls:'l-temp',values:readings.map(x=>x.temp_c)}],'Ostatnie minuty')}
        ${historyBlock(p.id)}</section>`;
}
function historyBlock(id){
    const chosen=live.range[id];
    const tabs=ranges.map(([key,label])=>`<button type="button" class="place-filter" aria-pressed="${chosen===key}" data-action="load-history" data-id="${esc(id+'|'+key)}">${esc(label)}</button>`).join('');
    const h=live.history[id+'|'+chosen];
    let body='';
    if(chosen&&!h)body='<p class="hint">Wczytuję…</p>';
    if(h){
        const names=id==='central'?serverParts:probeParts;
        const key=id==='central'?'services':'parts';
        // Średni udział każdej pracy w całym okresie: kto najbardziej obciążał.
        const sums={};let n=0;
        for(const x of h){const parts=x[key];if(!parts)continue;n++;for(const [k,v] of Object.entries(parts))sums[k]=(sums[k]||0)+(typeof v==='object'?v.cpu:v);}
        const avg=Object.fromEntries(Object.entries(sums).map(([k,v])=>[k,v/n]));
        const top=h.reduce((a,x)=>x.cpu_max!=null&&(!a||x.cpu_max>a.cpu_max)?x:a,null);
        body=`${chart([{name:'Procesor (średnio)',cls:'l-cpu',values:h.map(x=>x.cpu_avg)},{name:'Procesor (szczyt)',cls:'l-max',values:h.map(x=>x.cpu_max)},{name:'Pamięć',cls:'l-ram',values:h.map(x=>x.ram_pct)}],'Historia: próbka co minutę')}
            ${top?`<p class="hint">Najwyższe obciążenie: ${Math.round(top.cpu_max)}% o ${esc(new Date(top.at).toLocaleString('pl-PL',{dateStyle:'short',timeStyle:'short'}))}.</p>`:''}
            ${n?`<h3>Średnio w tym okresie</h3>${split(avg,names)}`:'<p class="hint">Podział na prace pojawi się w próbkach z nowej wersji.</p>'}`;
    }
    return `<div class="load-history"><div class="place-filters" role="group" aria-label="Historia">${tabs}</div>${body}</div>`;
}
function loadPage(){
    const probes=(state.probes||[]).filter(p=>!p.archived_at&&p.status!=='revoked');
    return `<div id="load-root" class="load-page"><p class="hint">Odczyty na żywo przychodzą, dopóki ta strona jest otwarta. Alarm powstaje, gdy procesor jest zajęty ponad 85% przez 10 minut, brakuje pamięci lub miejsca, sonda ma ponad 75 °C przez 10 minut albo zrywają się strumienie z kamer.</p>
        ${centralCard()}${probes.map(probeCard).join('')||'<p class="hint">Brak sond.</p>'}</div>`;
}
function paint(id,html){
    const el=document.getElementById(id);
    if(el&&el.outerHTML!==html)el.outerHTML=html;
}
async function tick(){
    if(S.page!=='load'||document.hidden||live.busy)return;
    live.busy=true;
    try{
        const now=Date.now();
        if(now-live.centralAt>=5000){
            live.centralAt=now;
            const c=await api('/system/load/live').catch(()=>null);
            if(c){live.central=c.readings;paint('load-central',centralCard());}
        }
        const probes=(state.probes||[]).filter(p=>!p.archived_at&&p.status!=='revoked');
        await Promise.all(probes.map(async p=>{
            const r=await api(`/probes/${p.id}/load/live`).catch(()=>null);
            if(!r)return;
            live.supported[p.id]=r.supported;live.online[p.id]=r.online;live.probes[p.id]=r.readings;
            if(S.page==='load')paint('load-'+p.id,probeCard(p));
        }));
    }finally{live.busy=false;}
}
async function history(arg){
    const [id,key]=String(arg).split('|');
    live.range[id]=live.range[id]===key?undefined:key;
    const hours=ranges.find(r=>r[0]===key)[2];
    const card=()=>id==='central'?centralCard():probeCard((state.probes||[]).find(p=>p.id===id));
    paint(id==='central'?'load-central':'load-'+id,card());
    if(!live.range[id])return;
    const data=id==='central'?await api(`/system/load?hours=${hours}`).catch(()=>null)
        :await api(`/probes/${id}/load?days=${Math.max(1,Math.ceil(hours/24))}`).catch(()=>null);
    let rows=data?.series||[];
    const since=Date.now()-hours*3600e3;
    rows=rows.filter(x=>Date.parse(x.at)>=since);
    live.history[id+'|'+key]=rows;
    paint(id==='central'?'load-central':'load-'+id,card());
}
setInterval(tick,2000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)tick();});
const loadHistory=history,loadTick=tick;
Object.assign(W,{loadPage,loadHistory,loadTick});
}
