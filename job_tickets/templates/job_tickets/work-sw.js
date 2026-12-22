'use strict';
{% include 'job_tickets/_queue_core.js' %}
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
async function session(){
    const res=await fetch('/api/work-session/',{cache:'no-store',credentials:'same-origin',redirect:'error'});
    if(res.status===401)return null;
    if(!res.ok)throw Error('Session unavailable');
    return res.json();
}
async function replay(tag){
    const current=await session();
    if(!current || tag!=='work:'+current.scope)return;
    const queue=workQueue({...current,worker:true,async delivered(row){
        for(const page of await self.clients.matchAll({type:'window'}))
            page.postMessage({scope:current.scope,id:row.id,url:row.url,task:row.task});
    }});
    const retry=self.navigator.locks ? await self.navigator.locks.request(tag,queue.drain) : await queue.drain();
    if(retry)throw Error('Retry when online');
}
self.addEventListener('sync',event=>{
    if(event.tag.startsWith('work:'))event.waitUntil(replay(event.tag));
});
self.addEventListener('push',event=>event.waitUntil((async()=>{
    const payload=event.data?.json();
    if(!payload)return;
    const current=await session().catch(()=>null);
    if(!current || payload.scope!==current.scope)return;
    const pages=await self.clients.matchAll({type:'window'});
    if(pages.some(p=>p.focused && (payload.alarm || new URL(p.url).pathname==='/chat/')))return;
    await self.registration.showNotification(payload.title,{
        body:payload.body,tag:payload.tag,data:{scope:payload.scope},requireInteraction:payload.alarm
    });
})()));
self.addEventListener('notificationclick',event=>{
    event.notification.close();
    event.waitUntil(self.clients.openWindow('/chat/'));
});
