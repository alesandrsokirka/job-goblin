"""Conservative remote eligibility, shared by collection and report filtering."""
import re


def remote_required(cfg, profile=None):
    searches = cfg.get('searches') or []
    return bool((profile or {}).get('requirements', {}).get('needs_remote') or
                (searches and all(s.get('remote_only') for s in searches)))


def confirmed_remote(job):
    """Missing evidence is excluded; an LLM score cannot override this gate."""
    heading = ' '.join(str(job.get(k) or '') for k in ('title', 'location')).lower()
    description = str(job.get('description') or '').lower()
    text = heading + '\n' + description
    if re.search(r'\b(?:not (?:a )?remote|non[- ]remote|no remote|not eligible for remote|remote work (?:is )?not|hybrid)\b', text):
        return False
    if re.search(r'\b(?:on[- ]?site|in[- ]office)\b', heading):
        return False
    if re.search(r'\b(?:must|required to|expected to)\b[^.\n]{0,70}\b(?:in[- ]office|on[- ]?site|work from (?:the|our) office|work in (?:the|our) office)\b', description):
        return False
    if re.search(r'\b(?:on[- ]?site|in[- ]office)\b[^.\n]{0,40}\b(?:required|days (?:a|per) week)\b', description):
        return False
    if re.search(r'\bremote\b', heading):
        return True
    return bool(re.search(
        r'\b(?:fully[- ]remote|100\s*%\s*remote|remote[- ](?:role|position|job)|'
        r'(?:role|position|job) (?:is|will be) (?:fully |completely )?remote|'
        r'work (?:fully |entirely )?remotely)\b', description))


# ------------------------------------------------------------ work-mode preferences
MODES = ('remote', 'hybrid', 'onsite')
MODE_NAMES = {'remote': 'Remote', 'hybrid': 'Hybrid', 'onsite': 'On-site'}
US_STATES = {
    'AL': 'alabama', 'AK': 'alaska', 'AZ': 'arizona', 'AR': 'arkansas', 'CA': 'california', 'CO': 'colorado',
    'CT': 'connecticut', 'DE': 'delaware', 'DC': 'district of columbia', 'FL': 'florida', 'GA': 'georgia',
    'HI': 'hawaii', 'ID': 'idaho', 'IL': 'illinois', 'IN': 'indiana', 'IA': 'iowa', 'KS': 'kansas', 'KY': 'kentucky',
    'LA': 'louisiana', 'ME': 'maine', 'MD': 'maryland', 'MA': 'massachusetts', 'MI': 'michigan', 'MN': 'minnesota',
    'MS': 'mississippi', 'MO': 'missouri', 'MT': 'montana', 'NE': 'nebraska', 'NV': 'nevada', 'NH': 'new hampshire',
    'NJ': 'new jersey', 'NM': 'new mexico', 'NY': 'new york', 'NC': 'north carolina', 'ND': 'north dakota',
    'OH': 'ohio', 'OK': 'oklahoma', 'OR': 'oregon', 'PA': 'pennsylvania', 'RI': 'rhode island',
    'SC': 'south carolina', 'SD': 'south dakota', 'TN': 'tennessee', 'TX': 'texas', 'UT': 'utah', 'VT': 'vermont',
    'VA': 'virginia', 'WA': 'washington', 'WV': 'west virginia', 'WI': 'wisconsin', 'WY': 'wyoming'}


def clean_modes(values):
    modes = [m for m in MODES if m in set(values or [])]
    return modes or ['remote']


def work_modes(cfg=None, profile=None, conn=None, default=None):
    """Chosen work arrangements: app setting, then profile, then the remote-only default."""
    if conn is not None:
        try:
            row = conn.execute("SELECT value FROM app_settings WHERE key='work_modes'").fetchone()
            if row and row[0]:
                return clean_modes(str(row[0]).split(','))
        except Exception:
            pass
    req = (profile or {}).get('requirements') or {}
    if req.get('work_modes'):
        return clean_modes(req['work_modes'])
    if default:
        return clean_modes(default)
    return ['remote'] if remote_required(cfg or {}, profile) else list(MODES)


def work_mode(job):
    """'remote' only with clear evidence; 'hybrid' when stated; everything else counts as on-site."""
    if confirmed_remote(job):
        return 'remote'
    text = ' '.join(str(job.get(k) or '') for k in ('title', 'location', 'description')).lower()
    return 'hybrid' if re.search(r'\bhybrid\b', text) else 'onsite'


def near_home(job, home):
    """Same city or same US state as the person's 'City, ST' location."""
    parts = [p.strip() for p in str(home or '').split(',') if p.strip()]
    if not parts:
        return True   # nothing to compare against; scoring decides
    where = str(job.get('location') or '').lower()
    city = parts[0].lower()
    if city and re.search(r'\b' + re.escape(city) + r'\b', where):
        return True
    code = parts[-1].upper()[:2] if len(parts) > 1 else ''
    state = US_STATES.get(code)
    return bool(state and (re.search(r',\s*' + code.lower() + r'\b', where) or state in where))


def mode_allowed(job, modes, home=''):
    mode = work_mode(job)
    return mode in modes and (mode == 'remote' or near_home(job, home))


def exclusion_reason(job, modes, home=''):
    mode = work_mode(job)
    if mode not in modes:
        return f'Excluded: {MODE_NAMES[mode].lower()} work is not selected'
    return f'Excluded: {MODE_NAMES[mode].lower()} role is not near {home}'


def expand_searches(searches, modes, home):
    """Remote searches when remote is chosen; searches around home for hybrid/on-site."""
    searches = list(searches or [])
    out = [s for s in searches if s.get('remote_only')] if 'remote' in modes else []
    out += [s for s in searches if not s.get('remote_only') and set(modes) - {'remote'}]
    if set(modes) - {'remote'} and home:
        have = {(s.get('keywords', '').lower(), s.get('location', '').lower()) for s in out}
        for keywords in dict.fromkeys(s.get('keywords', '') for s in searches if s.get('keywords')):
            if (keywords.lower(), home.lower()) not in have:
                out.append({'keywords': keywords, 'location': home, 'remote_only': False})
    return out or searches
