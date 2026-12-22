function renderQueuedChat(){
    const area=document.getElementById('chatMessagesArea');
    if(!area || !window.workOutbox)return;
    const confirmed=new Set([...sourceMessages.values()].filter(m=>m.is_me).map(m=>m.client_id));
    const previous=new Map([...area.querySelectorAll('[data-queued-chat]')].map(el=>[el.dataset.queuedChat,el]));
    const rows=workOutbox.chatRows().filter(row=>row.url==='/api/chat/'+currentChannelId+'/send/' && !confirmed.has(row.id));
    let added=false;
    for(const row of rows){
        document.getElementById('chat-empty-notice')?.remove();
        let bubble=previous.get(row.id);
        if(!bubble){
            added=true;
            bubble=document.createElement('div');
            bubble.className='chat-bubble bubble-me';
            bubble.dataset.queuedChat=row.id;
        }
        previous.delete(row.id);
        const fields=new Map(row.fields);
        const file=fields.get('media_file');
        const body=document.createElement('div');
        body.style.whiteSpace='pre-wrap';
        body.style.overflowWrap='anywhere';
        body.textContent=[fields.get('text_content'),file?.name].filter(Boolean).join('\n');
        const meta=document.createElement('div');
        meta.className='d-flex align-items-center justify-content-end gap-1 mt-1 small';
        if(row.queuedAt)meta.textContent=new Date(row.queuedAt).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});
        if(row.error){
            const retry=document.createElement('button');
            retry.type='button';
            retry.className='btn btn-sm btn-link text-reset p-0 ms-1';
            retry.textContent='Retry';
            retry.title=row.error;
            retry.onclick=()=>workOutbox.retryChat(row.id);
            meta.append(retry);
        }else{
            const clock=document.createElement('i');
            clock.className='fa-regular fa-clock';
            clock.title='Waiting to send';
            clock.setAttribute('role','img');
            clock.setAttribute('aria-label',clock.title);
            meta.append(clock);
        }
        bubble.replaceChildren(body,meta);
        area.append(bubble);
    }
    for(const [id,el] of previous){
        if(!el.dataset.sent || confirmed.has(id) || el.dataset.sent!==String(currentChannelId))el.remove();
    }
    if(added)scrollToBottom(true);
}
window.addEventListener('chat-queue-changed',renderQueuedChat);
document.addEventListener('DOMContentLoaded',renderQueuedChat);
