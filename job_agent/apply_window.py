"""Application window: opens the employer's form, fills it, and notices submission.

The window is a separate browser window driven by Playwright (employer sites refuse
to load inside other pages). Filling happens in three layers:

1. plain rules for standard fields (name, email, phone, links, résumé, cover-letter PDF);
2. answers the person gave to the same question on earlier applications;
3. the local AI for everything else (yes/no, dropdowns, short questions), using only
   the profile, the résumé text and those earlier answers. It must leave a question
   empty when the facts don't answer it, picks only from the form's own options, and
   any number it writes must appear in the facts.

Rule-filled fields are outlined green, AI answers blue, questions left for the person
orange. It never presses Submit, never touches CAPTCHAs or consent boxes, and is not
used on LinkedIn or Indeed. When the employer's page confirms the application, the job
is marked as applied and the person's final answers are remembered for next time.
"""
import json
from pathlib import Path
import logging
import queue
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

log = logging.getLogger('apply')
ROOT = Path(__file__).resolve().parent.parent
PROFILE_DIR = ROOT / '.apply-profile'
BOARDS = ('linkedin.com', 'indeed.com')
NOT_HERE = BOARDS + ('remotive.com', 'himalayas.app', 'accounts.google.com', 'login.microsoftonline.com',
                     'appleid.apple.com', 'auth0.com', 'okta.com', 'lnkd.in')
# Questions only the person may answer: filled from their own earlier answers or left for them.
PERSONAL = re.compile(r'authori[sz]|sponsor|visa|citizen|resident|passport|nationality|clearance|criminal|convict|felon|disab|veteran|military|'
                      r'gender|\bsex\b|race|ethnic|hispanic|latin[oax]|pronoun|orientation|transgender|\bage\b|'
                      r'18 years|relocat|salary|compensation|pay expectation|notice period|start date|available to start|'
                      r'background check|drug|notetaker|record|consent|non-?compete|referr|employee of|worked (at|for) ', re.I)
DEMOGRAPHIC = re.compile(r'gender|race|ethnic|hispanic|latin[oax]|veteran|disab|orientation|transgender|pronoun', re.I)
DECLINE = re.compile(r"decline|don.?t wish|do not wish|prefer not|not to (say|answer|disclose)|choose not", re.I)
GENERIC = re.compile(r'^(type (your|a) (response|answer)|your answer|answer|select\.*|start typing\.*|\W*)$', re.I)
NEVER = re.compile(r'social security|\bssn\b|date of birth|birth ?date|password|bank|routing|credit card|'
                   r'signature|i (certify|agree|acknowledge|consent)|terms|privacy', re.I)
GREEN, BLUE, ORANGE = '#2e9b6f', '#3a6fd8', '#e08a1e'

COLLECT = r"""() => {
  const out = [], groups = {};
  const textOf = id => { const el = document.getElementById(id); return el ? el.innerText : ''; };
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  // The question an input belongs to: Lever cards, fieldsets, ARIA groups.
  const questionOf = el => {
    const q = el.closest('.application-question, fieldset, [role=radiogroup], [role=group]');
    if (!q) return '';
    const head = q.querySelector('.application-label, legend, [class*="question-label"], [class*="Label"]');
    if (head) return head.innerText;
    const by = q.getAttribute('aria-labelledby');
    return by ? by.split(/\s+/).map(textOf).join(' ') : '';
  };
  const labelFor = el => {
    let label = [...(el.labels || [])].map(l => l.innerText).join(' ');
    if (!label && el.getAttribute('aria-labelledby'))
      label = el.getAttribute('aria-labelledby').split(/\s+/).map(textOf).join(' ');
    if (!label) label = questionOf(el);
    if (!label) label = el.getAttribute('aria-label') || '';
    if (!label) { const box = el.closest('div, li'); const l = box && box.querySelector('label, legend'); if (l) label = l.innerText; }
    return clean(label);
  };
  const visible = el => { const s = getComputedStyle(el), b = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && b.width > 0 && !el.closest('[aria-hidden="true"]'); };
  document.querySelectorAll('input, textarea, select').forEach((el, i) => {
    const type = el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text').toLowerCase();
    if (['hidden','submit','button','checkbox','image','reset','search','password'].includes(type)) return;
    if (type !== 'file' && type !== 'radio' && !visible(el)) return;
    if (type === 'radio') {
      if (!el.name || !visible(el.closest('label') || el.parentElement || el)) return;
      const key = 'r:' + el.name;
      if (!groups[key]) {
        // No recognisable question text -> label '' -> never answered automatically.
        const question = clean(questionOf(el));
        groups[key] = {key, tag: 'radio', type: 'radio', id: '', name: el.name, options: [], combo: false,
          label: question.slice(0, 300), required: el.required || /\*|✱/.test(question), empty: true};
        out.push(groups[key]);
      }
      el.setAttribute('data-ja-radio', el.name);
      groups[key].options.push(clean((el.labels && el.labels[0] ? el.labels[0].innerText : el.value)));
      if (el.checked) groups[key].empty = false;
      return;
    }
    el.setAttribute('data-ja', String(i));
    const label = labelFor(el);
    const field = {key: String(i), tag: el.tagName.toLowerCase(), type, id: el.id || '', name: el.name || '',
      label: label.slice(0, 300),
      required: el.required || el.getAttribute('aria-required') === 'true' || /\*|✱/.test(label),
      combo: el.getAttribute('role') === 'combobox' || el.hasAttribute('aria-autocomplete'),
      options: type === 'select' ? [...el.options].filter(o => o.value).map(o => clean(o.text)).slice(0, 200) : [],
      empty: type === 'file' ? !(el.files && el.files.length) : type === 'select' ? !el.value : !el.value};
    if (field.combo) {
      const ctl = el.closest('[class*="control"]');
      const shown = ctl && ctl.querySelector('[class*="singleValue"], [class*="single-value"]');
      if (shown && clean(shown.innerText)) field.empty = false;
    }
    out.push(field);
  });
  return out;
}"""

READ = r"""(keys) => {
  const out = {};
  for (const key of keys) {
    if (key.startsWith('r:')) {
      const on = [...document.querySelectorAll(`[data-ja-radio="${CSS.escape(key.slice(2))}"]`)].find(e => e.checked);
      if (on) out[key] = (on.labels && on.labels[0] ? on.labels[0].innerText : on.value).trim();
      continue;
    }
    const el = document.querySelector(`[data-ja="${key}"]`);
    if (!el || el.type === 'file') continue;
    if (el.tagName === 'SELECT') { if (el.value) out[key] = el.options[el.selectedIndex].text.trim(); continue; }
    const combo = el.getAttribute('role') === 'combobox' || el.hasAttribute('aria-autocomplete');
    if (combo) {   // a picker's answer is the chosen option shown in its own control, never the search text
      const ctl = el.closest('[class*="control"]');
      const shown = ctl && ctl.querySelector('[class*="singleValue"], [class*="single-value"]');
      if (shown && shown.innerText.trim()) out[key] = shown.innerText.trim();
      continue;
    }
    out[key] = (el.value || '').trim();
  }
  return out;
}"""

MARK = r"""([marks, message]) => {
  for (const [key, color] of marks) {
    const els = key.startsWith('r:') ? [...document.querySelectorAll(`[data-ja-radio="${CSS.escape(key.slice(2))}"]`)]
      .map(e => e.closest('fieldset, [role=radiogroup], li, div')).slice(0, 1) : [document.querySelector(`[data-ja="${key}"]`)];
    for (const el of els) if (el && el.type !== 'file') { el.style.outline = `2px solid ${color}`; el.style.outlineOffset = '1px'; }
  }
  let bar = document.getElementById('job-agent-bar');
  if (!bar) { bar = document.createElement('div'); bar.id = 'job-agent-bar'; document.documentElement.appendChild(bar); }
  bar.style.cssText = 'position:fixed;z-index:2147483647;left:50%;bottom:16px;transform:translateX(-50%);max-width:760px;' +
    'background:#123b36;color:#fff;font:14px/1.45 system-ui,sans-serif;padding:10px 16px;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.25);cursor:pointer';
  bar.title = 'Click to hide';
  bar.onclick = () => bar.remove();
  bar.textContent = message;
}"""

LISTBOX = r"""(key) => {
  const el = document.querySelector(`[data-ja="${key}"]`);
  const id = el && (el.getAttribute('aria-controls') || el.getAttribute('aria-owns'));
  const box = id && document.getElementById(id);
  return box ? [...box.querySelectorAll('[role=option]')].map(o => o.innerText.replace(/\s+/g, ' ').trim()).filter(Boolean).slice(0, 250) : [];
}"""

# Runs in every page of the window: notes when the person presses the form's submit button.
SUBMIT_HOOK = r"""(() => {
  const SUBMIT = /submit|send application|apply( now)?$|complete application|finish/i;
  const note = () => { try { sessionStorage.setItem('jaSubmitAt', String(Date.now())); } catch (e) {} };
  document.addEventListener('submit', note, true);
  document.addEventListener('click', e => {
    const b = e.target.closest && e.target.closest('button, input[type=submit], [role=button]');
    if (b && (b.type === 'submit' || SUBMIT.test((b.innerText || b.value || '').trim()))) note();
  }, true);
})();"""

PROBE = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const errors = [...document.querySelectorAll('[role=alert], [aria-invalid="true"], .error, [class*="error"], [class*="Error"]')]
    .filter(e => shown(e) && (e.getAttribute('aria-invalid') === 'true' || (e.innerText || '').trim().length > 2)).length;
  let at = 0; try { at = Number(sessionStorage.getItem('jaSubmitAt') || 0); } catch (e) {}
  return {url: location.href, text: (document.body ? document.body.innerText : '').slice(0, 4000),
    form: !!document.querySelector('input[type=email], input[type=file], textarea'), submitAt: at, errors};
}"""

# Background requests that are not the application itself (uploads, résumé parsing, analytics, CAPTCHA).
NOT_SUBMIT = re.compile(r'upload|parse|autofill|analytics|track|telemetry|log|sentry|segment|captcha|recaptcha|'
                        r'hcaptcha|cdn|fonts|pixel|beacon|collect|metrics|datadog|hotjar|google', re.I)


def submit_request(url, method, status):
    """A successful POST that looks like the form being sent."""
    return method == 'POST' and 200 <= status < 400 and not NOT_SUBMIT.search(url or '')


def sent_by_button(state, posted_at, now):
    """The person pressed Submit, the site accepted a POST afterwards, and the form shows no errors."""
    clicked = (state.get('submitAt') or 0) / 1000
    return bool(clicked and posted_at and posted_at >= clicked - 0.5 and now - posted_at >= 2.5
                and not state.get('errors'))

DONE_URL = re.compile(r'(confirmation|thank[-_ ]?you|/thanks|submitted|application[-_]?received|/success)', re.I)
DONE_TEXT = re.compile(
    r"thank(s| you),? for (applying|your application|submitting)|"
    r"application (has been|was) (successfully )?(submitted|received|sent)|"
    r"we('ve| have) (successfully )?received your application|successfully submitted|"
    r"your application is (in|complete|on its way)", re.I)


def form_url(url):
    """Go straight to the application form on boards that keep it on a separate page."""
    parts = urlsplit(url)
    path = parts.path.rstrip('/')
    if parts.netloc == 'jobs.lever.co' and path.count('/') == 2:
        return url.split('?')[0].rstrip('/') + '/apply'
    if parts.netloc == 'jobs.ashbyhq.com' and path.count('/') == 2:
        return url.split('?')[0].rstrip('/') + '/application'
    return url


def _https_host(url):
    parts = urlsplit(url or '')
    if parts.scheme != 'https' or parts.username is not None or parts.password is not None:
        return ''
    return (parts.hostname or '').lower().rstrip('.')


def board_url(url):
    host = _https_host(url)
    return any(host == d or host.endswith('.' + d) for d in BOARDS)


def supported(url):
    host = _https_host(url)
    return bool(host) and not any(host == d or host.endswith('.' + d) for d in NOT_HERE)


def handoff_target(url):
    if not supported(url):
        return False
    host = _https_host(url)
    return ('.' in host and not host.endswith(('.local', '.localhost', '.internal'))
            and not re.fullmatch(r'[0-9.]+', host)
            and not re.search(r'(^|[./_-])(login|signin|sign-in|oauth2?|sso|auth)([./_-]|$)',
                              host + urlsplit(url).path, re.I))


def question_key(label):
    """Normalised question text, used to remember answers across employers."""
    return re.sub(r'[^a-z0-9]+', ' ', re.sub(r'[*✱]', '', str(label or '').lower())).strip()[:200]


US_STATES = {
    'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas', 'CA': 'California', 'CO': 'Colorado',
    'CT': 'Connecticut', 'DE': 'Delaware', 'DC': 'District of Columbia', 'FL': 'Florida', 'GA': 'Georgia',
    'HI': 'Hawaii', 'ID': 'Idaho', 'IL': 'Illinois', 'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas',
    'KY': 'Kentucky', 'LA': 'Louisiana', 'ME': 'Maine', 'MD': 'Maryland', 'MA': 'Massachusetts', 'MI': 'Michigan',
    'MN': 'Minnesota', 'MS': 'Mississippi', 'MO': 'Missouri', 'MT': 'Montana', 'NE': 'Nebraska', 'NV': 'Nevada',
    'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico', 'NY': 'New York', 'NC': 'North Carolina',
    'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma', 'OR': 'Oregon', 'PA': 'Pennsylvania', 'RI': 'Rhode Island',
    'SC': 'South Carolina', 'SD': 'South Dakota', 'TN': 'Tennessee', 'TX': 'Texas', 'UT': 'Utah', 'VT': 'Vermont',
    'VA': 'Virginia', 'WA': 'Washington', 'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming'}
LOCATION_QUESTION = re.compile(r'location|\bcity\b|\bstate\b|where (are|do) you (located|based|live|reside)|reside', re.I)


def location_option(location, options):
    """Pick the list entry for "City, ST": the city itself, else the state's full name."""
    parts = [p.strip() for p in str(location or '').split(',') if p.strip()]
    if not parts or not options:
        return None
    city = parts[0].lower()
    state = US_STATES.get(parts[-1].upper()[:2]) if len(parts) > 1 else None
    by_city = [o for o in options if o.lower().split(',')[0].strip() == city]
    if by_city:
        return by_city[0]
    if state:
        return next((o for o in options if o.strip().lower() == state.lower()), None)
    return None


def _names(profile):
    full = str(profile.get('name') or '').strip()
    parts = full.split()
    return full, (parts[0] if parts else ''), (' '.join(parts[1:]) if len(parts) > 1 else '')


def answer(field, profile, note, files):
    """Rule-based value for a standard field, or None."""
    text = f"{field.get('label', '')} {field.get('id', '')} {field.get('name', '')}".lower().replace('_', ' ')
    kind = field.get('type')
    if kind == 'file':
        if re.search(r'cover', text):
            return files.get('letter')
        if re.search(r'resume|résumé|\bcv\b', text):
            return files.get('resume')
        return None
    if field.get('options') and LOCATION_QUESTION.search(field.get('label') or '') and \
            not re.search(r'country|relocat', field.get('label') or '', re.I):
        return location_option(profile.get('location'), field['options'])
    if field.get('combo') and re.search(r'location|city', text) and not re.search(r'work(ing)? location', text):
        return str(profile.get('location') or '').strip() or None
    if field.get('combo') or kind in ('select', 'radio'):
        return None   # choices go through remembered answers or the AI
    for pattern, value in (profile.get('application_answers') or {}).items():
        try:
            if re.search(str(pattern), field.get('label') or '', re.I) and str(value).strip():
                return str(value)
        except re.error:
            continue
    if field.get('tag') == 'textarea':
        return note if re.search(r'cover letter|additional information|\bcomments\b', text) else None
    full, first, last = _names(profile)
    jobs = profile.get('experience') or [{}]
    if re.search(r'pronunc|phonetic', text):
        return None
    rules = [
        (r'preferred (first )?name', profile.get('preferred_name')),
        (r'first name|given name', first),
        (r'last name|family name|surname', last),
        (r'full name|^name\b|legal name|systemfield name', full),
        (r'e-?mail', profile.get('email')),
        (r'phone|mobile', profile.get('phone')),
        (r'linkedin', profile.get('linkedin')),
        (r'github', profile.get('github')),
        (r'portfolio|personal (web)?site|website', profile.get('website')),
        (r'current (company|employer)|\borg\b', jobs[0].get('company')),
        (r'current (job )?title', jobs[0].get('title')),
        (r'^(current )?location|location \(city\)|^city|where are you (located|based)', profile.get('location')),
    ]
    for pattern, value in rules:
        if re.search(pattern, text):
            return (str(value).strip() or None) if value else None
    return None


STANDARD = (
    # (key, pattern) checked in order; a question about needing sponsorship is not an authorization question.
    ('needs_sponsorship', re.compile(r'(require|need|will you|now or in the future).{0,80}sponsor|sponsorship', re.I)),
    ('work_authorized', re.compile(r'authori[sz]ed to work|legally (authori[sz]ed|eligible|able) to work|eligib\w* to work|'
                                   r'right to work|work authori[sz]ation', re.I)),
    ('salary', re.compile(r'salary|compensation|pay expectation|desired pay|expected pay', re.I)),
)


def standard_answer(label, standard):
    """The person's saved answer to a common question (work authorization, sponsorship, salary)."""
    for key, pattern in STANDARD:
        if pattern.search(label or ''):
            value = str((standard or {}).get(key) or '').strip()
            return value or None
    return None


def match_option(value, options):
    """The form option the value names (exact, then unique prefix/containment), or None."""
    want = str(value or '').strip().lower()
    if not want or not options:
        return None
    for option in options:
        if option.strip().lower() == want:
            return option
    close = [o for o in options if o.strip().lower().startswith(want) or want in o.strip().lower()]
    return close[0] if len(close) == 1 else None


def plan(fields, profile, note, files, remembered=None):
    """Rule and memory fills: ([(key, value, field, source)], [fields still open])."""
    remembered = remembered or {}
    standard = profile.get('standard_answers') or {}
    fill, open_fields = [], []
    for field in fields:
        if not field.get('empty') or NEVER.search(field.get('label') or ''):
            continue
        label = field.get('label') or ''
        value, source = answer(field, profile, note, files), 'rule'
        if not value and field.get('type') != 'file' and standard_answer(label, standard):
            value, source = standard_answer(label, standard), 'memory'
            if field.get('options'):
                value = match_option(value, field['options'])
        if not value and DEMOGRAPHIC.search(label) and field.get('options'):
            value = next((o for o in field['options'] if DECLINE.search(o)), None)   # voluntary: decline
        if not value and field.get('type') != 'file':
            value, source = remembered.get(question_key(field.get('label'))), 'memory'
            if value and field.get('options'):
                value = match_option(value, field['options'])
        if value:
            fill.append((field['key'], value, field, source))
        elif field.get('type') != 'file' and label and not GENERIC.match(label):
            # Personal questions are never sent to the AI: they stay open for the person.
            open_fields.append({**field, 'personal': bool(PERSONAL.search(label))})
    return fill, open_fields


def _numbers(text):
    return set(re.findall(r'\d+(?:[.,]\d+)?', str(text or '')))


STOP = set('''a an the and or but of to in on at for with by from as is are was were be been being have has had
do does did i me my we our you your it its this that these those so such than then there here which who whom what
when where why how all any each more most other some no not only own same too very can will just should would could
also into over under about after before between through during while because if up down out off again further
once both few many much per via using used use like well work working worked team teams role company'''.split())


def _words(text):
    return {w for w in re.findall(r"[a-z][a-z0-9+#.-]{2,}", str(text).lower()) if w.strip('.-') not in STOP}


def grounded_enough(value, facts, share=0.6):
    """Most content words of an answer must already appear in the facts (no invented tools or claims)."""
    words = _words(value)
    if not words:
        return True
    known = _words(facts)
    return len([w for w in words if w.strip('.-') in known or w in known]) / len(words) >= share


def ai_answers(brain, fields, facts, job):
    """Ask the local model to answer open questions from the facts only; validated."""
    fields = [f for f in fields if not f.get('personal')]
    if not brain or not getattr(brain, 'online', False) or not fields:
        return {}
    questions = [{'key': f['key'], 'question': f['label'], 'kind': f['type'] if not f.get('combo') else 'dropdown',
                  'required': bool(f.get('required')), **({'options': f['options'][:60]} if f.get('options') else {})}
                 for f in fields[:30]]
    prompt = (
        "You are filling a job application form for the candidate described in FACTS. Answer each "
        "QUESTION using only FACTS. Rules:\n"
        "- If FACTS do not clearly answer a question, use null. Never guess work authorization, "
        "visa/sponsorship, salary, start date, criminal history, disability, veteran status, gender, "
        "race or other personal facts.\n"
        "- For voluntary demographic/self-identification questions with an option like "
        "'Decline to self identify' or 'I don't wish to answer', choose that option.\n"
        "- When 'options' are given, the answer must be copied exactly from them.\n"
        "- Short text fields: a short factual value. Textareas: 2-4 sentences in first person "
        "built only from wording in FACTS; never mention a tool, employer, number, habit or "
        "result that FACTS don't state. If FACTS can't support an answer, use null.\n"
        "- 'How did you hear about us': use the JOB source.\n"
        'Reply ONLY with JSON: {"answers": [{"key": "...", "value": "... or null"}]}\n\n'
        "FACTS:\n" + facts[:9000] + "\n\nJOB: " + json.dumps(job, ensure_ascii=False) +
        "\n\nQUESTIONS:\n" + json.dumps(questions, ensure_ascii=False))
    try:
        reply = brain.generate_json(prompt, max_tokens=1800)
    except Exception as exc:
        log.warning('AI form answers failed: %s', exc)
        return {}
    by_key = {f['key']: f for f in fields}
    allowed_numbers = _numbers(facts) | _numbers(json.dumps(job))
    out = {}
    for item in (reply.get('answers') if isinstance(reply, dict) else None) or []:
        if not isinstance(item, dict) or item.get('key') not in by_key:
            continue
        field, value = by_key[item['key']], item.get('value')
        if value is None or isinstance(value, (dict, list)):
            continue
        value = str(value).strip()
        if not value or value.lower() in ('null', 'none', 'n/a', 'unknown'):
            continue
        if field.get('options'):
            value = match_option(value, field['options'])
            if not value:
                continue
        elif len(value) > (1500 if field['type'] == 'textarea' else 200) or not _numbers(value) <= allowed_numbers:
            continue   # too long, or a number that isn't in the facts
        elif not grounded_enough(value, facts + ' ' + json.dumps(job)):
            continue   # mentions tools, places or claims that aren't in the facts
        out[field['key']] = value
    return out


def submitted(start_url, url, text, form_present):
    if url and url.split('#')[0] != start_url.split('#')[0] and DONE_URL.search(urlsplit(url).path + '?' + urlsplit(url).query):
        return True
    return bool(DONE_TEXT.search(text or '')) and not form_present


def bring_to_front(title):
    """Raise the application window above the app (Windows keeps background windows behind)."""
    try:
        import sys
        if sys.platform == 'darwin':
            import subprocess
            subprocess.run(['osascript', '-e', 'tell application "Google Chrome for Testing" to activate'],
                           timeout=5, capture_output=True)
            return
        if sys.platform != 'win32':
            return
        import ctypes
        import ctypes.wintypes as wt
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def visit(hwnd, _):
            size = user32.GetWindowTextLengthW(hwnd)
            text = ctypes.create_unicode_buffer(size + 1)
            user32.GetWindowTextW(hwnd, text, size + 1)
            if user32.IsWindowVisible(hwnd) and text.value.endswith('Chrome for Testing') and \
                    (not title or text.value.startswith(title[:40])):
                found.append(hwnd)
            return True
        for _ in range(10):
            user32.EnumWindows(visit, 0)
            if found:
                break
            time.sleep(0.3)
        if not found:
            return
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)                       # SW_RESTORE
        user32.keybd_event(0x12, 0, 0, 0)                # a key press lets this process change the foreground
        user32.keybd_event(0x12, 0, 2, 0)
        user32.SetForegroundWindow(hwnd)
    except Exception as exc:
        log.debug('bring to front: %s', exc)


class ApplyWindow:
    """One browser window for applications, driven from a single worker thread.

    hooks: on_submitted(job_id, answers), remembered() -> {question_key: answer},
    make_brain() -> Brain or None, facts(item) -> str.
    """

    def __init__(self, on_submitted, remembered=None, make_brain=None, facts=None, save_answers=None):
        self.on_submitted = on_submitted
        self.save_answers = save_answers or (lambda answers: None)
        self.remembered = remembered or (lambda: {})
        self.make_brain = make_brain or (lambda: None)
        self.facts = facts or (lambda item: '')
        self.commands = queue.Queue()
        self.thread = None
        self.status = {}
        self.lock = threading.Lock()
        self.headless = False   # tests only
        self.profile_dir = PROFILE_DIR

    def open(self, job_id, url, profile, note, files, job=None, approved_host=None):
        with self.lock:
            self.status[job_id] = {'state': 'opening', 'at': time.time()}
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
        self.commands.put(('open', {'job_id': job_id, 'url': form_url(url), 'profile': profile, 'job': job or {},
                                     'bridge': board_url(url) or bool(approved_host), 'approved': approved_host,
                                     'note': note, 'files': {k: v for k, v in files.items() if v}}))

    def refill(self, job_id):
        with self.lock:
            current = self.status.get(job_id, {})
            if current.get('state') != 'open':
                raise ValueError('Open the employer form before filling another step.')
        self.commands.put(('refill', job_id))

    def approve(self, job_id, ticket):
        with self.lock:
            current = self.status.get(job_id, {})
            if not ticket or current.get('ticket') != ticket or current.get('state') != 'confirm':
                raise ValueError('This form has changed. Check the current employer page.')
            current.update(state='connecting', at=time.time())
        self.commands.put(('approve', (job_id, ticket)))

    def _follow(self, page, item, tracked):
        # A person navigates the board. Only hand off a child tab from this application.
        if tracked.get(page) is not item:
            return
        def popup(child):
            if tracked.get(page) is item and item.get('bridge'):
                tracked.pop(page)
                tracked[child] = item
                item.pop('candidate', None)
                item.update(filled_url=None, tries=0, labels={}, seen={})
                self._follow(child, item, tracked)
        page.on('popup', popup)

    def _offer(self, page, item):
        url = page.url
        if item.get('candidate') == url:
            return
        item.update(candidate=url, ticket=None)
        if not handoff_target(url):
            self._set(item['job_id'], state='board', ticket=None, host=None)
            return
        item['ticket'] = secrets.token_urlsafe(18)
        self._set(item['job_id'], state='confirm', host=urlsplit(url).netloc,
                  ticket=item['ticket'])

    def _approve_page(self, tracked, job_id, ticket):
        for page, item in list(tracked.items()):
            if item['job_id'] != job_id or item.get('ticket') != ticket:
                continue
            if page.is_closed() or page.url != item.get('candidate') or not handoff_target(page.url):
                item.pop('candidate', None)
                return
            item.update(approved=urlsplit(page.url).netloc, start=page.url, ticket=None,
                        filled_url=None, tries=0, labels={}, seen={}, posted_at=None, submit_at=None)
            self._set(job_id, state='open', ticket=None)
            page.bring_to_front()
            if not self.headless:
                bring_to_front(page.title())
            return

    def close(self):
        if self.thread and self.thread.is_alive():
            self.commands.put(('stop', None))

    def snapshot(self):
        with self.lock:
            return {k: dict(v) for k, v in self.status.items() if time.time() - v['at'] < 6 * 3600}

    def _set(self, job_id, **values):
        with self.lock:
            self.status[job_id] = {**self.status.get(job_id, {}), **values, 'at': time.time()}

    # ---------------------------------------------------------- worker thread
    def _run(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self._fail_all('Playwright is not installed')
            return
        playwright, context, tracked = None, None, {}
        try:
            playwright = sync_playwright().start()
            while True:
                try:
                    command, item = self.commands.get(timeout=1.0)
                except queue.Empty:
                    command, item = None, None
                if command == 'stop':
                    break
                if context is not None and context.pages:
                    try:
                        context.pages[0].wait_for_timeout(30)  # dispatch navigation and popup events
                    except Exception:
                        pass
                if context is not None and not context.pages:
                    # The person closed the whole window.
                    for old in tracked.values():
                        self.save_answers(self._answers(old))
                        if self.status.get(old['job_id'], {}).get('state') != 'submitted':
                            self._set(old['job_id'], state='closed')
                    try:
                        context.close()
                    except Exception:
                        pass
                    context, tracked = None, {}
                if command == 'approve':
                    self._approve_page(tracked, *item)
                if command == 'refill':
                    for tab, prior in list(tracked.items()):
                        if prior['job_id'] == item and not tab.is_closed() and supported(tab.url):
                            prior.update(filled_url=None, tries=0, labels={}, seen={}, refill=True)
                            tab.bring_to_front()
                if command == 'open':
                    try:
                        for prior, old in list(tracked.items()):
                            if old['job_id'] == item['job_id']:
                                tracked.pop(prior)
                        if context is None:
                            self.profile_dir.mkdir(exist_ok=True)
                            context = playwright.chromium.launch_persistent_context(
                                str(self.profile_dir), headless=self.headless, no_viewport=True,
                                args=['--window-size=1250,920', '--window-position=60,40'])
                            context.set_default_timeout(15000)
                        blank = [p for p in context.pages if p not in tracked and p.url in ('about:blank', '')]
                        page = blank[0] if blank else context.new_page()
                        if not item['bridge']:
                            page.add_init_script(SUBMIT_HOOK)
                        page.goto(item['url'], wait_until='domcontentloaded', timeout=45000)
                        page.bring_to_front()
                        if not self.headless and not item['bridge']:
                            bring_to_front(page.title())
                        item.update(start=page.url, filled_url=None, tries=0, labels={}, seen={})
                        tracked[page] = item
                        if item['bridge']:
                            self._follow(page, item, tracked)
                        else:
                            page.on('response', lambda r, item=item: self._response(item, r))
                        self._set(item['job_id'], state='board' if item['bridge'] and not item.get('approved') else 'open')
                    except Exception as exc:
                        log.warning('Application window could not open %s: %s', item['url'], exc)
                        self._set(item['job_id'], state='error', error=str(exc)[:200])
                for page, item in list(tracked.items()):
                    if page.is_closed():
                        tracked.pop(page)
                        # Closed right after pressing Submit: still counts once the site accepted it.
                        if sent_by_button({'submitAt': item.get('submit_at'), 'errors': item.get('errors')},
                                          item.get('posted_at'), time.time() + 3):
                            self._set(item['job_id'], state='submitted')
                            self.on_submitted(item['job_id'], self._answers(item))
                            continue
                        self.save_answers(self._answers(item))   # remembered even without submitting
                        if self.status.get(item['job_id'], {}).get('state') != 'submitted':
                            self._set(item['job_id'], state='closed')
                        continue
                    try:
                        self._watch(page, item, tracked)
                    except Exception as exc:   # navigation in progress, page busy, etc.
                        log.debug('watch: %s', exc)
        except Exception as exc:
            log.warning('Application window stopped: %s', exc)
            self._fail_all(str(exc)[:200])
        finally:
            try:
                if context:
                    context.close()
            except Exception:
                pass
            try:
                if playwright:
                    playwright.stop()
            except Exception:
                pass

    @staticmethod
    def _response(item, response):
        try:
            if submit_request(response.url, response.request.method, response.status):
                item['posted_at'] = time.time()
        except Exception:
            pass

    def _watch(self, page, item, tracked):
        if item.get('bridge'):
            if (not item.get('approved') or urlsplit(page.url).netloc != item['approved']
                    or not handoff_target(page.url)):
                item.pop('approved', None)
                self._offer(page, item)
                return
        if not supported(page.url):
            return
        state = page.evaluate(PROBE)
        if item.get('bridge') and (not handoff_target(state['url']) or
                                   urlsplit(state['url']).netloc != item['approved']):
            return
        item['submit_at'], item['errors'] = state.get('submitAt'), state.get('errors')
        if submitted(item['start'], state['url'], state['text'], state['form']) or \
                (not item.get('bridge') and sent_by_button(state, item.get('posted_at'), time.time())):
            tracked.pop(page)
            answers = self._answers(item)
            self._set(item['job_id'], state='submitted')
            self.on_submitted(item['job_id'], answers)
            page.evaluate(MARK, [[], 'Job Goblin: the employer confirmed your application. Marked as applied.'])
            return
        if item['labels']:
            # Remember the person's answers as they go, so closing the window loses nothing.
            before = dict(item['seen'])
            item['seen'].update({k: v for k, v in page.evaluate(READ, list(item['labels'])).items() if v})
            if item['seen'] != before:
                self.save_answers(self._answers(item))
        # Fill once per page address, after the form has rendered (a few tries for slow pages).
        retry = item.pop('refill', False)
        if (state['form'] or retry) and item['filled_url'] != state['url'] and item['tries'] < 6:
            item['tries'] += 1
            page.wait_for_timeout(800)
            if page.url == state['url'] and tracked.get(page) is item:
                self._fill(page, item, state['url'])

    @staticmethod
    def _answers(item):
        """The person's final answers to the questions they (or the AI) handled."""
        return {question_key(item['labels'][k]): v for k, v in item['seen'].items()
                if v and k in item['labels'] and len(v) <= 1500}

    def _fill(self, page, item, url):
        self._set(item['job_id'], state='filling')
        fields = page.evaluate(COLLECT)
        for field in fields:   # dropdown pickers only show their options when opened
            if field.get('combo') and field.get('empty') and not NEVER.search(field.get('label') or ''):
                field['options'] = self._combo_options(page, field['key'])
        fill, open_fields = plan(fields, item['profile'], item['note'], item['files'], self.remembered())
        ai = {}
        if open_fields:
            brain = self.make_brain()
            if brain and getattr(brain, 'online', False):
                page.evaluate(MARK, [[], 'Job Goblin: your local AI is answering the remaining questions…'])
                ai = ai_answers(brain, open_fields, self.facts(item), item['job'])
        by_key = {f['key']: f for f in open_fields}
        fill += [(key, value, by_key[key], 'ai') for key, value in ai.items()]
        marks, counts = [], {'rule': 0, 'memory': 0, 'ai': 0}
        for key, value, field, source in fill:
            if page.url != url:
                return
            if self._put(page, key, value, field):
                marks.append([key, BLUE if source == 'ai' else GREEN])
                counts[source] += 1
        # Leave no picker open: an open list swallows the first click on Submit.
        try:
            page.keyboard.press('Escape')
            page.evaluate("() => { const a = document.activeElement; if (a && a !== document.body) a.blur(); }")
        except Exception:
            pass
        missing = [f['key'] for f in open_fields if f['key'] not in ai and f.get('required')]
        marks += [[key, ORANGE] for key in missing]
        # Watch the questions that weren't standard profile fields, to remember the answers.
        item['labels'].update({f['key']: f['label'] for f in open_fields})
        item['labels'].update({key: field['label'] for key, _, field, source in fill if source != 'rule' and field.get('label')})
        if not fields:
            self._set(item['job_id'], state='open', filled=0, ai=0, missing=0)
            return
        item['filled_url'] = url
        parts = [f"Job Goblin filled {counts['rule'] + counts['memory']} field(s) from your profile"]
        if counts['memory']:
            parts[0] += f" ({counts['memory']} from your earlier answers)"
        if counts['ai']:
            parts.append(f"your local AI answered {counts['ai']} question(s) (blue): check them")
        if missing:
            parts.append(f"{len(missing)} question(s) need your answer (orange); answer once and I'll remember it next time")
        message = '; '.join(parts) + '. Then press Submit yourself; it is marked applied once the employer confirms.'
        page.evaluate(MARK, [marks, message])
        self._set(item['job_id'], state='open', filled=counts['rule'] + counts['memory'], ai=counts['ai'],
                  missing=len(missing))

    @staticmethod
    def _combo_options(page, key):
        try:
            target = page.locator(f'[data-ja="{key}"]')
            target.click()
            page.wait_for_timeout(400)
            options = page.evaluate(LISTBOX, key)
            page.keyboard.press('Escape')
            return options
        except Exception:
            return []

    @staticmethod
    def _put(page, key, value, field):
        try:
            if field['type'] == 'radio':
                name = key[2:]
                radios = page.locator(f'[data-ja-radio="{name}"]').all()
                if any(r.is_checked() for r in radios):
                    return False
                for radio in radios:
                    label = radio.evaluate("e => (e.labels && e.labels[0] ? e.labels[0].innerText : e.value).trim()")
                    if label.strip().lower() == value.strip().lower():
                        radio.check()
                        return True
                return False
            target = page.locator(f'[data-ja="{key}"]')
            # A person may have answered while the model was preparing its draft.
            if target.evaluate("el => el.type === 'file' ? !!el.files.length : !!el.value"):
                return False
            if field['type'] == 'file':
                target.set_input_files(value)
            elif field['type'] == 'select':
                target.select_option(label=value)
            elif field.get('combo'):
                # Open the picker and choose from its own list; type to search only when needed.
                target.click()
                options = []
                for _ in range(6):
                    page.wait_for_timeout(300)
                    options = page.evaluate(LISTBOX, key)
                    if options:
                        break
                choice = match_option(value, options) or location_option(value, options)
                typed = value.split(',')[0].strip()
                if not choice:   # long lists (cities) load as you type
                    target.fill(typed)
                    for _ in range(6):
                        page.wait_for_timeout(400)
                        options = page.evaluate(LISTBOX, key)
                        if options:
                            break
                    choice = match_option(value, options) or location_option(value, options) or next(
                        (o for o in options if o.lower().startswith(typed.lower())), None)
                if not choice:
                    target.fill('')
                    page.keyboard.press('Escape')
                    return False
                listbox = target.get_attribute('aria-controls') or target.get_attribute('aria-owns')
                page.locator(f'[id="{listbox}"] [role=option]').filter(has_text=choice).first.click()
            else:
                target.fill(value)
            return True
        except Exception as exc:
            log.debug('fill %s: %s', key, exc)
            return False

    def _fail_all(self, error):
        with self.lock:
            for job_id, value in self.status.items():
                if value.get('state') in ('opening', 'open', 'filling', 'board', 'confirm', 'connecting'):
                    self.status[job_id] = {**value, 'state': 'error', 'error': error, 'at': time.time()}
