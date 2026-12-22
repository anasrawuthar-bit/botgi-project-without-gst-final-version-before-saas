function workQueue({scope,user,token,worker=false,revisions=new Map(),render=()=>{},review=()=>{},delivered=()=>{}}){
    const db = new Promise((resolve, reject) => {
        const open = indexedDB.open('work-outbox-v1',1);
        open.onupgradeneeded = () => {
            const store=open.result.createObjectStore('jobs',{keyPath:'sequence',autoIncrement:true});
            store.createIndex('scope','scope');
        };
        open.onsuccess=()=>resolve(open.result);
        open.onerror=()=>reject(open.error);
    });
    async function transaction(fn) {
        const connection=await db;
        return new Promise((resolve,reject)=>{
            const tx=connection.transaction('jobs','readwrite');
            const request=fn(tx.objectStore('jobs'));
            tx.oncomplete=()=>resolve(request.result);
            tx.onabort=()=>reject(tx.error);
        });
    }
    const list=()=>transaction(store=>store.index('scope').getAll(scope));
    async function drain() {
        const rows=await list();
        render(rows);
        const blocked=new Set();
        let retry=false;
        for(const row of rows){
            if(blocked.has(row.stream))continue;
            if(row.error || (!worker && (row.after>Date.now() || !navigator.onLine))){
                blocked.add(row.stream);
                continue;
            }
            if(!/^\/(?:api\/(?:chat\/\d+\/send|work\/task\/\d+|tasks\/(?:create-chat|reassign\/\d+|\d+\/(?:complete|alarm-update|unable-to-complete)))|staff\/tasks\/(?:create|\d+\/(?:message|status)))\/$/.test(row.url)){
                blocked.add(row.stream);
                continue;
            }
            const headers={'X-CSRFToken':token,'X-Requested-With':'XMLHttpRequest',
                'X-Sync-Id':row.id,'X-Sync-User':user,'X-Sync-Workspace':scope.split(':')[1]};
            if(row.revision)headers['X-Task-Revision']=row.revision;
            let body;
            if(row.json){
                headers['Content-Type']='application/json';
                body=JSON.stringify(row.json);
            }else{
                body=new FormData();
                for(const [key,value] of row.fields)body.append(key,value);
            }
            let res,data;
            const controller=new AbortController();
            const timer=setTimeout(()=>controller.abort(),120000);
            try{
                res=await fetch(row.url,{method:'POST',headers,body,signal:controller.signal,redirect:'manual'});
                data=await res.json().catch(()=>null);
            }catch{}finally{clearTimeout(timer)}
            if(!res || res.status>=500 || [408,429].includes(res.status)){
                retry=true;
                row.delay=Math.min((row.delay||1500)*2,120000);
                row.after=Date.now()+row.delay;
                await transaction(s=>s.put(row));
                blocked.add(row.stream);
                continue;
            }
            if(!res.ok || !data || data.error || data.ok===false){
                row.error=res.status===409?'Changed elsewhere. Review before discarding':
                    res.status===401||res.status===403||!res.status?'Check login and permissions':
                    String(data?.message||data?.error||'Request rejected').slice(0,120);
                await transaction(s=>s.put(row));
                blocked.add(row.stream);
                review();
                continue;
            }
            const next=res.headers.get('X-Task-Revision');
            if(next && row.revision){
                revisions.set(row.task,next);
                for(const later of rows){
                    if(later.sequence>row.sequence && later.stream===row.stream && later.revision===row.revision)
                        later.revision=next;
                }
            }
            await transaction(store=>{
                if(next && row.revision)for(const later of rows){
                    if(later.sequence>row.sequence && later.stream===row.stream && later.revision===next)store.put(later);
                }
                return store.delete(row.sequence);
            });
            await delivered(row,data);
        }
        render(await list());
        return retry;
    }
    return {transaction,list,drain};
}
