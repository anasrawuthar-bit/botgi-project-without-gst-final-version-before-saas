// IndexedDB stores files by structured clone. Never persist cookies or CSRF tokens.
window.workOutbox = (() => {
    const user = '{{ request.user.pk }}';
    const scope = user + ':{{ request.current_workspace.pk|default:"legacy" }}';
    const revisions = new Map();
    const detailId = Number('{{ task.pk|default:"0" }}');
    if (detailId) revisions.set(detailId, '{{ task.updated_at|date:"U.u" }}');
    const token = '{{ csrf_token }}';
    {% include 'job_tickets/_queue_core.js' %}
    const registration = 'serviceWorker' in navigator && window.isSecureContext
        ? navigator.serviceWorker.register('/work-sw.js',{scope:'/'})
            .then(()=>navigator.serviceWorker.ready)
            .catch(()=>navigator.serviceWorker.getRegistration('/').catch(()=>null))
        : Promise.resolve(null);
    async function schedule(){
        try{
            const reg=await registration;
            if(reg?.sync)await reg.sync.register('work:'+scope);
        }catch{/* Foreground retries remain active. */}
    }
    const {transaction,list,drain}=workQueue({scope,user,token,revisions,render,
        review:()=>panel.open=true,
        delivered(row,data){
            waiters.get(row.id)?.(data);
            waiters.delete(row.id);
            window.dispatchEvent(new CustomEvent('work-synced',{detail:{id:row.id,url:row.url,task:row.task}}));
            if(row.task)window.ZynDeskAlarm?.pollNow();
        }
    });
    navigator.serviceWorker?.addEventListener('message',async event=>{
        if(event.data?.scope!==scope)return;
        if(event.data.url)window.dispatchEvent(new CustomEvent('work-synced',{detail:event.data}));
        render(await list());
    });
    const panel=document.createElement('details');
    panel.style.cssText='position:fixed;bottom:5rem;right:1rem;z-index:1090;max-width:90vw;max-height:45vh;overflow:auto';
    panel.className='bg-white text-dark rounded shadow px-3 py-2 small';
    panel.hidden=true;
    document.body.append(panel);
    let sending=false;
    let suppressed=new Set();
    let queuedChat = [];
    function render(rows) {
        queuedChat = rows.filter(row=>row.url.startsWith('/api/chat/'));
        window.dispatchEvent(new Event('chat-queue-changed'));
        if(document.getElementById('chatMessagesArea')){
            rows=rows.filter(row=>!row.url.startsWith('/api/chat/') || row.error);
        }
        suppressed=new Set(rows.filter(row=>!row.error && row.task &&
            (row.url.endsWith('/complete/') || row.url.endsWith('/alarm-update/') ||
             row.url.endsWith('/unable-to-complete/') ||
             row.fields.some(([k,v])=>k==='status' && ['done','cancelled'].includes(v))))
            .map(row=>row.task));
        window.dispatchEvent(new Event('work-pending'));
        panel.hidden=!rows.length;
        const summary=document.createElement('summary');
        summary.textContent=rows.length+' pending · '+rows.filter(x=>x.error).length+' need review';
        panel.replaceChildren(summary);
        for (const row of rows) {
            const line=document.createElement('div');
            line.className='py-2 border-top';
            line.textContent=row.label+' · '+(row.error||'Waiting to sync')+' ';
            for (const action of ['Retry','Discard']) {
                const button=document.createElement('button');
                button.className='btn btn-sm btn-outline-secondary ms-1';
                button.textContent=action;
                button.onclick=async()=>{
                    if(sending)return;
                    if(action==='Discard'){
                        if(!confirm('Discard this pending change and its local files?'))return;
                        await transaction(s=>s.delete(row.sequence));
                    }else{
                        await transaction(s=>s.put({...row,error:'',after:0}));
                        void schedule();
                    }
                    await flush();
                };
                line.append(button);
            }
            panel.append(line);
        }
    }
    const waiters=new Map();
    let again=false;
    async function flush(){
        if(sending){again=true;return;}
        sending=true;
        try{
            if(navigator.locks)await navigator.locks.request('work:'+scope,drain);
            else await drain();
        }catch(error){console.warn('Outbox unavailable',error.name)}
        finally{
            sending=false;
            for(const done of waiters.values())done({queued:true});
            waiters.clear();
            if(again){again=false;queueMicrotask(flush)}
        }
    }
    async function submit(url,form,label,json=null,onSaved=null){
        const assignment=url.match(/^\/api\/tasks\/reassign\/(\d+)\/$/);
        const create=['/api/tasks/create-chat/','/staff/tasks/create/'].includes(url);
        const match=create?['','0']:assignment||url.match(/^\/(?:staff\/tasks|api\/tasks|api\/work\/task|api\/chat)\/(\d+)\//);
        if(!match || !user)throw Error('Unsupported destination');
        const chat=url.startsWith('/api/chat/');
        const task=chat?0:Number(match[1]);
        const id=Array.from(crypto.getRandomValues(new Uint32Array(4)),v=>v.toString(16).padStart(8,'0')).join('');
        if(chat)form.set('client_id',id);
        const fields=form?[...form.entries()].filter(([k])=>k!=='csrfmiddlewaretoken'):[];
        if(chat && fields.some(([key,v])=>key==='media_file' && v.size>25*1024*1024))
            throw Error('Chat attachments must be 25 MB or smaller.');
        const revision=task && !json && !url.endsWith('/message/') ? revisions.get(task):'';
        await transaction(s=>s.add({id,scope,url,queuedAt:Date.now(),label:create?label:label+' #'+match[1],task,revision,
            stream:create?id:(chat?'chat:':'task:')+match[1],fields,json}));
        // Complete registration before reporting that an offline edit is safe
        // to leave. A tab can close immediately after submit resolves.
        if(chat){render(await list());onSaved?.();}
        const registering=schedule();
        if(!navigator.onLine)await Promise.race([
            registering,new Promise(resolve=>setTimeout(resolve,3000))
        ]);
        return new Promise(resolve=>{
            waiters.set(id,resolve);
            flush();
        });
    }
    document.addEventListener('submit',async event=>{
        const form=event.target;
        const url=new URL(form.action);
        const create=url.pathname==='/staff/tasks/create/';
        if(url.origin!==location.origin || !create && !/^\/staff\/tasks\/\d+\/(status|message)\/$/.test(url.pathname))return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if(form.dataset.saving)return;
        form.dataset.saving='1';
        const data=event.submitter ? new FormData(form,event.submitter) : new FormData(form);
        const message=url.pathname.endsWith('/message/');
        try{
            const result=await submit(url.pathname,data,create?'New task':message?'Task message or upload':'Task update');
            if(message || create)form.reset();
            if(create && result.task_id){location.assign("/staff/tasks/"+result.task_id+"/");return;}
            if(!result.queued)location.reload();
        }catch{alert('Could not save this change on the device. Please retry.')}
        finally{delete form.dataset.saving}
    },true);
    window.addEventListener('online',flush);
    window.addEventListener('pageshow',flush);
    setInterval(flush,15000);
    document.addEventListener('DOMContentLoaded',async()=>{
        const button=document.getElementById('workPushToggle');
        if(!button)return;
        const reg=await registration;
        if(!reg?.pushManager || !window.Notification){
            button.textContent='Browser push unavailable';
            return;
        }
        let sub=await reg.pushManager.getSubscription();
        const settings=await fetch('/api/work-session/',{cache:'no-store'}).then(r=>r.json()).catch(()=>null);
        if(!settings?.key || settings.scope!==scope){button.textContent='Browser push setup required';return;}
        const update=()=>{window.backgroundPushActive=!!sub;button.disabled=false;button.textContent=sub?'Disable background alerts':'Enable background alerts';};
        async function save(sub,remove=false){
            const res=await fetch('/api/work-push/',{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':token},
                body:JSON.stringify({scope,remove,subscription:sub.toJSON()})});
            if(!res.ok)throw Error();
        }
        update();
        button.onclick=async()=>{
            button.disabled=true;
            try{
                if(sub){
                    await save(sub,true);
                    await sub.unsubscribe();
                    sub=null;
                }else{
                    if(await Notification.requestPermission()!=='granted')throw Error();
                    const raw=settings.key.replace(/-/g,'+').replace(/_/g,'/');
                    const key=Uint8Array.from(atob(raw),c=>c.charCodeAt(0));
                    sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
                    try{await save(sub)}catch(e){await sub.unsubscribe();sub=null;throw e;}
                }
                update();
            }catch{button.disabled=false;button.textContent='Check permissions and retry';}
        };
    });
    async function retryChat(id){
        const row=(await list()).find(r=>r.id===id && r.error && r.url.startsWith('/api/chat/'));
        if(!row)return;
        await transaction(store=>store.put({...row,error:'',after:0}));
        void schedule();
        await flush();
    }
    return {submit,revisions,flush,retryChat,chatRows:()=>queuedChat,suppresses:id=>suppressed.has(id)};
})();
