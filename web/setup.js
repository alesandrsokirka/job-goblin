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
    const tag = document.getElementById('mode-tag');
    if (tag) tag.textContent = modes.length === 1 && modes[0] === 'remote' ? '100% remote' : modes.map(m => names[m]).join(' · ');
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


// ---------------------------------------------------------------- add a job by link or text
(() => {
  const form = document.getElementById('add-link'), input = document.getElementById('add-link-url');
  const dlg = document.getElementById('add-job-dialog'), statusBox = document.getElementById('aj-status');
  const urlsEl = document.getElementById('aj-urls'), textEl = document.getElementById('aj-text');
  const titleEl = document.getElementById('aj-title'), companyEl = document.getElementById('aj-company'), locationEl = document.getElementById('aj-location');
  const submitBtn = document.getElementById('aj-submit');
  let pollTimer = null;

  function watchScoring(ids) {
    clearInterval(pollTimer);
    if (!ids || !ids.length) return;
    let tries = 0;
    pollTimer = setInterval(async () => {
      tries += 1;
      await refresh(true);
      const pending = ids.some(id => {
        const j = data && data.jobs && data.jobs.find(x => x.id === id);
        return !j || j.score == null;
      });
      if (!pending || tries >= 12) clearInterval(pollTimer);
    }, 2500);
  }

  function showStatus(msg, isError = false) {
    statusBox.textContent = msg || '';
    statusBox.hidden = !msg;
    statusBox.classList.toggle('err', !!isError);
  }

  function openAddJob({url = '', notice = '', isError = false, focusText = false} = {}) {
    if (url) urlsEl.value = url;
    showStatus(notice, isError);
    if (!dlg.open) dlg.showModal();
    (focusText ? textEl : urlsEl).focus();
  }

  document.getElementById('add-job-open').onclick = () => openAddJob({url: input.value.trim()});
  document.getElementById('add-job-paste').onclick = () => openAddJob({url: input.value.trim(), focusText: true});
  document.getElementById('aj-close').onclick = () => dlg.close();
  document.getElementById('aj-cancel').onclick = () => dlg.close();

  form.onsubmit = async e => {
    e.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true; button.textContent = 'Reading…';
    try {
      const r = await api('/api/add-job', {url: input.value.trim()});
      if (r.added && r.added.length) {
        const item = r.added[0];
        input.value = '';
        toast(`Added “${item.title}” at ${item.company || 'the company'}.` + (item.scored ? '' : ' AI is analyzing fit now.'));
        if (window.focusJob) await window.focusJob(item.id); else await refresh(true);
        if (!item.scored) watchScoring([item.id]);
      } else if (r.failed && r.failed.length) {
        const fail = r.failed[0];
        openAddJob({
          url: fail.url || input.value.trim(),
          notice: `${fail.error} Paste the job posting text below and your local AI will analyze and add it.`,
          isError: true,
          focusText: true,
        });
      }
    } catch (err) { toast(err.message); }
    finally { button.disabled = false; button.textContent = 'Add job'; }
  };

  submitBtn.onclick = async () => {
    submitBtn.disabled = true; submitBtn.textContent = 'Analyzing with AI…';
    showStatus('');
    try {
      const r = await api('/api/add-job', {
        urls: urlsEl.value,
        text: textEl.value,
        title: titleEl.value,
        company: companyEl.value,
        location: locationEl.value,
      });
      if (r.added && r.added.length) {
        if (window.focusJob) await window.focusJob(r.added[0].id); else await refresh(true);
        const unscored = r.added.filter(x => !x.scored).map(x => x.id);
        watchScoring(unscored);
      }
      if (!(r.failed && r.failed.length)) {
        const count = (r.added || []).length;
        urlsEl.value = ''; textEl.value = ''; titleEl.value = ''; companyEl.value = ''; locationEl.value = '';
        input.value = '';
        showStatus('');
        dlg.close();
        toast(count === 1
          ? `Added “${r.added[0].title}” — AI is scoring fit and preparing your note.`
          : `Added ${count} jobs — AI is scoring them now.`);
      } else {
        urlsEl.value = r.failed.map(f => f.url).join('\n');
        textEl.value = '';
        const msg = r.failed.map(f => `${f.url}: ${f.error}`).join(' | ') + ' Paste the job text below for any blocked link.';
        showStatus(msg, true);
        if (r.added && r.added.length) toast(`Added ${r.added.length} job(s); ${r.failed.length} need pasted text.`);
      }
    } catch (err) {
      showStatus(err.message, true);
      toast(err.message);
    } finally {
      submitBtn.disabled = false; submitBtn.textContent = 'Analyze with AI & add';
    }
  };
})();


// ---------------------------------------------------------------- project collection
(() => {
  const dialog = document.getElementById('projects'), list = document.getElementById('projects-list');
  let items = [];
  const draw = () => {
    list.innerHTML = items.map((x, i) => `<fieldset class="project-row" data-i="${i}">
      <div class="project-head"><input data-k="name" placeholder="Project name" maxlength="80" value="${esc(x.name || '')}" aria-label="Project name">
      <button type="button" class="text-button" data-remove="${i}" aria-label="Remove project">Remove</button></div>
      <input data-k="url" type="url" placeholder="https://github.com/… (link employers can open)" value="${esc(x.url || '')}" aria-label="Project link">
      <textarea data-k="highlights" rows="3" placeholder="What it does and what you achieved, one fact per line (numbers only if true)" aria-label="Project facts">${esc((x.highlights || []).join('\n'))}</textarea>
    </fieldset>`).join('') || '<p class="muted">No projects yet. Add one below.</p>';
    list.querySelectorAll('[data-remove]').forEach(b => b.onclick = () => { read(); items.splice(Number(b.dataset.remove), 1); draw(); });
  };
  const read = () => list.querySelectorAll('.project-row').forEach(row => {
    const x = items[row.dataset.i];
    x.name = row.querySelector('[data-k=name]').value.trim();
    x.url = row.querySelector('[data-k=url]').value.trim();
    x.highlights = row.querySelector('[data-k=highlights]').value.split('\n').map(s => s.trim()).filter(Boolean);
  });
  document.getElementById('projects-open').onclick = () => {
    items = JSON.parse(JSON.stringify((data && data.profile.projects) || []));
    draw(); dialog.showModal();
  };
  document.getElementById('project-add').onclick = () => { read(); items.push({name: '', url: '', highlights: []}); draw(); };
  document.getElementById('projects-form').onsubmit = async e => {
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault(); read();
    try {
      const r = await api('/api/projects', {projects: items});
      dialog.close();
      toast(`Saved ${r.projects.length} project(s). Notes will feature them; the AI re-picks the best one per job on the next search.`);
      refresh(true);
    } catch (err) { toast(err.message); }
  };
})();


// ---------------------------------------------------------------- after applying: stages, follow-ups, interview prep
(() => {
  const STAGES = [['', 'Waiting for a reply'], ['replied', 'They replied'], ['interview', 'Interview'], ['offer', 'Offer'], ['rejected', 'Not this time']];
  const days = t => Math.max(0, Math.floor((Date.now() / 1000 - t) / 86400));
  const prepHtml = prep => `<ol class="prep-list">${prep.map(q => `<li><strong>${esc(q.question)}</strong>${q.angle ? `<div class="prep-angle">Angle: ${esc(q.angle)}</div>` : ''}<details><summary>Your story to use</summary><p>${esc(q.story)}</p></details></li>`).join('')}</ol>`;

  function panel() {
    const j = current(), host = document.getElementById('detail');
    const head = host && host.querySelector('.detail-head');
    if (!j || j.status !== 'applied' || !head) return;
    const box = document.createElement('div');
    box.className = 'tracker';
    box.innerHTML = `<div class="tracker-row"><span class="tracker-label">Applied ${j.applied_at ? days(j.applied_at) + ' day(s) ago' : ''} · what happened?</span>
      <div class="stage-pills">${STAGES.map(([k, name]) => `<button type="button" data-stage="${k}" class="${(j.stage || '') === k ? 'on' : ''}">${name}</button>`).join('')}</div></div>
      ${j.follow_up_due ? `<div class="follow-up"><span>No reply for a week. A short, polite check-in often helps.</span><button type="button" id="fu-copy">Copy follow-up message</button><button type="button" id="fu-done">I followed up</button></div>` : ''}
      ${['interview', 'replied'].includes(j.stage) ? `<div class="prep"><div class="tracker-row"><span class="tracker-label">Interview prep</span><button type="button" id="prep-make">${j.prep ? 'Make new questions' : 'Prepare likely questions'}</button></div><div id="prep-body">${j.prep ? prepHtml(j.prep) : '<p class="muted">Your local AI lists likely questions for this job and matches each to one of your real project stories.</p>'}</div></div>` : ''}`;
    head.after(box);
    box.querySelectorAll('[data-stage]').forEach(b => b.onclick = async () => {
      try { await api('/api/track', {id: j.id, stage: b.dataset.stage}); j.stage = b.dataset.stage; toast('Updated: ' + b.textContent + '.'); await refresh(true); }
      catch (e) { toast(e.message); }
    });
    const copy = box.querySelector('#fu-copy'), done = box.querySelector('#fu-done'), make = box.querySelector('#prep-make');
    if (copy) copy.onclick = async () => {
      try { const r = await api('/api/track', {id: j.id, action: 'follow_up_text'}); await navigator.clipboard.writeText(r.text); toast('Follow-up message copied. Paste it into an email or LinkedIn message and send it yourself.'); }
      catch (e) { toast(e.message || 'Clipboard unavailable.'); }
    };
    if (done) done.onclick = async () => { try { await api('/api/track', {id: j.id, action: 'followed_up'}); toast('Noted. I will remind you again in a week if there is still no reply.'); await refresh(true); } catch (e) { toast(e.message); } };
    if (make) make.onclick = async () => {
      make.disabled = true; make.textContent = 'Thinking… (up to a minute)';
      try { const r = await api('/api/track', {id: j.id, action: 'prep'}); j.prep = r.prep; box.querySelector('#prep-body').innerHTML = prepHtml(r.prep); toast(r.by_ai ? 'Questions prepared by your local AI.' : 'Standard questions prepared (the local AI is off).'); }
      catch (e) { toast(e.message); }
      finally { make.disabled = false; make.textContent = 'Make new questions'; }
    };
  }

  function strip() {
    const old = document.getElementById('tracker-strip');
    if (old) old.remove();
    const list = document.getElementById('job-list'), t = data && data.tracker;
    if (!list || !t || view !== 'applied' || !t.applied) return;
    const el = document.createElement('div');
    el.id = 'tracker-strip'; el.className = 'tracker-strip';
    el.innerHTML = `<span><b>${t.applied}</b> applied</span><span><b>${t.this_week}</b> this week</span><span><b>${t.answered}</b> replies (${t.reply_rate}%)</span><span><b>${t.interviews}</b> interviews</span><span><b>${t.offers}</b> offers</span>${t.follow_ups ? `<span class="due"><b>${t.follow_ups}</b> to follow up</span>` : ''}`;
    list.before(el);
    list.querySelectorAll('[data-id]').forEach(card => {
      const j = data.jobs.find(x => x.id === card.dataset.id), slot = card.querySelector('.card-bottom span');
      if (j && slot) slot.textContent = j.follow_up_due ? '⏰ Follow up' : (STAGES.find(s => s[0] === (j.stage || '')) || STAGES[0])[1];
    });
  }

  const baseDetail = renderDetail, baseList = renderList;
  renderDetail = function () { baseDetail(); try { panel(); } catch (e) { console.error(e); } };
  renderList = function () { baseList(); try { strip(); } catch (e) { console.error(e); } };
  const hook = window.onAppData;
  window.onAppData = d => {
    if (hook) hook(d);
    const badge = document.getElementById('count-applied'), n = d.tracker && d.tracker.follow_ups;
    if (badge) { badge.classList.toggle('due', !!n); badge.title = n ? `${n} application(s) waiting a week without a reply` : ''; }
  };
})();
