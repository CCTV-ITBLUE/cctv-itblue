const $ = (q, root=document) => root.querySelector(q);
const esc = x => String(x ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = x => x ? new Intl.DateTimeFormat('pl-PL',{dateStyle:'short',timeStyle:'short'}).format(new Date(x)) : 'Brak danych';
const pct = x => x == null ? '—' : new Intl.NumberFormat('pl-PL',{maximumFractionDigits:2}).format(x)+'%';
const statuses = {online:['Działa','ok'],offline:['Brak łączności','bad'],auth_error:['Błędne hasło','warn'],stream_error:['Brak obrazu','bad'],unknown:['Brak diagnozy','info'],unassigned:['Nieprzypisana','warn'],conflict:['Konflikt tożsamości','bad'],revoked:['Token wyłączony','bad'],skipped_auth_frozen:['Test zawieszony','warn'],skipped_maintenance:['Planowy serwis','info']};
const icons={
 dashboard:'<rect x="3" y="3" width="7" height="18" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
 organizations:'<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 7h6M9 11h6M9 15h2M14 21v-5"/>',
 locations:'<path d="M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0Z"/><circle cx="12" cy="10" r="2"/>',
 devices:'<rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3Z"/>',
 probes:'<path d="M2 12h4l3-7 6 14 3-7h4"/>',
 incidents:'<path d="m12 3 10 18H2Z"/><path d="M12 9v5M12 17v.5"/>',
 reports:'<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7 16v-3M12 16V7M17 16v-6"/>',
 notifications:'<path d="M6 9a6 6 0 1 1 12 0c0 6 2 7 2 7H4s2-1 2-7Z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
 operations:'<path d="M12 3v9"/><path d="M6.3 6.8a8 8 0 1 0 11.4 0"/>',
 users:'<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.6 3.4-5.5 6.5-5.5s5.7 1.9 6.5 5.5"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.8c1.9.7 3.1 2.4 3.5 5.2"/>',
 events:'<path d="M8 6h13M8 12h13M8 18h13M3 6h.1M3 12h.1M3 18h.1"/>',
 settings:'<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/>'
};
const icon=name=>`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name]||icons.events}</svg>`;
const badge=(status,label)=>{const [title,color]=statuses[status]||[status,'info'];return `<span class="badge ${color}">${esc(label||title)}</span>`;};
const button=(text,action,id='',style='secondary')=>`<button class="${style}" data-action="${action}" data-id="${esc(id)}">${esc(text)}</button>`;
const empty=(title,description,cta='',action='')=>`<div class="empty"><div class="empty-symbol" aria-hidden="true">◎</div><h2>${esc(title)}</h2><p>${esc(description)}</p>${cta?button(cta,action,'','primary'):''}</div>`;
function toast(text){$('#toast').textContent=text;$('#toast').hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('#toast').hidden=true,5500);}
function stat(label,value,foot,color=''){return `<div class="stat"><div class="stat-top">${esc(label)}<span class="${color}" aria-hidden="true">●</span></div><div class="stat-number ${color}">${esc(value)}</div><div class="stat-foot">${esc(foot)}</div></div>`;}
function table(headers,rows){return `<div class="table-wrap"><table><thead><tr>${headers.map(x=>`<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${row.map(x=>`<td>${x}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;}
function modal(title,html){$('#modal-title').textContent=title;$('#modal-body').innerHTML=html;if(!$('#modal').open)$('#modal').showModal();}
function field(label,name,value='',type='text',hint='',required=false){return `<label>${esc(label)}<input name="${name}" type="${type}" ${type==='number'?'step="any"':''} value="${esc(value)}" ${required?'required':''} ${type==='password'?'autocomplete="new-password"':''}>${hint?`<span class="field-hint">${esc(hint)}</span>`:''}</label>`;}
function selectField(label,name,options,value='',optional=false){return `<label>${esc(label)}<select name="${name}" ${optional?'':'required'}>${optional?'<option value="">Nieprzypisana</option>':''}${options.map(x=>`<option value="${esc(x.id)}" ${String(x.id)===String(value)?'selected':''}>${esc(x.name)}</option>`).join('')}</select></label>`;}
function formDialog(title,fields,save,label='Zapisz'){modal(title,`<form id="edit-form">${fields}<p class="error" id="form-error" role="alert"></p><div class="modal-actions"><button type="button" class="secondary" data-action="close">Anuluj</button><button class="primary" type="submit">${esc(label)}</button></div></form>`);$('#edit-form').addEventListener('submit',async event=>{event.preventDefault();const form=event.currentTarget;const submit=$('button[type="submit"]',form);submit.disabled=true;try{await save(Object.fromEntries(new FormData(form)));}catch(error){const el=$('#form-error');if(el)el.textContent=error.message;else toast(error.message);}finally{submit.disabled=false;}});}

export {$,esc,fmt,pct,badge,button,empty,toast,stat,icon,table,modal,field,selectField,formDialog};
