import {install as base} from './base.js';
import {install as probes} from './probes.js';
import {install as live} from './live.js';
import {install as now} from './now.js';
import {install as location} from './location.js';
import {install as thumbs} from './thumbs.js';
import {install as load} from './load.js';
import {install as tests} from './tests.js';
import {install as devices} from './devices.js';
import {install as forms} from './forms.js';
import {install as actions} from './actions.js';
export function register(sdk) {
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
// Części modułu w osobnych plikach; każda kładzie swoje funkcje na W, a inne sięgają po nie przez W.
const W={};
base(W,sdk);
probes(W,sdk);
live(W,sdk);
now(W,sdk);
location(W,sdk);
thumbs(W,sdk);
load(W,sdk);
tests(W,sdk);
devices(W,sdk);
forms(W,sdk);
actions(W,sdk);
const {S, eventLabels, place, probeUi, state, titles}=W;  // wspólne dane z base.js
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const action=(...a)=>W.action(...a),
    cameraWord=(...a)=>W.cameraWord(...a),
    dashboard=(...a)=>W.dashboard(...a),
    edit=(...a)=>W.edit(...a),
    filterFoundProbes=(...a)=>W.filterFoundProbes(...a),
    loadPlaceHistory=(...a)=>W.loadPlaceHistory(...a),
    loadProbeDetails=(...a)=>W.loadProbeDetails(...a),
    loadUsage=(...a)=>W.loadUsage(...a),
    locationPage=(...a)=>W.locationPage(...a),
    overviewHealth=(...a)=>W.overviewHealth(...a),
    overviewRow=(...a)=>W.overviewRow(...a),
    pollProbeScreen=(...a)=>W.pollProbeScreen(...a),
    probeAt=(...a)=>W.probeAt(...a),
    probesPage=(...a)=>W.probesPage(...a),
    recorderWord=(...a)=>W.recorderWord(...a),
    stateMark=(...a)=>W.stateMark(...a),
    tickCountdowns=(...a)=>W.tickCountdowns(...a);
async function render(){
 let html='';
 if(S.page==='dashboard') html=dashboard();
 if(S.page==='organizations') html=state.organizations.length?'<div class="card-list">'+state.organizations.map(o=>`<article class="row-card"><div><h3>${esc(o.name)}</h3><p>${esc(o.contact_email||'')} · ${esc(o.contact_phone||'')}</p><p>Cel SLA: ${pct(o.sla_uptime_target)}</p></div><div class="actions">${button('Edytuj','edit-organization',o.id)}</div>${W.fold('org-more:'+o.id,'Więcej',`<div class="actions place-risky">${button('Archiwizuj klienta','archive-organization',o.id,'danger')}</div>`)}</article>`).join('')+'</div>':empty('Dodaj pierwszego klienta','Zacznij od firmy, którą obsługujesz.','Dodaj klienta','new-organization');
 if(S.page==='locations') html=(state.locations.length?`<div class="overview-list place-list">${overviewHealth().map(overviewRow).join('')}</div>`:empty('Dodaj lokalizację','Każdy obiekt ma własną sondę.','Dodaj lokalizację','new-location'))+W.probeRows();
 if(S.page==='devices') {
    const where=id=>state.locations.find(l=>l.id===id)?.name||'—';
    const rows=[...state.devices.map(d=>{const [level,word]=cameraWord(d);return {d,kind:'Kamera',tab:'kamery',level,word};}),
        ...state.recorders.map(r=>{const [,word,level]=recorderWord(r);return {d:r,kind:'Rejestrator',tab:'rejestrator',level,word};})]
        .sort((a,b)=>where(a.d.location_id).localeCompare(where(b.d.location_id),'pl',{numeric:true})||a.d.name.localeCompare(b.d.name,'pl',{numeric:true}));
    html=rows.length?`<div class="table-wrap"><table class="device-table"><thead><tr><th>Nazwa</th><th>Lokalizacja</th><th>Typ</th><th>Stan</th></tr></thead><tbody>${rows.map(x=>
        `<tr><td>${x.d.location_id?`<button type="button" class="link" data-action="place-open" data-id="${esc(x.d.location_id+'/'+x.tab)}">${esc(x.d.name)}</button>`:esc(x.d.name)}</td><td>${esc(where(x.d.location_id))}</td><td>${x.kind}</td>
        <td>${stateMark(x.level,x.word)}</td></tr>`).join('')}</tbody></table></div>`
        :empty('Brak urządzeń','Dodaj kamerę lub rejestrator do lokalizacji.','Dodaj urządzenie','new-device');
 }
 if(S.page==='probes') html=probesPage();
 if(S.page==='location') html=locationPage();
 if(S.page==='load') html=W.loadPage();
 if(S.page==='events') html=state.events.length?table(['Czas','Operator','Działanie','Obiekt'],state.events.map(x=>[esc(fmt(x.occurred_at)),esc(x.actor),esc(eventLabels[x.action]||x.action),esc(x.target_id?.slice(0,8)||'—')])):empty('Dziennik jest pusty','Tu pojawią się działania operatorów i sond.');
 $('#page-body').innerHTML=html;
 if(S.page==='location'&&place.focus){$(`.place-tab[data-id="${place.focus}"]`)?.focus();place.focus='';}
 $('#probe-search')?.addEventListener('input',e=>filterFoundProbes(e.target.value));
 W.thumbsAfterRender();
 if($('#dashboard-widgets'))await Promise.all([sdk.renderWidgets($('#dashboard-top'),true),sdk.renderWidgets($('#dashboard-widgets'))]);
}
for(const [id,title] of Object.entries(titles)) sdk.page({id,title,group:{dashboard:'Monitoring',events:'System',load:'System'}[id]||'Instalacje',order:{dashboard:0,location:21,organizations:10,locations:20,devices:30,probes:40,load:80,events:90}[id],
 description:{dashboard:'Co wymaga uwagi w Twoich lokalizacjach.',organizations:'Firmy, które obsługujesz, i ich cel SLA.',events:'Kto, co i kiedy zmienił w systemie.',locations:'Wszystkie miejsca, od tych z problemem.',devices:'Wszystkie kamery i rejestratory. Nazwa otwiera lokalizację.',probes:'Dodawanie sond, przypisanie do miejsc i aktualizacje programu.',load:'Na żywo: co zajmuje serwer centrali i każdą sondę.'}[id]||'',
 create:id==='probes'?()=>action('add-probe'):
    ['organizations','locations','devices'].includes(id)?()=>edit(id):null,
 createLabel:{organizations:'+ Dodaj klienta',locations:'+ Dodaj lokalizację',devices:'+ Dodaj urządzenie',probes:'+ Dodaj sondę'}[id],
 async render(args=[]){
    S.page=id;
    if(id==='location'){if(place.id!==args[0]){place.history=null;place.problems=false;}place.id=args[0]||'';place.tab=args[1]||'kamery';S.locationFilter=place.id;}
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
        if(place.tab==='testy'&&place.id&&sdk.isAdmin())await W.loadPlaceTests(place.id);
    }
    sdk.navCount?.('dashboard',state.locations.length?overviewHealth().filter(x=>x.level==='fault').length:0);
    if(id==='probes')await loadProbeDetails();
    await render();
    if(id==='probes'&&probeUi.scrollTo){probeUi.scrollTo=false;document.querySelector('[data-action="probe-open"][aria-expanded="true"]')?.closest('.probe-card')?.scrollIntoView({block:'start'});}
    if(id==='load')W.loadTick();
 }, action});
setInterval(tickCountdowns,1000);
setInterval(pollProbeScreen,3000);
Object.assign(W,{render});
}
