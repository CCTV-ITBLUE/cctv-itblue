export function register(sdk){
 const {$,esc,fmt,api,table,badge,empty}=sdk;
 const labels={events:'Odbiór zdarzeń',sweep:'Wykrywanie awarii',dispatch:'Wysyłka',daily:'Raporty dzienne',recipients:'Odbiorcy i kanały',public_url:'Adres panelu',delivery:'Zaległe wysyłki',configuration:'Konfiguracja',backup:'Kopia bazy',backup_watch:'Kontrola kopii'};
 sdk.widget({id:'operations',title:'Stan centrali',order:20,link:{label:'Szczegóły',page:'operations'},async render(){
 const status=await api('/operations/status');
 const problems=status.checks.filter(c=>!c.ready);
 if(!problems.length)return '';  // Teraz pokazuje centralę tylko wtedy, gdy coś w niej nie działa.
 return `<p>${badge(status.ready?'online':'offline',status.ready?'System gotowy':'System wymaga uwagi')}</p>`+(problems.length?`<ul class="widget-list">${problems.slice(0,4).map(c=>`<li><span class="widget-item">${esc(labels[c.job]||c.job)}</span><span class="widget-meta">${badge(c.critical?'offline':'unknown',c.critical?'Sprawdź':'Uwaga')}</span></li>`).join('')}</ul>`:'<p class="widget-empty">Wszystkie usługi działają.</p>');
 }});
 sdk.page({id:'operations',group:'System',title:'Stan centrali',order:80,description:'Czy centrala, alarmy i kanały powiadomień działają?',async render(){
 const [status,modules]=await Promise.all([api('/operations/status'),api('/modules')]);
 const working=status.checks.filter(c=>c.ready).length;
 $('#page-body').innerHTML=`<section class="overview-summary ${status.ready?'green':'red'}"><div><h2><span aria-hidden="true">●</span> ${status.ready?'System gotowy':'System wymaga uwagi'}</h2><p>Działa ${working} z ${status.checks.length} sprawdzanych funkcji</p></div></section><div class="section-title"><h2>Usługi i powiadomienia</h2></div>${status.checks.length?table(['Moduł','Funkcja','Stan','Ostatni sukces','Kod'],status.checks.map(c=>[esc(modules.find(m=>m.id===c.module)?.name||c.module),esc(labels[c.job]||c.job),badge(c.ready?'online':c.critical?'offline':'unknown',c.ready?'Działa':'Sprawdź'),esc(fmt(c.last_success_at)),esc(c.error_code||'—')])):empty('Włącz tylko potrzebne moduły','Sam rdzeń przyjmuje dane sond.')}<div class="section-title"><h2>Kopia zapasowa</h2></div><div class="note">${status.backup.status==='ok'?'Ostatnia kopia: '+esc(fmt(status.backup.completed_at))+(status.backup.offsite?' · Kopia poza serwerem: potwierdzona':'. <strong>Kopia jest tylko na tym komputerze</strong>, awaria dysku zniszczy ją razem z bazą.'):'Brak aktualnego potwierdzenia kopii — sprawdź konfigurację zadania backupu.'}</div><div class="section-title"><h2>Włączone moduły</h2></div>${table(['Moduł','Wersja','Interfejs jądra'],modules.map(m=>[esc(m.name),esc(m.version),m.kernel_api]))}<p class="note">Utratę całej centrali powinien wykrywać niezależny nadzorca działający poza tym serwerem i jego siecią. Panel nie wyśle alertu, gdy zabraknie mu zasilania lub Internetu.</p>`;
 }});
}
