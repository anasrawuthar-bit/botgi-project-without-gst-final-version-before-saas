function quickReminder(form,minutes){
 const when=minutes?new Date(form.elements.due_date.value):new Date();
 if(minutes)when.setMinutes(when.getMinutes()-minutes);
 else{when.setDate(when.getDate()+1);when.setHours(9,0,0,0)}
 if(!(when>new Date()))return showToast('Choose a later due date first','error');
 form.elements.has_alarm.checked=true;toggleAlarmTimeInput(true);
 form.elements.alarm_time.value=new Date(when-when.getTimezoneOffset()*60000).toISOString().slice(0,16);
}
async function searchWork(){
 const q=document.getElementById('findChat').value.trim();
 if(!q)return showToast('Enter a search term','info');
 try{
 const res=await fetch('/api/work/search/0/?'+new URLSearchParams({q}));
 const data=await res.json();
 const close=document.createElement('button');close.className='btn btn-light btn-sm';close.textContent='Close · '+data.results.length+' results';close.onclick=()=>matchesPanel.hidden=true;
 matchesPanel.replaceChildren(close);matchesPanel.hidden=false;
 for(const row of data.results){
   const link=document.createElement('button');link.className='btn btn-sm text-start w-100 border-bottom text-break';
   link.textContent=row.kind+' · '+row.label;
   link.onclick=()=>{if(row.url)location.assign(row.url);else{selectChannel(row.channel,row.name,row.private,row.type);findMessages('search')}};
   matchesPanel.append(link);
 }
 }catch{showToast('Search failed','error')}
}
let chatMuted=false,chatSocket,chatReconnect;
function connectConversation(){
 clearTimeout(chatReconnect);
 if(chatSocket){chatSocket.onclose=null;chatSocket.close()}
 const id=currentChannelId;
 chatSocket=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws/chat/'+id+'/');
 chatSocket.onmessage=()=>{if(id===currentChannelId)loadMessages(false)};
 chatSocket.onclose=()=>{if(id===currentChannelId)chatReconnect=setTimeout(connectConversation,8000)};
}
window.addEventListener('load',connectConversation);
const draftKey=()=> 'chat-draft-{{ request.user.pk }}-'+currentChannelId;
const composer=document.getElementById('chatTextInput'), matchesPanel=document.getElementById('chatMatches');
const sourceMessages=new Map();
composer.addEventListener('input',()=>sessionStorage.setItem(draftKey(),composer.value));
composer.value=sessionStorage.getItem(draftKey())||'';
document.getElementById('findChat').onkeydown=e=>{if(e.key==='Enter')findMessages('search')};
async function chatPreference(body){
 const id=currentChannelId;
 try{
   const res=await fetch('/api/work/chat/'+id+'/',body?{method:'POST',headers:{'X-CSRFToken':document.querySelector('[name=csrfmiddlewaretoken]').value,'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
   if(!res.ok)throw Error();
   const data=await res.json();
   if(id!==currentChannelId)return;
   if('saved' in data)showToast(data.saved?'Message saved':'Removed from saved','info');
   if('muted' in data){chatMuted=data.muted;document.getElementById('muteChat').textContent=chatMuted?'Unmute':'Mute'}
 }catch{if(body)showToast('Could not update chat preferences','error')}
}
chatPreference();
async function findMessages(mode){
 const id=currentChannelId;
 const params=new URLSearchParams({mode,q:document.getElementById('findChat').value});
 try{
   const res=await fetch('/api/work/chat/'+id+'/?'+params);
   if(!res.ok)throw Error();
   const data=await res.json();
   if(id!==currentChannelId)return;
   const close=document.createElement('button');close.className='btn btn-sm btn-light';close.textContent='Close · '+data.messages.length+' results';close.onclick=()=>matchesPanel.hidden=true;
   matchesPanel.replaceChildren(close);matchesPanel.hidden=false;
   for(const msg of data.messages){
     const button=document.createElement('button');button.className='btn btn-sm text-start d-block w-100 border-bottom text-break';
     const snippet=msg.text_content||msg.media?.file_name||msg.task_card?.title||'Message';
     button.textContent=msg.sender_name+' · '+msg.created_at_date+' · '+snippet;
     button.onclick=()=>{matchesPanel.hidden=true;if(document.getElementById('chat-msg-'+msg.id))scrollToMessage(msg.id);else startReply(msg.id,msg.sender_name,snippet)};
     matchesPanel.append(button);
   }
 }catch{showToast('Could not search this chat','error')}
}
function taskFromMessage(id){
 const msg=sourceMessages.get(id);if(!msg)return;
 const form=document.getElementById('createTaskForm');
 const text=msg.text_content||msg.media?.file_name||'Follow up';
 form.elements.title.value=text.slice(0,80);form.elements.description.value=text;form.dataset.source=id;
 bootstrap.Modal.getOrCreateInstance(document.getElementById('createTaskModal')).show();
}
document.getElementById('createTaskModal').addEventListener('hidden.bs.modal',()=>{
 const form=document.getElementById('createTaskForm');
 if(form.dataset.source){delete form.dataset.source;form.reset()}
});
