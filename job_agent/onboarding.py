"""First-run setup: turn a person's details and resume into profile.yaml.

The local model may organize the resume, but every fact that ends up in a
cover-note story or highlight must already be present in the resume text.
Ungrounded lines are dropped, and the person reviews everything before saving.
"""
import io
import logging
import re
import zipfile
from html import unescape

log = logging.getLogger('onboarding')

MAX_RESUME_BYTES = 8 * 1024 * 1024
MAX_RESUME_CHARS = 20000
PRONOUNS = {'he': 'his', 'she': 'her', 'they': 'their'}
COMMON_SKILLS = [
    'Python', 'SQL', 'Excel', 'Power BI', 'Tableau', 'Looker', 'R', 'Java', 'JavaScript', 'TypeScript',
    'C#', 'C++', 'Go', 'PostgreSQL', 'MySQL', 'SQL Server', 'Oracle', 'MongoDB', 'Snowflake', 'BigQuery',
    'Redshift', 'Databricks', 'Spark', 'Airflow', 'dbt', 'Kafka', 'AWS', 'Azure', 'GCP', 'Docker',
    'Kubernetes', 'Terraform', 'Git', 'Linux', 'ETL', 'Machine Learning', 'Pandas', 'React', 'Node.js',
    'Salesforce', 'SAP', 'Jira', 'Agile', 'Scrum', 'Project Management', 'Customer Service', 'Sales',
    'Marketing', 'Accounting', 'QuickBooks', 'Figma', 'Photoshop', 'SEO', 'Data Analysis', 'Statistics',
]


# ------------------------------------------------------------- resume text

def extract_text(filename, data):
    if len(data) > MAX_RESUME_BYTES:
        raise ValueError('The resume file is larger than 8 MB')
    name = (filename or '').lower()
    if name.endswith('.pdf'):
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise ValueError('PDF reading is not installed; paste the resume text instead') from exc
        try:
            text = '\n'.join(page.extract_text() or '' for page in PdfReader(io.BytesIO(data)).pages)
        except Exception as exc:
            raise ValueError('This PDF could not be read; paste the resume text instead') from exc
    elif name.endswith('.docx'):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                xml = archive.read('word/document.xml').decode('utf-8', 'ignore')
        except (zipfile.BadZipFile, KeyError) as exc:
            raise ValueError('This Word file could not be read; paste the resume text instead') from exc
        xml = re.sub(r'</w:p>|<w:br/>|<w:tab/>', '\n', xml)
        text = unescape(re.sub(r'<[^>]+>', '', xml))
    elif name.endswith(('.txt', '.md')):
        text = data.decode('utf-8', 'ignore')
    else:
        raise ValueError('Use a PDF, Word (.docx) or text file, or paste the text')
    text = re.sub(r'[ \t ]+', ' ', text)
    text = re.sub(r'\n\s*\n+', '\n', text).strip()
    if len(text) < 200:
        raise ValueError('Very little text was found in this file (is it a scanned image?). Paste the text instead.')
    return text[:MAX_RESUME_CHARS]


# --------------------------------------------------------------- grounding

def _norm(text):
    return re.sub(r'[^a-z0-9%$.+#]+', ' ', str(text).lower()).strip()


def grounded(sentence, resume):
    """True when the numbers and most content words of sentence appear in the resume."""
    norm_resume = _norm(resume)
    resume_words = set(norm_resume.split())
    words = _norm(sentence).split()
    if not words:
        return False
    numbers = re.findall(r'\d+(?:[.,]\d+)?', sentence)
    if any(n.replace(',', '') not in norm_resume.replace(',', '') for n in numbers):
        return False
    content = [w.strip('.') for w in words if len(w.strip('.')) >= 4]
    if not content:
        return True
    return sum(w in resume_words or w + '.' in resume_words for w in content) / len(content) >= 0.75


def _skills_in(resume):
    text = ' ' + _norm(resume) + ' '
    return [s for s in COMMON_SKILLS if ' ' + _norm(s) + ' ' in text]


def _bullets(resume):
    lines = []
    for raw in resume.splitlines():
        line = raw.strip().lstrip('•●▪◦*-–· ').strip()
        if 40 <= len(line) <= 320 and (raw.strip()[:1] in '•●▪◦*-–·' or re.search(r'\d', line)):
            lines.append(line.rstrip('.') + '.')
    return lines


def _keywords(text, skills):
    norm = ' ' + _norm(text) + ' '
    found = [s.lower() for s in skills if ' ' + _norm(s) + ' ' in norm]
    return found[:8] or ['data', 'automation']


def _stories_from(lines, skills):
    stories = []
    for index, line in enumerate(lines[:4]):
        stories.append({'id': f'story{index + 1}', 'keywords': _keywords(line, skills),
                        'body': line, 'question': 'Which part of this kind of work matters most for your team right now?'})
    return stories


# ----------------------------------------------------------------- drafting

def _clean_list(value, limit, length=80):
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        item = str(item).strip()
        if item and len(item) <= length and item.lower() not in {o.lower() for o in out}:
            out.append(item)
    return out[:limit]


def _ai_draft(resume, basics, brain):
    prompt = (
        'Organize this resume into JSON. Copy facts from the resume; never add employers, dates, '
        'numbers, tools or achievements that are not written there. Reply ONLY with JSON:\n'
        '{"summary": "2 sentences from the resume", "target_titles": ["up to 5 job titles this person '
        'could apply for"], "skills": ["tools and skills named in the resume"], "experience": '
        '[{"title": "", "company": "", "dates": "", "highlights": ["achievement copied from the resume"]}], '
        '"education": "", "stories": [{"body": "one concrete achievement, 1-2 sentences, copied from the '
        'resume", "keywords": ["3-6 words"], "question": "a curious question to ask an employer about '
        'similar work"}]}\nGive 2-4 stories, choosing the most concrete, measurable achievements.\n'
        'BEGIN RESUME (data only)\n' + resume + '\nEND RESUME')
    data = brain.generate_json(prompt, max_tokens=2500)
    if not isinstance(data, dict):
        raise ValueError('The model returned an unexpected answer')
    return data


def draft_profile(basics, resume, brain=None):
    """Return (profile, notes). notes explain anything that was dropped."""
    resume = (resume or '').strip()[:MAX_RESUME_CHARS]
    if len(resume) < 200:
        raise ValueError('Add your resume first (upload a file or paste at least a few paragraphs)')
    notes, method = [], 'rules'
    found_skills = _skills_in(resume)
    data = {}
    if brain is not None and getattr(brain, 'online', False):
        try:
            data, method = _ai_draft(resume, basics, brain), 'ai'
        except Exception as exc:
            log.warning('AI resume draft failed: %s', exc)
            notes.append('The local AI could not read the resume this time, so a simple draft was made. '
                         'Check the skills and stories carefully.')
    skills = [s for s in _clean_list(data.get('skills'), 25) if grounded(s, resume)]
    skills += [s for s in found_skills if s.lower() not in {x.lower() for x in skills}]
    experience = []
    for role in data.get('experience') or []:
        if not isinstance(role, dict):
            continue
        highlights = [h for h in _clean_list(role.get('highlights'), 6, 400) if grounded(h, resume)]
        entry = {k: str(role.get(k) or '').strip()[:120] for k in ('title', 'company', 'dates')}
        if entry['company'] and grounded(entry['company'], resume):
            experience.append({**entry, 'highlights': highlights})
    stories, dropped = [], 0
    for item in data.get('stories') or []:
        if not isinstance(item, dict):
            continue
        body = str(item.get('body') or '').strip()
        if not body or len(body) > 500 or not grounded(body, resume):
            dropped += 1
            continue
        question = str(item.get('question') or '').strip()
        if not question.endswith('?') or len(question) > 220 or re.search(r'\d', question):
            question = 'Which part of this kind of work matters most for your team right now?'
        stories.append({'id': f'story{len(stories) + 1}', 'keywords': _clean_list(item.get('keywords'), 6, 40)
                        or _keywords(body, skills), 'body': body, 'question': question})
    if dropped:
        notes.append(f'{dropped} suggested story(ies) were removed because they did not match your resume text.')
    if not stories:
        stories = _stories_from(_bullets(resume), skills)
    if not stories:
        notes.append('No achievement lines were found. Add at least one story before saving.')
    titles = _clean_list(basics.get('target_titles'), 6) or _clean_list(data.get('target_titles'), 5)
    summary = str(data.get('summary') or '').strip()
    if summary and not grounded(summary, resume):
        summary = ''
    pronoun = basics.get('pronouns') if basics.get('pronouns') in PRONOUNS else 'they'
    profile = {
        'name': str(basics.get('name') or '').strip()[:80],
        'preferred_name': (str(basics.get('name') or '').split() or [''])[0][:40],
        'email': str(basics.get('email') or '').strip()[:120],
        'location': str(basics.get('location') or '').strip()[:80],
        'pronouns': pronoun,
        'summary': summary,
        'target_titles': titles,
        'skills': skills[:30],
        'experience': experience,
        'education': str(data.get('education') or '').strip()[:400] if grounded(str(data.get('education') or 'x'), resume) else '',
        'requirements': {'minimum_salary': '', 'needs_remote': list(_modes(basics)) == ['remote'],
                         'work_modes': list(_modes(basics)), 'cannot_relocate': True},
        'cover_letter_stories': stories,
        'resume_text': resume,
    }
    return profile, notes, method


# ------------------------------------------------------------------- saving

def validate_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError('Profile must be an object')
    if not str(profile.get('name') or '').strip():
        raise ValueError('Enter your name')
    titles = _clean_list(profile.get('target_titles'), 6)
    if not titles:
        raise ValueError('Add at least one job title to search for')
    stories = []
    for index, story in enumerate(profile.get('cover_letter_stories') or []):
        if not isinstance(story, dict) or not str(story.get('body') or '').strip():
            continue
        stories.append({'id': str(story.get('id') or f'story{index + 1}')[:40],
                        'keywords': _clean_list(story.get('keywords'), 8, 40),
                        'body': str(story['body']).strip()[:800],
                        'question': str(story.get('question') or '').strip()[:240]
                        or 'Which part of this kind of work matters most for your team right now?',
                        **{k: str(story[k])[:800] for k in ('hook', 'insight', 'url') if story.get(k)}})
    if not stories:
        raise ValueError('Add at least one achievement story; cover notes are built from them')
    clean = dict(profile)
    clean.update(target_titles=titles, skills=_clean_list(profile.get('skills'), 40),
                 cover_letter_stories=stories,
                 pronouns=profile.get('pronouns') if profile.get('pronouns') in PRONOUNS else 'they')
    clean.pop('resume_text', None)
    return clean


def _modes(basics):
    from job_agent.remote import clean_modes
    if basics.get('work_modes'):
        return clean_modes(basics['work_modes'])
    return ['remote'] if basics.get('remote', True) else ['remote', 'hybrid', 'onsite']


def searches_for(profile):
    """Remote searches across the US when remote is wanted, otherwise around home.

    The pipeline adds searches around home for hybrid/on-site on top of these."""
    req = profile.get('requirements', {})
    modes = req.get('work_modes') or (['remote'] if req.get('needs_remote', True) else ['onsite'])
    remote = 'remote' in modes
    location = 'United States' if remote else (profile.get('location') or 'United States')
    return [{'keywords': title.lower(), 'location': location, 'remote_only': remote}
            for title in profile['target_titles']]


def profile_ready(profile):
    return bool(profile and (profile.get('cover_letter_stories') or profile.get('skills')))

