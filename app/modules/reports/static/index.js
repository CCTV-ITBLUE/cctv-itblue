// Dzisiejsza data w strefie lokalizacji, nie w UTC ani w strefie komputera operatora.
export function todayIn(timeZone,now=new Date()){
    const format=zone=>new Intl.DateTimeFormat('en-US',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'});
    let day;
    try{day=format(timeZone);}catch{day=format('Europe/Warsaw');}  // Strefa nieznana przeglądarce.
    const parts=Object.fromEntries(day.formatToParts(now).map(p=>[p.type,p.value]));
    return `${parts.year}-${parts.month}-${parts.day}`;
}
export function register(sdk){
const {$,esc,fmt,pct,button,empty,table,api}=sdk;
// Ostatni obliczony raport razem z zapytaniem, z którego powstał.
let report=null;
const query=form=>new URLSearchParams(new FormData(form)).toString();
const current=()=>{const form=$('#report-form');return form&&report&&report.query===query(form)?report:null;};

function reportTable(data){
    if(!data.devices.length)return empty('Brak kamer w tym obiekcie','Dodaj kamery, aby rozpocząć zbieranie pomiarów.');
    const target=d=>d.meets_target===null?'Brak danych':d.meets_target?'Spełniony':'Poniżej celu';
    return table(
        ['Kamera','SLA','Cel SLA','Pokrycie pomiarami','Oczekiwane','Serwis','Poprawne','Brakujące','w tym cisza sondy','SLA bez ciszy sondy','Awarie*','Najdłuższa przerwa*'],
        data.devices.map(d=>[
            esc(d.name),
            `<strong>${pct(d.uptime_percent)}</strong><br><meter min="0" max="100" value="${d.uptime_percent||0}" aria-label="SLA kamery"></meter>`,
            `${pct(data.sla_target)} · ${target(d)}`,
            pct(d.monitoring_coverage_percent),d.expected_tests,d.excluded_tests,d.successful_tests,d.missing_tests,
            d.probe_unavailable_tests??0,pct(d.uptime_percent_camera),d.incident_count,Math.round(d.longest_outage_s/60)+' min',
        ]));
}
// Wynik jest widoczny tylko wtedy, gdy odpowiada formularzowi. Bez niego nie ma eksportu ani wydruku.
function showResult(message=''){
    const box=$('#report-result'),ready=current();
    if(!box)return;
    if(!ready){
        box.innerHTML=message||(report?'<p class="note" role="status">Zmieniono zakres lub lokalizację. Kliknij „Oblicz raport”.</p>':'');
        return;
    }
    const {data,at}=ready;
    box.innerHTML=`<div class="report-summary"><span>${esc(data.location)}</span><span>${esc(data.start)} — ${esc(data.end)}</span><span>Strefa: ${esc(data.timezone)}</span><span>Obliczono: ${esc(fmt(at))}</span></div>
        <div class="section-title"><h2>Raport dostępności</h2><div class="actions">${button('Pobierz CSV','csv')}${button('Drukuj / PDF','print-report')}</div></div>
        ${reportTable(data)}
        <div class="note">${esc(data.method)} Wyniki mogą ulec zmianie po dosłaniu kolejki offline (do 7 dni). „SLA” liczy brakujące pomiary jako niepowodzenie; „SLA bez ciszy sondy” pomija pomiary utracone, gdy sama sonda milczała. * Awarie obejmują ciągi brakujących lub nieudanych pomiarów. „—” oznacza brak próbek do rozliczenia.</div>`;
}
async function calculate(form){
    const submit=$('button',form),asked=query(form);
    submit.disabled=true;
    report=null;
    showResult('<p class="loading" role="status">Obliczanie raportu…</p>');
    let message='';
    try{report={query:asked,data:await api('/reports?'+asked),at:new Date().toISOString()};}
    catch(error){message=`<p class="error" role="alert">Nie udało się obliczyć raportu. ${esc(error instanceof TypeError?"Brak połączenia z centralą.":error.message)}</p>`;}
    finally{submit.disabled=false;}
    showResult(message);
}
function downloadCSV(){
    const data=current()?.data;
    if(!data)return showResult();
    const header=['Kamera','SLA [%]','Pokrycie [%]','Oczekiwane','Wyłączone','Poprawne','Brakujące','w tym cisza sondy','SLA bez ciszy sondy [%]','Awarie','Najdłuższa przerwa [s]'];
    // Początek znany arkuszom jako formuła dostaje apostrof.
    const clean=x=>{let s=String(x??'');if(/^[=+\-@\t\r\n]/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"';};
    const rows=[header,...data.devices.map(d=>[d.name,d.uptime_percent,d.monitoring_coverage_percent,d.expected_tests,d.excluded_tests,d.successful_tests,d.missing_tests,d.probe_unavailable_tests,d.uptime_percent_camera,d.incident_count,d.longest_outage_s])];
    const url=URL.createObjectURL(new Blob(['﻿'+rows.map(r=>r.map(clean).join(';')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');
    a.href=url;a.download=`IT-BLUE-SLA-${data.start}-${data.end}.csv`;a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function buildForm(locations){
    report=null;
    $('#page-body').innerHTML=`<form id="report-form" class="toolbar"><label>Lokalizacja<select name="location_id">${locations.map(l=>`<option value="${l.id}">${esc(l.name)}</option>`).join('')}</select></label><label>Od<input name="start" type="date" required></label><label>Do<input name="end" type="date" required></label><button class="primary">Oblicz raport</button></form><div id="report-result"></div>`;
    const form=$('#report-form'),{location_id:place,start,end}=form.elements;
    let typed=false;
    const thisMonth=()=>{
        const today=todayIn(locations.find(l=>l.id===place.value).timezone_name);
        start.value=today.slice(0,8)+'01';
        end.value=today;
    };
    thisMonth();
    form.addEventListener('input',e=>{
        if(e.target===place){if(!typed)thisMonth();}
        else typed=true;
        showResult();
    });
    form.addEventListener('submit',e=>{e.preventDefault();calculate(form);});
}

sdk.page({id:'reports',group:'Monitoring',title:'Raporty SLA',order:70,description:'Dostępność kamer w wybranym okresie, do wydruku i do pliku CSV.',
async render(){
    if($('#report-form'))return;
    const locations=await api('/locations?include_archived=true');
    if(locations.length)buildForm(locations);
    else $('#page-body').innerHTML=empty('Najpierw dodaj lokalizację','Raporty powstają z wyników sond.');
},
action(name){
    if(name==='csv')downloadCSV();
    if(name==='print-report'){if(current())window.print();else showResult();}
}});
}
