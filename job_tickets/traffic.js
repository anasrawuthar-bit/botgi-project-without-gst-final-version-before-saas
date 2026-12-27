(() => {
  const tag = document.currentScript;
  if (!tag?.dataset.site || window.zynTrack) return;
  const site = tag.dataset.site;
  const endpoint = new URL('/traffic/' + site + '/', tag.src);
  const key = 'zyn-' + site;
  const id = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,'0')).join('');
  const optedOut = navigator.doNotTrack === '1' || navigator.globalPrivacyControl || tag.dataset.consent === 'denied';
  const query = new URLSearchParams(location.search);
  let ref = '';
  try { ref = new URL(document.referrer).hostname; } catch {}
  const sources = [['google','Google'],['facebook','Facebook'],['instagram','Instagram'],['whatsapp','WhatsApp'],['wa.me','WhatsApp']];
  const source = query.get('utm_source') || (ref && ref !== location.hostname ?
    sources.find(([part]) => ref.includes(part))?.[1] || ref : 'Direct');
  let visitor = id(), session = id(), last = Date.now();
  let attribution = {source, campaign:query.get('utm_campaign')||'', medium:query.get('utm_medium')||''};
  function persist() {
    if (optedOut) return;
    try { localStorage.setItem(key, JSON.stringify({visitor,session,last,attribution})); } catch {}
  }
  if (!optedOut) {
    try {
      const old = JSON.parse(localStorage.getItem(key));
      if (old && last-old.last < 90*86400000) {
        visitor=old.visitor;
        if (last-old.last<1800000 && ((!query.has('utm_source') && !query.has('utm_campaign')) ||
            (old.attribution.source===attribution.source && old.attribution.campaign===attribution.campaign))) {
          session=old.session;
          attribution=old.attribution;
        }
      }
    } catch {}
    persist();
  }
  let pageId = id();
  // Never transmit query strings, job codes, phone numbers or free-form URLs.
  const page = tag.dataset.page || ('/'+location.pathname.split('/').filter(Boolean).slice(0,3)
    .map(p=>/^[a-zA-Z_-]{1,36}$/.test(p)?p:':item').join('/'));
  async function emit(kind, extra={}) {
    if (optedOut && kind!=='enquiry') return;
    if (Date.now()-last>1800000) {
      session=id(); pageId=id(); attribution={source:'Direct',campaign:'',medium:''};
      last=Date.now();
      if(kind!=='page') emit('page');
    }
    last=Date.now(); persist();
    const payload = {visitor,session,page,kind,...attribution,id:['page','pulse'].includes(kind)?pageId:id(),...extra};
    const response = await fetch(endpoint,{method:'POST',body:JSON.stringify(payload),keepalive:true,
      credentials:'same-origin',referrerPolicy:'no-referrer'});
    if(!response.ok) throw Error('Unable to record event');
  }
  window.zynTrack = kind => emit(kind).catch(()=>{});
  zynTrack('page');
  if(tag.dataset.event) zynTrack(tag.dataset.event);
  if(query.get('utm_source')?.toLowerCase()==='whatsapp') zynTrack('whatsapp_link');
  if (!optedOut) setInterval(()=>{if(!document.hidden) zynTrack('pulse')},30000);
  document.addEventListener('click',e=>{
    const a=e.target.closest('a[href],[data-zyn-click]');
    if(!a) return;
    if(a.dataset.zynClick) zynTrack(a.dataset.zynClick);
    else if(a.protocol==='tel:') zynTrack('call');
    else if(a.protocol==='whatsapp:' || /(^|\.)(wa\.me|whatsapp\.com)$/.test(a.hostname)) zynTrack('whatsapp');
    else if(a.hasAttribute('download')) zynTrack('download');
  },true);
  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver(entries=>entries.forEach(item=>{
      if(item.isIntersecting) {zynTrack(item.target.dataset.zynView); observer.unobserve(item.target);}
    }),{threshold:.4});
    document.querySelectorAll('[data-zyn-view]').forEach(el=>observer.observe(el));
  }
  document.querySelectorAll('form[data-zyn-enquiry]').forEach(form=>{
    let requestId=id();
    form.addEventListener('submit',async event=>{
      event.preventDefault();
      if(form.dataset.busy) return;
      const result=form.querySelector('[role=status],output') || form.appendChild(document.createElement('output'));
      const fields=new FormData(form);
      form.dataset.busy='yes';
      result.textContent='Sending…';
      try {
        await emit('enquiry',{id:requestId,name:fields.get('name')||'',phone:fields.get('phone')||'',
          message:fields.get('message')||'',trap:fields.get('website')||'',
          journey:!optedOut && fields.get('journey')==='yes'?'yes':'no'});
        requestId=id(); form.reset(); result.textContent='Thank you. Your enquiry was received.';
      } catch {result.textContent='Could not send. Check your details and try again.';}
      finally {delete form.dataset.busy;}
    });
    form.querySelectorAll('button[type=submit]').forEach(b=>b.disabled=false);
  });
})();
