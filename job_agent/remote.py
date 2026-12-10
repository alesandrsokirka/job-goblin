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
