const C='fallas-v3';
self.addEventListener('install',e=>{e.waitUntil(caches.open(C).then(c=>c.addAll(['/','/static/manifest.json'])));self.skipWaiting();});
self.addEventListener('activate',e=>e.waitUntil((async()=>{const ks=await caches.keys();await Promise.all(ks.filter(k=>k.startsWith('fallas-')&&k!==C).map(k=>caches.delete(k)));await clients.claim();})()));
self.addEventListener('fetch',e=>{
  if(e.request.method!=='GET'||e.request.url.includes('/api/')||e.request.url.includes('/fotos/'))return;
  e.respondWith(fetch(e.request).then(r=>{const k=r.clone();caches.open(C).then(c=>c.put(e.request,k));return r;}).catch(()=>caches.match(e.request)));
});
self.addEventListener('push',e=>{
  let d={title:'Reporte de Fallas',body:'Hay una nueva notificación',url:'/'};
  try{if(e.data)d={...d,...e.data.json()};}catch(_){if(e.data)d.body=e.data.text();}
  e.waitUntil(self.registration.showNotification(d.title,{body:d.body,icon:'/static/icon-192.png',badge:'/static/icon-192.png',data:{url:d.url||'/'},tag:'reporte-fallas',renotify:true}));
});
self.addEventListener('notificationclick',e=>{e.notification.close();const url=e.notification.data?.url||'/';e.waitUntil(clients.matchAll({type:'window',includeUncontrolled:true}).then(ws=>{for(const w of ws){if('focus'in w){w.navigate(url);return w.focus();}}return clients.openWindow(url);}));});
