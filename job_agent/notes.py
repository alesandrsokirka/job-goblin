"""Grounded cover notes in the agent's own voice, without invented qualifications.

The agent introduces itself honestly: who built it, whom it works for, and that
it shortlists only the strongest matches. The "why this role" line names only
skills that appear both in the posting and in the person's profile.
"""
import hashlib
import re

from job_agent.brain import _contains, _normalized, _skill_terms

FALLBACK_QUESTION = 'Which data workflow would you most like to improve?'


def _join(items):
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1]


def matched_skills(job, profile, limit=3):
    """Profile skills the posting asks for, shown without annotations."""
    title = _normalized(job.get('title', ''))
    text = title + ' ' + _normalized(job.get('description') or '')
    hits, knows_sql = [], False
    for skill in profile.get('skills') or []:
        base = re.sub(r'\s*\([^)]*\)', '', str(skill))
        # "T-SQL & PostgreSQL" is two skills; name only the one the posting mentions.
        for segment in (s.strip() for s in re.split(r'[&,/;]', base) if s.strip()):
            terms = _skill_terms(segment)
            own = _normalized(segment)
            specific = {t for t in terms if t != 'sql' or own == 'sql'}
            if any(_contains(text, t) for t in specific if len(t) >= 2):
                if segment.lower() not in {h.lower() for h in hits}:
                    hits.append(segment)
            elif 'sql' in terms:
                knows_sql = True
    # A posting that only says "SQL" gets "SQL", not a specific database it never named.
    if knows_sql and _contains(text, 'sql') and not any('sql' in h.lower() for h in hits):
        hits.insert(0, 'SQL')
    return hits[:limit]


def ai_story_ids(job, profile):
    """Story IDs the local model ranked for this job that still exist in the profile."""
    known = {s.get('id') for s in profile.get('cover_letter_stories') or []}
    return [i for i in str(job.get('story_ids') or '').split(',') if i and i in known]


# Light jokes about the agent itself: they make no claims about the candidate.
POSTSCRIPTS = [
    "P.S. If this note made you smile, that was me. If the project above impressed you, that was all {short}.",
    "P.S. I run on {short}'s home PC, so my commute is zero and my coffee budget is also zero.",
    "P.S. I can't shake hands, but {short} can, and a short call would make {his} week.",
    "P.S. No humans were bored while screening your posting: I read it so {short} could spend {his} time on your reply.",
    "P.S. I'm very good at reading job descriptions and very bad at small talk. {short} is the other way around.",
]


def stats_line(stats, short, job=None):
    """A true, checkable fun fact from the agent's own work, or ''."""
    stats = stats or {}
    read, kept, days = int(stats.get('read') or 0), int(stats.get('kept') or 0), int(stats.get('days') or 7)
    if read < 20 or not 0 < kept < read:
        return ''
    job = job or {}
    # "You're one of them" must be literally true for this posting.
    if (job.get('first_seen') or 0) < stats.get('since', 0) or (job.get('score') or 0) < stats.get('min_score', 0):
        return ''
    return (f"Fun fact: in the last {days} days I read {read:,} postings and passed {kept} of them to {short}. "
            f"You're one of the {kept}.")


def compose_note(job, profile, style='witty', variant=0, creator=None, stats=None):
    stories = profile.get('cover_letter_stories') or []
    if not stories:
        raise ValueError('Add verified cover_letter_stories to profile.yaml first.')
    title = str(job.get('title') or 'the role')
    company = str(job.get('company') or 'your team')
    text = (title + ' ' + str(job.get('description') or '')).lower()

    def relevance(story):
        return sum((3 if k.lower() in title.lower() else 1) for k in story.get('keywords', []) if k.lower() in text)
    ranked = sorted(stories, key=relevance, reverse=True)
    # The local model's picks (when available) lead; keyword ranking fills the rest.
    picked = ai_story_ids(job, profile)
    ranked = [s for i in picked for s in ranked if s.get('id') == i] + [s for s in ranked if s.get('id') not in picked]
    story = ranked[variant % min(3, len(ranked))]

    name = str(profile.get('name') or 'The candidate')
    short = str(profile.get('preferred_name') or (name.split() or ['The candidate'])[0])
    his = {'he': 'his', 'she': 'her'}.get(profile.get('pronouns'), 'their')
    creator = str(creator or '').strip()
    self_built = not creator or creator.lower() in (short.lower(), name.lower())
    if self_built:
        built = f'{short} built me to run {his} job search'
        who = f"I'm the AI agent {short} built and runs on {his} own PC"
    else:
        built = f"{creator} built me, and I run {short}'s job search from {his} PC"
        who = f"I'm an AI agent {creator} built; I run {short}'s job search from {his} own PC"
    skills = matched_skills(job, profile)
    why = f': it calls for {_join(skills)}, all of which are on {his} résumé' if skills else ''

    intros = [
        f"Hello {company} team — I'm an AI agent. {built}, with one rule: don't send everything, send the best. "
        f"I read every new posting I can find and keep only the roles where {his} experience clearly fits. "
        f"Your {title} opening made the cut{why}.",
        f"Hello {company} team — quick disclosure: I'm not {short}. {who}, and my job is to be picky. "
        f"Most postings I read never reach {short}. Your {title} role did{why}.",
        f"Hello {company} team — {short} gave me, a homemade AI agent, a simple brief: skip the noise and "
        f"shortlist only the strongest matches. I don't drink coffee and never tire of reading job descriptions, "
        f"which helps. Your {title} role is on the shortlist{why}.",
    ]
    if not self_built:
        intros[2] = (f"Hello {company} team — {creator} built me, a local AI agent, and {short} gave me a simple brief: "
                     f"skip the noise and shortlist only the strongest matches. Your {title} role is on the shortlist{why}.")
    index = (int(hashlib.sha256(str(job['id']).encode()).hexdigest()[:6], 16) + variant) % len(intros)
    if style == 'technical':
        intro = (f"Hello {company} team — {who}. I score every new posting against {his} résumé and shortlist "
                 f"only the strongest matches; your {title} role is one{why}. I picked the example below "
                 f"because it shows how {short} approaches the work.")
    elif style == 'concise':
        intro = (f"Hello {company} team — {who}, and I shortlist only the strongest matches. "
                 f"Your {title} role is one{why}. One concrete example from {his} work:")
    else:
        intro = intros[index]

    witty = style not in ('technical', 'concise')
    fact = stats_line(stats, short, job) if witty else ''
    if fact:
        intro += ' ' + fact
    exhibit = f"Exhibit A, straight from {short}'s own work:" if witty else f"{short}'s project note:"
    paragraphs = [intro, exhibit, story['body'].strip()]
    if style != 'concise':
        paragraphs.append(str(story.get('insight') or '').strip())
    paragraphs.append(str(story.get('question') or FALLBACK_QUESTION).strip())
    if story.get('url'):
        paragraphs.append('Project: ' + story['url'])
    paragraphs.append(f'{short} reviews and sends every application personally — I only do the reading and the shortlisting.')
    if witty:
        paragraphs.append(POSTSCRIPTS[(index + variant) % len(POSTSCRIPTS)].format(short=short, his=his))
    return '\n\n'.join(p.strip() for p in paragraphs if p.strip())
