// Wspólne dane modułu: stan strony, słowniki i małe funkcje pomocnicze.
// Część modułu workspace (etap D); index.js instaluje części po kolei na wspólnym obiekcie W.
export function install(W,sdk){
const {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog,api,navigate,refresh,saved} = sdk;
// Funkcje z innych części, wywoływane przez W w chwili użycia.
const dashboard=(...a)=>W.dashboard(...a);
const S={page:'dashboard',locationFilter:'',screenLoading:false,screenUntil:0,liveView:null,nowAll:false,probeSearch:''};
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
const liveGbPerHour=0.42; // Zmierzone na kamerze 2688×1520 z lżejszym strumieniem, 13.12.2026.
const gigabyte=1e9;
const netwatchPhases={ok:['ok','czuwa'],router_ok:['ok','czuwa; router odpowiada, więc łącze sondy działa'],unknown:['none','czeka, aż sonda połączy się z centralą'],
    no_program:['none','czeka na program sondy'],update_running:['ok','czeka na koniec aktualizacji'],router_unknown:['warn','router tej sieci nigdy nie odpowiedział; strażnik nie zadziała'],
    lost:['warn','sonda nie widzi routera; strażnik czeka'],reconnect:['warn','ponownie łączy sieć'],restart_network:['warn','restartuje obsługę sieci'],
    reboot:['warn','restartuje sondę'],reboot_held:['warn','restart sondy wstrzymany (najwyżej raz na 6 godzin)']};
const netwatchSteps={reconnect:'ponowne połączenie',restart_network:'restart sieci',reboot:'restart sondy'};
const checkLevels={ok:['Dobrze','ok'],warn:['Uwaga','warn'],bad:['Błąd','bad'],none:['Brak danych','info']};
const probeUi={open:undefined,view:'state',adding:false,diagnostics:null,diagnosticsError:'',screen:null,screenError:'',expanded:new Set()};
const screenStyles=new Set(['dim','ok','warn','bad','title','head','frame','bar','infobar','okbar','warnbar','badbar']);
const screenLimit=5*60000; // Zapomniana karta nie może bez końca zużywać internetu sondy.
const liveGridSize=4, liveMinutes=5;
const overviewLevels=[
    {id:'fault',label:'Awarie',one:'Awaria',color:'red'},{id:'warning',label:'Uwaga',one:'Uwaga',color:'yellow'},
    {id:'setup',label:'Do dokończenia',one:'Do dokończenia',color:'blue'},{id:'ok',label:'Działa',one:'Działa',color:'green'},
];
const nowPage=8;
const nowOpen=new Set();
const cameraFaults={offline:'brak łączności',auth_error:'błędne hasło',stream_error:'brak obrazu'};
const probeIssueText={clock_skew:'zegar jest rozregulowany, testy wstrzymane',disk_low:'kończy się miejsce na dysku',
    queue_backlog:'zalega dużo niewysłanych wyników',queue_quarantine:'część wyników odrzucona',queue_full:'kolejka wyników jest pełna',
    cycle_overdue:'testy nie nadążają za odstępem',cpu_hot:'przegrzewa się',
    cpu_busy:'procesor zajęty ponad 85% od 10 minut',ram_full:'zajęte ponad 90% pamięci',cpu_warm:'temperatura ponad 75 °C od 10 minut',streams_dropping:'często zrywają się strumienie z kamer'};
const place={id:'',tab:'kamery',history:null,focus:''};
const diskStates = {0:'Brak dysku',1:'Niesformatowany',2:'Formatowanie',3:'Sprawny',
    4:'Uśpiony',5:'Błąd dysku',6:'W trakcie przełączenia',7:'Odłączony'};
const answerLevels={ok:'green',warn:'yellow',bad:'red',unknown:'blue'};
const channelStates={recording:['online','Nagrywa'],quiet:['auth_error','Brak świeżego nagrania'],stopped:['offline','Nie nagrywa'],
    unknown:['unknown','Brak danych'],unwatched:['unknown','Nie pilnujemy']};
const playbackStates={ok:'udana',failed:'nieudana',unavailable:'niedostępna',no_recording:'brak nagrania do próby'};
const titles={dashboard:'Teraz',location:'Lokalizacja',organizations:'Klienci',locations:'Lokalizacje',devices:'Urządzenia',probes:'Sondy',load:'Obciążenie',events:'Dziennik działań'};
Object.assign(W,{S, advice, ago, agoText, answerLevels, byId, cameraFaults, cameraProfiles, channelStates, checkLevels, commandDetails, countdownText, diskStates, elapsedText, eventLabels, gigabyte, liveGbPerHour, liveGridSize, liveMinutes, locationName, netwatchPhases, netwatchSteps, nowOpen, nowPage, orgName, overviewLevels, place, playbackStates, previewMessage, previewMessages, probeAt, probeHeartbeatS, probeIssueText, probePlaces, probeUi, screenLimit, screenStyles, secondsAgo, state, titles});
}
