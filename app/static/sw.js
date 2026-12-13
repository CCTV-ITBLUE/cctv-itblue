'use strict';
// No API, credential, frame or incident data is cached for offline viewing.
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
self.addEventListener('fetch',event=>{
 if(event.request.mode==='navigate')event.respondWith(fetch(event.request).catch(()=>new Response('<!doctype html><html lang="pl"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Brak połączenia</title><h1>Brak połączenia z centralą</h1><p>Stan kamer jest nieznany. Przywróć sieć i odśwież stronę.</p><a href="/">Spróbuj ponownie</a>',{status:503,headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store'}})));
});
function safePath(path){return typeof path==='string'&&/^\/#\/(incidents(?:\/[a-f0-9-]{36})?|notifications|operations|events)$/.test(path)?path:'/#/incidents';}
self.addEventListener('push',event=>{
 let data={};try{data=event.data.json();}catch{}
 event.waitUntil(self.registration.showNotification(String(data.title||'IT-BLUE CCTV'),{body:String(data.body||'Sprawdź stan monitoringu.'),icon:'/static/icon-192.png',badge:'/static/icon-192.png',tag:data.tag||'cctv',data:{path:safePath(data.path)}}));
});
self.addEventListener('notificationclick',event=>{
 event.notification.close();const url=new URL(safePath(event.notification.data?.path),self.location.origin).href;
 event.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(async clients=>{
 for(const client of clients){if(new URL(client.url).origin===self.location.origin){await client.navigate(url);return client.focus();}}
 return self.clients.openWindow(url);
 }));
});
