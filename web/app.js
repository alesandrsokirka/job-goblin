'use strict';
const $=id=>document.getElementById(id);
let data=null,view='new',selected=null,detailTab='note',dirty=false,saveTimer=null,stopped=false,polling=false;
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const labels={new:'Your discoveries',saved:'Saved for later',applying:'Applications in progress',applied:'Your applications',dismissed:'Dismissed roles'};
function toast(message){$('toast').textContent=message;$('toast').classList.add('show');clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').classList.remove('show'),4500)}
async function api(path,body){const options=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-App-Token':window.APP_TOKEN},body:JSON.stringify(body)};const r=await fetch(path,options);const result=await r.json();if(!r.ok)throw new Error(result.error||'Action failed');return result}
function current(){return data?.jobs.find(j=>j.id===selected)}
function age(t){const days=Math.floor((Date.now()/1000-t)/86400);return days<=0?'Found today':days===1?'Found yesterday':`Found ${days} days ago`}
function visibleJobs(){let jobs=data.jobs.filter(j=>j.status===view);const q=$('filter').value.toLowerCase().trim();if(q)jobs=jobs.filter(j=>(j.title+' '+j.company+' '+j.description).toLowerCase().includes(q));const payMin=Number($('pay-min').value),payOnly=$('pay-only').checked;jobs=jobs.filter(j=>j.salary_max==null?!payOnly:j.salary_max>=payMin);const sort=$('sort').value;return jobs.sort((a,b)=>sort==='recent'?b.first_seen-a.first_seen:sort==='company'?a.company.localeCompare(b.company):sort==='pay'?(b.salary_max||0)-(a.salary_max||0)||b.score-a.score:b.score-a.score)}
function card(j){return `<button class="job-card ${j.id===selected?'selected':''}" data-id="${esc(j.id)}" aria-pressed="${j.id===selected}"><div class="card-top"><span class="company-logo">${esc(j.company.slice(0,1))}</span><span class="company">${esc(j.company)}</span><span class="fit">${j.score==null?'Scoring…':j.score+'% fit'}</span></div><h3>${esc(j.title)}</h3><div class="card-meta">◎ ${esc(j.location)}${j.salary?` · <span class="pay">${esc(j.salary)}</span>`:''}</div><div class="card-bottom"><span>${age(j.first_seen)}</span><span class="ready">${j.direct?'↗ Direct · ':''}✦ Note ready</span></div></button>`}
function renderList(){if(!data)return;const jobs=visibleJobs();if(!jobs.some(j=>j.id===selected)){selected=jobs[0]?.id??null;dirty=false;renderDetail()};$('queue-title').textContent=labels[view];$('queue-count').textContent=`${jobs.length} role${jobs.length===1?'':'s'}`;const oldScroll=$('job-list').scrollTop;$('job-list').innerHTML=jobs.map(card).join('')||`<div class="empty"><div>◫</div><h2>${view==='applied'?'Your first application starts here.':'Nothing here yet.'}</h2><p>${view==='new'?'New remote matches appear here after a search. Check source health if a board is unavailable.':'Move a job into this queue to keep your day organized.'}</p></div>`;$('job-list').scrollTop=oldScroll;$('job-list').querySelectorAll('[data-id]').forEach(el=>el.onclick=async()=>{try{await saveNote();selected=el.dataset.id;dirty=false;renderList();renderDetail()}catch(e){toast(e.message)}})}
function renderDetail(){const j=current();if(!j){$('detail').innerHTML='<div class="empty"><div>✦</div><h2>A little less searching.<br>A little more possibility.</h2><p>Select a role to see why it matches and prepare your introduction.</p></div>';return}
$('detail').innerHTML=`<div class="detail-head"><div class="detail-company"><div class="company-logo">${esc(j.company.slice(0,1))}</div><span>${esc(j.company)}<small>${esc(j.board)} · ${age(j.first_seen)}</small></span></div><h2>${esc(j.title)}</h2><div class="tags"><span class="tag">◎ ${esc(j.location)}</span><span class="tag">${j.score==null?'Scoring…':j.score+'% estimated fit'}</span>${j.salary?`<span class="tag pay">${esc(j.salary)}</span>`:''}${j.scoring_method==='title_only'?'<span class="tag mode" title="LinkedIn did not share the description yet; scored from title, company and location">Title only</span>':''}${j.work_mode?`<span class="tag mode">${esc(j.work_mode)}</span>`:''}${j.applied_before?`<span class="tag dup">Already applied ${esc(j.applied_before.date)}</span>`:''}${j.direct?'<span class="tag direct" title="Found the same role on the employer’s own job board">Direct on employer site</span>':''}<span class="tag">${esc(j.status==='new'?'New match':j.status)}</span></div><div class="detail-actions"><button class="primary" id="apply" ${!j.url?'disabled':''}>${j.direct?'Apply on company site · auto-fill':['linkedin','indeed'].includes(j.board)?'Apply with help · '+boardLabel(j):'Apply · auto-fill the form'}</button><button id="save-job">${j.status==='saved'?'★ Saved':'☆ Save'}</button><button id="dismiss" aria-label="${j.status==='dismissed'?'Restore job':'Dismiss job'}">${j.status==='dismissed'?'Restore':'Dismiss'}</button></div></div><div id="form-status" role="status" hidden></div><div class="assistant-actions"><button id="ask-ai">Ask AI about a question</button><button id="paste-form">Paste employer link</button>${boardJob(j)?'<button id="normal-browser">Open in my browser ↗</button>':''}</div><div class="tab-bar"><button class="${detailTab==='note'?'active':''}" id="tab-note">Your introduction</button><button class="${detailTab==='job'?'active':''}" id="tab-job">Role & fit</button></div><div class="detail-body">${detailTab==='note'?`<div class="note-label"><strong>A human story. An AI introduction.</strong><span>${j.story_by_ai?'✦ Story chosen by your local AI':'✦ Made for this role'}</span></div><p class="note-help">Technical, candid, a little witty. Built from your résumé’s verified project stories. Make it yours before applying.</p><textarea class="editor" id="note" aria-label="Cover note" spellcheck="true">${esc(j.note)}</textarea><div class="note-tools"><select id="style" aria-label="Writing style"><option value="witty" ${j.style==='witty'?'selected':''}>Witty + technical</option><option value="technical" ${j.style==='technical'?'selected':''}>Technical</option><option value="concise" ${j.style==='concise'?'selected':''}>Concise</option></select><button id="regenerate">Another angle</button><button id="copy">Copy note</button><button id="letter-pdf" title="Save as a PDF in Downloads › Job Agent letters, ready to attach">PDF</button><button id="letter-docx" title="Save as a Word document in Downloads › Job Agent letters">Word</button><span class="save-indicator" id="save-indicator">Saved locally</span></div><div class="apply-help">${applyHelp(j)}<br><button id="mark-applied">${j.status==='applied'?'Undo applied status':'I submitted this application'}</button></div>`:`<div class="fit-reason"><strong>Why this role surfaced</strong><br>${esc(j.score_reason)}<br><small>Estimated match, not a hiring prediction. Check all requirements and remote-location restrictions.</small></div><div class="description">${esc(j.description||'The full description is not available. Open the posting to check the employer’s requirements.')}</div><p class="note-help">${esc(j.posted||'Posting date unavailable')}</p><button id="open-posting">View original posting</button>${!j.direct&&['linkedin','indeed'].includes(j.board)?' <button id="find-direct" title="Search for this role on the company’s own careers site">Find on company site</button>':''}`}</div>`;
$('tab-note').onclick=()=>{detailTab='note';renderDetail()};$('tab-job').onclick=async()=>{try{await saveNote();detailTab='job';renderDetail()}catch(e){toast(e.message)}};
bindAssistant(j);$('apply').onclick=()=>applyJob();$('save-job').onclick=()=>setStatus(j.status==='saved'?'new':'saved');$('dismiss').onclick=()=>setStatus(j.status==='dismissed'?'new':'dismissed');
if(detailTab==='note'){$('note').oninput=()=>{dirty=true;$('save-indicator').textContent='Unsaved edits';clearTimeout(saveTimer);saveTimer=setTimeout(()=>saveNote().catch(e=>toast(e.message)),750)};$('copy').onclick=copyNote;$('letter-pdf').onclick=()=>saveLetter('pdf');$('letter-docx').onclick=()=>saveLetter('docx');$('regenerate').onclick=()=>regenerate(true);$('style').onchange=()=>regenerate(false);$('mark-applied').onclick=()=>j.status==='applied'?setStatus('new'):$('applied-dialog').showModal()}else{$('open-posting').onclick=()=>{if(j.url)api('/api/open',{id:j.id}).then(()=>toast('Posting opened in your browser.')).catch(e=>toast(e.message))};if($('find-direct'))$('find-direct').onclick=()=>api('/api/open',{id:j.id,find:true}).then(()=>toast('Searching for the company’s own posting in your browser.')).catch(e=>toast(e.message))}}
async function saveNote(){clearTimeout(saveTimer);const j=current(),editor=$('note');if(!dirty||!j||!editor)return;const value=editor.value;const id=j.id;await api('/api/job',{id,note:value});const saved=data.jobs.find(x=>x.id===id);if(saved)saved.note=value;if(selected===id&&$('note')?.value===value){dirty=false;if($('save-indicator'))$('save-indicator').textContent='Saved locally'}}
function applyHelp(j){if(data.apply_ready&&!data.apply_ready.ready)return 'Applying is paused until your profile has: '+data.apply_ready.missing.map(m=>esc(m.split(':')[0])).join(', ')+'. Open Profile & résumé to add them.';return boardJob(j)?'For Easy Apply, paste a question into Ask AI. For a company form, approve its address here or use Paste employer link.':'Review the filled form and press Submit yourself. You can also paste any application question into Ask AI.'}
async function saveLetter(format,show=true){const j=current();if(!j)return null;try{const r=await api('/api/letter',{id:j.id,format,note:$('note')?.value??j.note,show});if(show)toast(`Saved “${r.name}” in Downloads › Job Agent letters.`);return r}catch(e){toast(e.message);return null}}
async function copyNote(){try{await navigator.clipboard.writeText($('note')?.value??current().note);toast('Introduction copied. Ready to paste.')}catch(e){toast('Clipboard unavailable. Select the note and copy it manually.')}}
async function applyJob(employerUrl=''){
  const j=current();if(!j?.url&&!employerUrl)return false;
  const note=$('note')?.value??j.note;
  const payload={id:j.id,note,assist:true,employer_url:employerUrl};
  let copied=false;
  if(!employerUrl)try{await navigator.clipboard.writeText(note);copied=true}catch(e){}
  try{
    await saveNote();
    let r=await api('/api/apply',payload);
    if(r.mode==='duplicate'){
      if(!confirm('You already applied to '+r.applied.title+' at '+j.company+' on '+r.applied.date+'. Apply again?'))return false;
      r=await api('/api/apply',{...payload,again:true});
    }
    if(r.mode==='closed'){
      if(!confirm(j.company+' has taken this posting down, so it is probably closed. Dismiss it? (Cancel opens it anyway.)')){r=await api('/api/apply',{...payload,again:true,anyway:true})}
      else{await api('/api/job',{id:j.id,status:'dismissed'});toast('Dismissed: the employer removed this posting.');await refresh(true);return false}
    }
    if(r.mode==='blocked'){window.showMissing(r);return false}
    j.status=j.status==='applied'?'applied':'applying';
    view=j.status;selected=j.id;
    data.applying[j.id]={state:r.mode==='handoff'?'board':r.mode==='window'?'opening':'browser'};
    document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.view===view));
    renderList();renderDetail();renderSummary();
    toast(r.mode==='handoff'?'Click Apply there, then return here to confirm the employer site.':r.mode==='window'?'Employer window opening. Review the form before submitting.':(copied?'Note copied. ':'')+'Posting opened in your browser.');
    return true;
  }catch(e){if(employerUrl)throw e;toast(e.message);return false}
}
async function setStatus(status){try{await saveNote();const j=current();await api('/api/job',{id:j.id,status});j.status=status;renderList();renderDetail();renderSummary();toast(status==='applied'?'Application recorded. Nice work.':'Job updated.')}catch(e){toast(e.message)}}
async function regenerate(another){const j=current();if(!j)return;try{await saveNote();$('regenerate').disabled=true;await api('/api/job',{id:j.id,action:'regenerate',style:$('style').value,another});await refresh(true);toast('Fresh angle, same verified experience.')}catch(e){toast(e.message)}finally{if($('regenerate'))$('regenerate').disabled=false}}
function boardJob(j){return !j.direct && ['linkedin','indeed'].includes(j.board)}
function boardLabel(j){return j.board==='linkedin'?'LinkedIn':'Indeed'}
function renderBoardSearch(){
  const select=$('board-role'),titles=data.profile.titles?.length?data.profile.titles:['Data Analyst','Data Engineer'];
  if(select.dataset.titles===JSON.stringify(titles))return;
  select.dataset.titles=JSON.stringify(titles);
  select.replaceChildren(...titles.map(t=>new Option('Remote US · '+t,t)));
  select.onchange=()=>{
    $('search-li').href='https://www.linkedin.com/jobs/search/?'+new URLSearchParams({keywords:select.value,location:'United States',f_WT:'2',sortBy:'DD'});
    $('search-in').href='https://www.indeed.com/jobs?'+new URLSearchParams({q:select.value,l:'United States',sc:'0kf:attr(DSQF7);',sort:'date'});
  };
  select.onchange();
}
function renderSources(s){
  const summary=s.summary||{},sources=summary.source_results||[];
  const count=status=>sources.filter(x=>x.status===status).length;
  const off=(data.supervisor?.overrides||[]).filter(x=>x.key.startsWith('boards.')&&x.value===false);
  const numbers=[count('success')+' checked',count('failed')+' unavailable'];
  if(count('paused'))numbers.push(count('paused')+' paused');
  if(off.length)numbers.push(off.length+' off');
  $('source-summary').textContent=sources.length?numbers.join(' · '):'No source checks yet';
  const row=(title,value)=>'<div class="source-row"><strong>'+esc(title)+'</strong><span>'+esc(value)+'</span></div>';
  const now=Date.now();
  $('source-body').innerHTML=off.map(x=>row(x.key==='boards.linkedin'?'LinkedIn':x.key.slice(7),'Off in settings')).join('')+
    [...sources].sort((a,b)=>Number(a.status==='success')-Number(b.status==='success')).map(r=>{
      const pause=r.until*1000>now?'Paused until '+new Date(r.until*1000).toLocaleString():'Skipped during pause';
      return row(r.source,r.status==='paused'?pause:r.status==='failed'?'Unavailable':(r.count||0)+' postings');
    }).join('')+(summary.errors||[]).map(e=>'<div class="source-error">'+esc(e)+'</div>').join('')+
    '<div class="source-foot">'+s.queued+' postings awaiting evaluation. '+(summary.finished_at?'Last search '+esc(new Date(summary.finished_at).toLocaleString()):'Searches begin when the app opens.')+'</div>';
}
function paintHandoff(){
  const j=current(),box=$('form-status');
  if(!j||!box)return;
  const a=data.applying?.[j.id]||{};
  const key=JSON.stringify([j.id,a.state,a.ticket,a.filled,a.ai,a.missing]);
  if(box.dataset.state===key)return;
  box.dataset.state=key;
  box.hidden=false;
  box.replaceChildren();
  if(a.state==='confirm'){
    box.textContent='Check that '+a.host+' is the right site for '+j.company+'. Your details and files will be filled there.';
    const b=document.createElement('button');b.className='primary';b.textContent='Fill on '+a.host;
    b.onclick=async()=>{b.disabled=true;try{await api('/api/continue-form',{id:j.id,ticket:a.ticket});box.textContent='Connecting to the employer form…'}catch(e){toast(e.message);b.disabled=false}};
    box.append(b);
  }else if(a.state==='board'||a.state==='opening'&&boardJob(j)){
    box.textContent='Click Apply on '+boardLabel(j)+' in the separate window. When the employer page opens, come back here to approve the site. For Easy Apply, use Ask AI below.';
  }else if(a.state==='connecting'||a.state==='filling'||a.state==='opening')box.textContent='Preparing your application…';
  else if(a.state==='error')box.textContent='Could not open the assisted window. Use the original posting and paste the employer form link here.';
  else if(a.state==='open')box.textContent=a.filled==null?'Waiting for the application form. Click Apply on the employer site if needed.':'Filled '+a.filled+' fields from your profile and '+(a.ai||0)+' with AI. Review all answers and submit yourself.';
  else box.hidden=true;
  if(a.state==='open'){
    const b=document.createElement('button');
    b.textContent='Fill this step';
    b.onclick=async()=>{
      b.disabled=true;
      try{await api('/api/refill',{id:j.id});toast('Checking the current step for empty fields.')}
      catch(e){toast(e.message)}
      finally{setTimeout(()=>{b.disabled=false},1500)}
    };
    box.append(b);
  }
}
function bindAssistant(j){
  $('ask-ai').onclick=()=>showAssistant(j,false);
  $('paste-form').onclick=()=>showAssistant(j,true);
  if($('normal-browser'))$('normal-browser').onclick=()=>api('/api/open',{id:j.id}).catch(e=>toast(e.message));
  paintHandoff();
}
let assistJob=null,assistSerial=0;
function showAssistant(j,link){
  assistJob=j.id;assistSerial++;$('form-question').readOnly=false;
  $('assist-form').reset();
  $('assist-heading').textContent=link?'Fill an employer form':'Ask AI about a form question';
  $('assist-role').textContent=j.title+' · '+j.company;
  $('assist-go').textContent=link?'Open & fill form':'Draft answer';
  $('assist-go').disabled=false;
  $('assist-link').hidden=!link;$('assist-qa').hidden=link;
  $('form-question').disabled=link;$('employer-url').disabled=!link;
  $('employer-url').required=link;$('form-question').required=!link;
  $('draft-box').hidden=$('copy-answer').hidden=true;
  $('assist-message').textContent=link?'':'Paste one question from Easy Apply or another form. You can edit the draft before copying it.';
  $('assist-dialog').showModal();
  $(link?'employer-url':'form-question').focus();
}
$('assist-close').onclick=()=>$('assist-dialog').close();
$('form-question').oninput=()=>{$('draft-box').hidden=$('copy-answer').hidden=true;$('assist-message').textContent=''};
$('assist-dialog').onclose=()=>{assistSerial++};
$('copy-answer').onclick=async()=>{try{await navigator.clipboard.writeText($('form-answer').value);$('assist-message').textContent='Copied. Paste into the application.'}catch(e){$('form-answer').select();$('assist-message').textContent='Press Ctrl+C to copy.'}};
$('assist-form').onsubmit=async event=>{
  event.preventDefault();
  if(current()?.id!==assistJob){$('assist-message').textContent='The selected job changed. Reopen the assistant.';return}
  const serial=assistSerial;
  $('assist-go').disabled=true;
  try{
    if(!$('assist-link').hidden){
      const url=new URL($('employer-url').value.trim());
      if(url.protocol!=='https:')throw Error('Use the HTTPS employer link.');
      if(!confirm('Fill your details and files on '+url.host+' for '+current().company+'?'))return;
      if(await applyJob(url.href))$('assist-dialog').close();
      else $('assist-message').textContent='Check the employer URL and try again.';
    }else{
      $('assist-message').textContent='Checking your profile and résumé…';
      $('draft-box').hidden=$('copy-answer').hidden=true;
      $('form-question').readOnly=true;
      const r=await api('/api/draft-answer',{id:assistJob,question:$('form-question').value});
      if(serial!==assistSerial)return;
      $('form-answer').value=r.answer;
      $('draft-box').hidden=$('copy-answer').hidden=false;
      $('assist-message').textContent=r.source+' · Check the wording before pasting.';
    }
  }catch(e){if(serial===assistSerial)$('assist-message').textContent=e.message}
  finally{if(serial===assistSerial){$('assist-go').disabled=false;$('form-question').readOnly=false}}
};
function renderSummary(){if(!data)return;for(const state of Object.keys(labels))$('count-'+state).textContent=data.jobs.filter(j=>j.status===state).length;const active=data.jobs.filter(j=>!['applied','dismissed'].includes(j.status));$('metric-matches').textContent=active.length;$('metric-notes').textContent=active.filter(j=>j.note).length;$('metric-applied').textContent=data.jobs.filter(j=>j.status==='applied').length;const s=data.search;const mins=Math.max(0,Math.ceil((s.next_search*1000-Date.now())/60000));$('run-title').textContent=s.enabled?'LIVE SEARCH':'AUTO SEARCH PAUSED';$('run-label').textContent=s.running?'Searching online':s.enabled?'Watching for matches':'Paused';$('run-dot').classList.toggle('busy',s.running);$('run-subtitle').textContent=s.running?'You can keep reviewing while I search.':s.enabled?`Next search in ${mins} min · every ${s.interval} min`:'Your inbox and notes are still available.';$('search-now').disabled=s.running;$('search-now').textContent=s.running?'Search in progress':'Search now';renderSources(s);renderBoardSearch();paintHandoff();$('person-name').innerHTML=esc(data.profile.name||'Welcome')+'<small>'+(data.profile.remote?'Remote · United States':esc(data.profile.location||''))+'</small>';$('avatar').textContent=String(data.profile.name||'?').split(/\s+/).map(w=>w[0]||'').join('').slice(0,2).toUpperCase()}
async function refresh(force=false){if(stopped||polling)return;polling=true;try{const next=await api('/api/state');const editor=$('note');const caret=editor?[editor.selectionStart,editor.selectionEnd]:null;const editing=editor===document.activeElement||dirty;if(editing&&current()){const nextJob=next.jobs.find(j=>j.id===selected);if(nextJob)nextJob.note=editor.value}if(!data&&!localStorage.getItem('payFilter')){const floor=Number(String(next.profile.minimum_salary||'').replace(/[^0-9.]/g,''));const pick=[...$('pay-min').options].map(o=>Number(o.value)).filter(v=>v<=floor*(floor<1000?1000:1)).pop();if(pick)$('pay-min').value=String(pick)}data=next;renderSummary();renderList();if(window.onAppData)window.onAppData(data);if(force||!$('note')&&!$('open-posting'))renderDetail();$('run-title').removeAttribute('title')}catch(e){$('run-label').textContent='Connection lost';$('run-subtitle').textContent='Reopen Job Goblin if the app has stopped.'}finally{polling=false}}
async function heartbeat(){if(!stopped)try{await api('/api/heartbeat',{})}catch(e){}}
document.querySelectorAll('.nav').forEach(n=>n.onclick=async()=>{try{await saveNote();view=n.dataset.view;selected=null;dirty=false;document.querySelectorAll('.nav').forEach(x=>x.classList.toggle('active',x===n));renderList();renderDetail()}catch(e){toast(e.message)}});
$('filter').oninput=async()=>{try{await saveNote();renderList()}catch(e){toast(e.message)}};$('sort').onchange=async()=>{try{await saveNote();renderList()}catch(e){toast(e.message)}};
const payPrefs=JSON.parse(localStorage.getItem('payFilter')||'null');if(payPrefs){$('pay-min').value=String(payPrefs.min);$('pay-only').checked=!!payPrefs.only}
const payChanged=async()=>{localStorage.setItem('payFilter',JSON.stringify({min:Number($('pay-min').value),only:$('pay-only').checked}));try{await saveNote();renderList()}catch(e){toast(e.message)}};$('pay-min').onchange=payChanged;$('pay-only').onchange=payChanged;$('today').textContent=new Date().toLocaleDateString(undefined,{weekday:'long',month:'long',day:'numeric'});
$('search-now').onclick=async()=>{try{const result=await api('/api/search',{});toast(result.message);await refresh()}catch(e){toast(e.message)}};
$('source-toggle').onclick=()=>{$('source-body').hidden=!$('source-body').hidden;$('source-toggle').setAttribute('aria-expanded',String(!$('source-body').hidden))};
$('settings-open').onclick=()=>{$('auto-search').checked=data.search.enabled;$('interval').value=String(data.search.interval);$('settings').showModal()};
$('settings-save').onclick=async()=>{try{await api('/api/settings',{enabled:$('auto-search').checked,interval:Number($('interval').value)});$('settings').close();await refresh();toast('Search settings saved.')}catch(e){toast(e.message)}};
$('confirm-applied').onclick=async()=>{$('applied-dialog').close();await setStatus('applied')};$('quit').onclick=()=>$('quit-dialog').showModal();$('confirm-quit').onclick=async()=>{try{await saveNote();await api('/api/shutdown',{});stopped=true;$('quit-dialog').close();$('run-label').textContent='App stopped';$('run-subtitle').textContent='Your work is saved. You can close this tab.';$('search-now').disabled=true;toast('Job Goblin stopped. See you next time.')}catch(e){toast(e.message)}};
window.addEventListener('beforeunload',event=>{if(dirty){event.preventDefault();event.returnValue=''}});
window.focusJob=async id=>{view='new';selected=id;dirty=false;document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.view===view));await refresh(true)};
heartbeat();refresh(true);setInterval(heartbeat,20000);setInterval(refresh,5000);
