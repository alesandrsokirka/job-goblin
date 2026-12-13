'use strict';
// First-run wizard, local AI setup and the supervisor panel.
(() => {
  const w = {step: 1, mode: 'full', draft: null, hw: null, autoOpened: false, uploaded: null, aiChoice: null};
  const titles = {1: 'About you', 2: 'Your resume', 3: 'Choose your local AI', 4: 'Check your profile'};
  const list = v => String(v || '').split(',').map(s => s.trim()).filter(Boolean);
  const time = t => new Date(t * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  const sourceName = s => { const [ats, token] = s.split(':'); const names = {linkedin: 'LinkedIn', indeed: 'Indeed', greenhouse: 'Greenhouse', lever: 'Lever', ashby: 'Ashby'}; return token ? `${names[ats] || ats} · ${token}` : (names[s] || s); };
  const keyName = {min_score: 'Match threshold', 'boards.linkedin': 'LinkedIn', 'boards.indeed': 'Indeed',
    'ollama.model': 'AI model', 'ollama.timeout': 'AI time limit (s)', 'ollama.enabled': 'Local AI'};
  const show = v => v === true ? 'on' : v === false ? 'off' : esc(v);

  // ------------------------------------------------------------------ wizard
  function open(mode) {
    w.mode = mode; w.draft = null;
    const p = (data && data.profile) || {};
    $('wz-name').value = p.name || ''; $('wz-email').value = p.email || ''; $('wz-location').value = p.location || ''; $('wz-phone').value = p.phone || ''; $('wz-linkedin').value = p.linkedin || '';
    $('wz-titles').value = (p.titles || []).join(', '); $('wz-pronouns').value = p.pronouns || 'they';
    const modes = p.work_modes || (p.remote === false ? ['remote', 'hybrid', 'onsite'] : ['remote']);
    for (const m of ['remote', 'hybrid', 'onsite']) $('wz-mode-' + m).checked = modes.includes(m);
    $('wz-review').hidden = true; $('wz-notes').innerHTML = ''; $('wz-draft').hidden = false;
    go(mode === 'ai' ? 3 : 1);
    if (!$('wizard').open) $('wizard').showModal();
  }
  function go(step) {
    w.step = step;
    document.querySelectorAll('.wiz-page').forEach(p => p.hidden = Number(p.dataset.step) !== step);
    document.querySelectorAll('.wiz-steps i').forEach((d, i) => d.classList.toggle('on', i < step));
    $('wiz-title').textContent = titles[step];
    $('wiz-step-label').textContent = w.mode === 'ai' ? 'AI setup' : `Step ${step} of 4`;
    $('wiz-back').hidden = w.mode === 'ai' || step === 1;
    if (step === 3) loadHardware();
    updateNext();
  }
  function updateNext() {
    const running = ['starting', 'installing', 'downloading', 'testing'].includes(aiJob().phase);
    const next = $('wiz-next');
    next.disabled = false;
    if (w.step === 3) {
      next.textContent = w.mode === 'ai' ? 'Done' : 'Next';
      next.disabled = running;
      if (running) next.textContent = 'Downloading…';
    } else if (w.step === 4) {
      next.textContent = 'Save and start searching';
      next.disabled = !w.draft;
    } else next.textContent = 'Next';
  }
  const aiJob = () => (data && data.ai && data.ai.job) || {phase: 'idle'};

  async function next() {
    try {
      if (w.step === 1) {
        if (!$('wz-name').value.trim()) throw new Error('Please enter your name.');
        if (!list($('wz-titles').value).length) throw new Error('Add at least one job title to search for.');
        return go(2);
      }
      if (w.step === 2) {
        const file = $('wz-file').files[0];
        if (file && w.uploaded !== file) {
          $('wiz-next').disabled = true; $('wiz-next').textContent = 'Reading file…';
          const b64 = await new Promise((ok, fail) => { const r = new FileReader();
            r.onload = () => ok(String(r.result).split(',')[1] || ''); r.onerror = () => fail(new Error('File could not be read')); r.readAsDataURL(file); });
          const result = await api('/api/setup/resume', {filename: file.name, data: b64});
          $('wz-resume').value = result.text; w.uploaded = file;
        }
        if ($('wz-resume').value.trim().length < 200) throw new Error('Add your resume: choose a file or paste the text.');
        return go(3);
      }
      if (w.step === 3) {
        if (w.mode === 'ai') { $('wizard').close(); return refresh(); }
        return go(4);
      }
      if (w.step === 4) return save();
    } catch (e) { toast(e.message); updateNext(); }
  }

  // ---------------------------------------------------------------- AI step
  async function loadHardware() {
    $('ai-hw').textContent = 'Checking this computer…'; $('ai-options').innerHTML = '';
    try {
      const r = await api('/api/ai/hardware', {}); w.hw = r;
      const h = r.hardware, gpu = h.gpus[0];
      $('ai-hw').innerHTML = `<strong>This PC:</strong> ${gpu ? esc(gpu.name) + ' · ' + h.vram_gb + (gpu.shared ? ' GB usable for AI · ' : ' GB video memory · ') : 'no supported graphics chip · '}${h.ram_gb} GB memory · ${h.free_disk_gb} GB free disk<br>${esc(r.why)}` +
        (r.ollama.installed ? '' : '<br><small>Ollama (the free program that runs local AI) will be downloaded from ollama.com and installed first.</small>');
      const installed = new Set(r.ollama.models);
      const choice = w.aiChoice || (r.enabled !== false && installed.has(r.current) ? r.current : r.recommended);
      $('ai-options').innerHTML = r.options.map(o => {
        const ok = o.runs_on && o.fits_disk;
        const speed = !o.fits_disk ? 'not enough disk space' : o.runs_on === 'gpu' ? 'fast on your graphics card' : o.runs_on === 'cpu' ? 'slower, runs on the processor' : 'too large for this PC';
        return `<label class="ai-option ${ok ? '' : 'off'}"><input type="radio" name="ai-model" value="${esc(o.model)}" ${o.model === choice ? 'checked' : ''} ${ok ? '' : 'disabled'}>
          <span><strong>${esc(o.model)}</strong>${o.model === r.recommended ? ' <em>recommended</em>' : ''}${installed.has(o.model) ? ' <em class="have">installed</em>' : ''}${o.model === r.current && r.enabled !== false ? ' <em class="have">in use</em>' : ''}
          <small>${esc(o.label)} · ${o.size_gb} GB download · ${speed}</small></span></label>`;
      }).join('');
      $('ai-options').querySelectorAll('input').forEach(i => i.onchange = () => { w.aiChoice = i.value; });
      $('ai-install').disabled = !r.recommended && !r.options.some(o => o.runs_on && o.fits_disk);
    } catch (e) { $('ai-hw').textContent = 'Could not check this computer: ' + e.message; }
    renderProgress();
  }
  async function install() {
    const picked = document.querySelector('input[name="ai-model"]:checked');
    if (!picked) return toast('Choose a model first.');
    try { await api('/api/ai', {action: 'install', model: picked.value}); await refresh(); } catch (e) { toast(e.message); }
  }
  async function skip() {
    try {
      await api('/api/ai', {action: 'keywords'});
      toast('OK — jobs will be matched by keywords. You can add AI later from "AI setup".');
      if (w.mode === 'ai') { $('wizard').close(); refresh(); } else go(4);
    } catch (e) { toast(e.message); }
  }
  function renderProgress() {
    const job = aiJob();
    const active = job.phase !== 'idle';
    $('ai-progress').hidden = !active;
    if (active) {
      $('ai-message').textContent = job.message || '';
      $('ai-bar').style.width = job.progress == null ? '100%' : Math.round(job.progress * 100) + '%';
      $('ai-bar').classList.toggle('busy', job.progress == null && job.phase !== 'done' && job.phase !== 'error');
      $('ai-progress').classList.toggle('error', job.phase === 'error');
    }
    const running = ['starting', 'installing', 'downloading', 'testing'].includes(job.phase);
    $('ai-install').disabled = running; $('ai-skip').disabled = running;
    if (job.phase === 'done' && w.step === 3 && !w.doneSeen) { w.doneSeen = true; loadHardware(); }
    if (job.phase !== 'done') w.doneSeen = false;
  }

  // ------------------------------------------------------------ profile step
  function basics() {
    return {name: $('wz-name').value.trim(), email: $('wz-email').value.trim(), location: $('wz-location').value.trim(),
      phone: $('wz-phone').value.trim(), linkedin: $('wz-linkedin').value.trim(),
      target_titles: list($('wz-titles').value), pronouns: $('wz-pronouns').value,
      work_modes: ['remote', 'hybrid', 'onsite'].filter(m => $('wz-mode-' + m).checked)};
  }
  async function draft() {
    const btn = $('wz-draft');
    btn.disabled = true; btn.textContent = 'Reading your resume… this can take a minute';
    try {
      const r = await api('/api/setup/draft', {basics: basics(), resume_text: $('wz-resume').value});
      w.draft = r.profile;
      $('wz-notes').innerHTML = (r.method === 'ai' ? '<div class="wz-note ok">Drafted by your local AI from the resume. Lines that did not match the resume were removed.</div>' : '<div class="wz-note">Drafted with simple rules (no AI). Please check skills and stories.</div>') +
        r.notes.map(n => `<div class="wz-note">${esc(n)}</div>`).join('');
      $('wz-r-titles').value = w.draft.target_titles.join(', ');
      $('wz-r-skills').value = w.draft.skills.join(', ');
      renderStories(); $('wz-review').hidden = false; btn.hidden = true;
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = 'Create my profile'; updateNext(); }
  }
  function renderStories() {
    $('wz-stories').innerHTML = w.draft.cover_letter_stories.map((s, i) => `<div class="wz-story"><textarea data-i="${i}" rows="3" aria-label="Story ${i + 1}">${esc(s.body)}</textarea><button type="button" data-remove="${i}" aria-label="Remove story">Remove</button></div>`).join('') || '<div class="wz-note">No stories yet. Add one concrete achievement from your resume.</div>';
    $('wz-stories').querySelectorAll('textarea').forEach(t => t.oninput = () => { w.draft.cover_letter_stories[t.dataset.i].body = t.value; });
    $('wz-stories').querySelectorAll('[data-remove]').forEach(b => b.onclick = () => { w.draft.cover_letter_stories.splice(Number(b.dataset.remove), 1); renderStories(); });
  }
  async function save() {
    const profile = {...w.draft, ...{name: basics().name, email: basics().email, location: basics().location, pronouns: basics().pronouns,
       phone: basics().phone, linkedin: basics().linkedin},
      preferred_name: basics().name.split(/\s+/)[0], target_titles: list($('wz-r-titles').value), skills: list($('wz-r-skills').value)};
    const modes = basics().work_modes.length ? basics().work_modes : ['remote'];
    profile.requirements = {...(profile.requirements || {}), work_modes: modes, needs_remote: modes.length === 1 && modes[0] === 'remote'};
    profile.cover_letter_stories = profile.cover_letter_stories.filter(s => s.body.trim()).map(s => ({...s, keywords: s.keywords && s.keywords.length ? s.keywords : profile.skills.slice(0, 5).map(x => x.toLowerCase())}));
    $('wiz-next').disabled = true;
    try {
      const r = await api('/api/setup/save', {profile});
      $('wizard').close(); toast(r.message); await refresh(true);
    } catch (e) { toast(e.message); updateNext(); }
  }

  // ------------------------------------------------------- supervisor panel
  function renderSupervisor(d) {
    const s = d.supervisor || {};
    const paused = (s.sources || []).filter(x => x.paused_until);
    const items = [];
    for (const g of s.suggestions || []) {
      const action = g.kind === 'notice' ? (g.id === 'notice:ollama' ? `<button type="button" data-ai-open>Open AI setup</button>` : '') : `<button type="button" class="primary" data-apply="${esc(g.id)}">Apply</button>`;
      items.push(`<div class="sup-item"><div><strong>${esc(g.title)}</strong><small>${esc(g.why)}</small></div><div class="sup-actions">${action}<button type="button" data-dismiss="${esc(g.id)}">Hide</button></div></div>`);
    }
    for (const p of paused) items.push(`<div class="sup-item paused"><div><strong>${esc(sourceName(p.source))} paused until ${time(p.paused_until)}</strong><small>It blocked or rate-limited the agent ${p.failures} time(s) in a row. Other sources keep working.</small></div><div class="sup-actions"><button type="button" data-retry="${esc(p.source)}">Try again now</button></div></div>`);
    const chips = (s.overrides || []).map(o => `<span class="sup-chip">${esc(keyName[o.key] || o.key)}: ${show(o.value)}${o.previous !== null && o.previous !== undefined && o.previous !== o.value ? ` <small>(was ${show(o.previous)})</small>` : ''} <button type="button" data-revert="${esc(o.key)}" aria-label="Undo ${esc(keyName[o.key] || o.key)}">Undo</button></span>`).join('');
    $('supervisor').hidden = !(s.summary || items.length || chips);
    $('sup-summary').textContent = s.summary || 'The supervisor reviews each search and suggests adjustments here.';
    $('sup-method').textContent = s.reviewed_at ? `${s.method === 'ai' ? 'Reviewed by your local AI' : 'Rule-based review'} · ${new Date(s.reviewed_at * 1000).toLocaleString()}` : '';
    $('sup-items').innerHTML = items.join('') + (chips ? `<div class="sup-chips"><span>Active adjustments:</span>${chips}</div>` : '');
  }
  async function supAction(body, message) {
    try { await api('/api/supervisor', body); toast(message); await refresh(); } catch (e) { toast(e.message); }
  }
  $('supervisor').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.apply) supAction({action: 'apply', id: b.dataset.apply}, 'Adjustment applied. Undo it any time.');
    else if (b.dataset.dismiss) supAction({action: 'dismiss', id: b.dataset.dismiss}, 'Hidden for a week.');
    else if (b.dataset.retry) supAction({action: 'retry_source', source: b.dataset.retry}, 'This source will be tried on the next search.');
    else if (b.dataset.revert) supAction({action: 'revert', key: b.dataset.revert}, 'Back to your original setting.');
    else if ('aiOpen' in b.dataset) open('ai');
  });

  // ------------------------------------------------------------------ wiring
  $('wiz-next').onclick = next;
  $('wiz-back').onclick = () => go(Math.max(1, w.step - 1));
  $('ai-install').onclick = install; $('ai-skip').onclick = skip;
  $('wz-draft').onclick = draft;
  $('wz-add-story').onclick = () => { if (!w.draft) return; w.draft.cover_letter_stories.push({id: 'story' + Date.now(), body: '', keywords: []}); renderStories(); };
  $('profile-open').onclick = () => open('full');
  $('ai-open').onclick = () => open('ai');
  $('wizard').addEventListener('cancel', e => { if (data && data.setup_needed) { e.preventDefault(); toast('Finish setup so the agent knows what to search for.'); } });
  $('wiz-close').onclick = e => { if (data && data.setup_needed) { e.preventDefault(); toast('Finish setup so the agent knows what to search for.'); } };
  window.onAppData = d => {
    renderSupervisor(d);
    if (d.version) document.querySelector('.local-badge').textContent = 'LOCAL & PRIVATE · v' + d.version;
    if ($('wizard').open) { renderProgress(); updateNext(); }
    if (d.setup_needed && !w.autoOpened) { w.autoOpened = true; open('full'); }
  };
})();


// ---------------------------------------------------------------- saved form answers
function renderStandard(list) {
  const box = document.getElementById('standard-list'); box.innerHTML = '';
  for (const item of list || []) {
    const row = document.createElement('div'); row.className = 'answer-row';
    const q = document.createElement('label'); q.textContent = item.question.split(' (')[0];
    let input;
    if (item.key === 'salary') { input = document.createElement('input'); input.placeholder = '$120,000'; }
    else { input = document.createElement('select'); for (const v of ['', 'Yes', 'No']) { const o = document.createElement('option'); o.value = v; o.textContent = v || 'Choose…'; input.append(o); } }
    input.value = item.answer || '';
    if (!item.answer) row.classList.add('needs');
    input.onchange = () => api('/api/answers', {action: 'standard', key: item.key, answer: input.value})
      .then(r => { renderStandard(r.standard); toast('Saved. Every application form will use it.'); refresh(true); }).catch(e => toast(e.message));
    const spacer = document.createElement('span');
    row.append(q, input, spacer); box.append(row);
  }
}
function openAnswers() {
  return api('/api/answers', {}).then(r => { renderStandard(r.standard); renderAnswers(r.answers); document.getElementById('answers').showModal(); })
    .catch(e => toast(e.message));
}
function renderAnswers(list) {
  const box = document.getElementById('answers-list');
  box.innerHTML = list.length ? '' : '<p class="muted">Nothing yet. Answer the orange questions in the application window once; they appear here.</p>';
  for (const item of list) {
    const row = document.createElement('div'); row.className = 'answer-row';
    const q = document.createElement('label'); q.textContent = item.question;
    const input = document.createElement('input'); input.value = item.answer;
    input.onchange = () => api('/api/answers', {action: 'save', question: item.question, answer: input.value})
      .then(r => { renderAnswers(r.answers); toast('Answer saved.'); }).catch(e => toast(e.message));
    const del = document.createElement('button'); del.type = 'button'; del.textContent = 'Forget';
    del.onclick = () => api('/api/answers', {action: 'delete', question: item.question}).then(r => renderAnswers(r.answers)).catch(e => toast(e.message));
    row.append(q, input, del); box.append(row);
  }
}
document.getElementById('answers-open').onclick = openAnswers;


// ---------------------------------------------------------------- what applying still needs
let missingShown = false;
window.showMissing = ready => {
  const list = document.getElementById('missing-list'); list.innerHTML = '';
  for (const m of ready.missing || []) { const li = document.createElement('li'); li.textContent = m; list.append(li); }
  document.getElementById('missing-warnings').textContent = (ready.warnings || []).join('. ') + ((ready.warnings || []).length ? '.' : '');
  const dlg = document.getElementById('missing-dialog');
  const profileGaps = (ready.missing || []).some(m => !m.startsWith('Answer:'));
  dlg.dataset.profile = profileGaps ? '1' : '0';
  document.getElementById('missing-fix').textContent = profileGaps ? 'Open Profile & résumé' : 'Answer now';
  if (!dlg.open) dlg.showModal();
};
document.getElementById('missing-fix').onclick = () => {
  const missing = document.getElementById('missing-dialog').dataset.profile === '1';
  document.getElementById('missing-dialog').close();
  if (missing) document.getElementById('profile-open').click(); else openAnswers();
};
const previousHook = window.onAppData;
window.onAppData = d => {
  if (previousHook) previousHook(d);
  const ready = d.apply_ready;
  if (!missingShown && ready && !ready.ready && !d.setup_needed && !document.querySelector('dialog[open]')) { missingShown = true; window.showMissing(ready); }
};


// ---------------------------------------------------------------- remote / hybrid / on-site
(() => {
  const box = document.getElementById('mode-pills');
  const names = {remote: 'Remote', hybrid: 'Hybrid', onsite: 'On-site'};
  let current = null;
  const paint = modes => {
    current = modes;
    box.querySelectorAll('button').forEach(b => { const on = modes.includes(b.dataset.mode); b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
    const label = document.getElementById('metric-matches-label');
    if (label) label.textContent = modes.map(m => names[m].toLowerCase()).join(' + ') + ' matches to explore';
  };
  box.querySelectorAll('button').forEach(b => b.onclick = async () => {
    if (!current) return;
    const next = current.includes(b.dataset.mode) ? current.filter(m => m !== b.dataset.mode) : [...current, b.dataset.mode];
    if (!next.length) { toast('Keep at least one option.'); return; }
    try {
      const r = await api('/api/work-modes', {modes: next});
      paint(r.modes);
      const local = r.modes.filter(m => m !== 'remote');
      toast(`Looking for ${r.modes.map(m => names[m]).join(' + ')} jobs` + (local.length ? ` (${local.map(m => names[m].toLowerCase()).join(' and ')} near ${data.profile.location})` : '') + '. New matches appear after the next search, which starts now.');
      refresh(true);
    } catch (e) { toast(e.message); }
  });
  const hook = window.onAppData;
  window.onAppData = d => { if (hook) hook(d); if (d.profile && d.profile.work_modes) paint(d.profile.work_modes); };
})();


// ---------------------------------------------------------------- add a job by link
(() => {
  const form = document.getElementById('add-link'), input = document.getElementById('add-link-url');
  form.onsubmit = async e => {
    e.preventDefault();
    const button = form.querySelector('button');
    button.disabled = true; button.textContent = 'Reading…';
    try {
      const r = await api('/api/add-link', {url: input.value.trim()});
      input.value = '';
      toast(`Added “${r.title}” at ${r.company || 'the company'}.` + (r.scored ? '' : ' Your goblin is scoring it now.'));
      refresh(true);
      if (!r.scored) setTimeout(() => refresh(true), 8000);
    } catch (err) { toast(err.message); }
    finally { button.disabled = false; button.textContent = 'Add job'; }
  };
})();
