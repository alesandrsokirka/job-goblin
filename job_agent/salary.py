"""Find the advertised pay in a posting and express it per year (USD)."""
import re

HOURS_PER_YEAR = 2080
_NUM = r'(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([kK])?'
_UNIT = r'(?:\s*(?:/|per|an|a)\s*(hour|hr|year|yr|annum|annually)|\s+(annually|hourly))?'
RANGE = re.compile(r'\$\s*' + _NUM + r'\s*(?:-|–|—|to)\s*(?:USD\s*)?\$?\s*' + _NUM + r'(?:\s*USD)?' + _UNIT, re.I)
SINGLE = re.compile(r'\$\s*' + _NUM + r'(?:\s*USD)?' + r'(?:\s*(?:/|per|an|a)\s*(hour|hr|year|yr|annum)|\s+(annually|hourly))', re.I)
BIG_WORDS = re.compile(r'^\s*(?:million|billion|m\b|b\b|bn\b|\+?\s*in (?:revenue|funding|arr))', re.I)


def _value(number, k):
    value = float(number.replace(',', ''))
    return value * 1000 if k else value


def _annual(low, high, unit):
    unit = (unit or '').lower()
    hourly = unit in ('hour', 'hr', 'hourly') or (not unit and high < 300)
    if hourly:
        if not 10 <= low <= high <= 500:
            return None
        return low * HOURS_PER_YEAR, high * HOURS_PER_YEAR, True
    if not 15_000 <= low <= high <= 1_500_000:
        return None
    return low, high, False


def _label(low, high, hourly):
    if hourly:
        a, b = low / HOURS_PER_YEAR, high / HOURS_PER_YEAR
        return f'${a:,.0f}/hr' if a == b else f'${a:,.0f}–${b:,.0f}/hr'
    fmt = lambda v: f'${v / 1000:,.0f}k'
    return fmt(low) if low == high else f'{fmt(low)}–{fmt(high)}'


def parse(text):
    """Return {'min': int, 'max': int, 'label': str} per year, or None when no pay is listed."""
    text = str(text or '')
    found = []
    for match in RANGE.finditer(text):
        if BIG_WORDS.match(text[match.end():match.end() + 20]):
            continue
        low, high = _value(match.group(1), match.group(2)), _value(match.group(3), match.group(4))
        if match.group(2) and not match.group(4) and high < 1000:
            high *= 1000          # "$120k - 150" style ranges
        if high < low:
            low, high = high, low
        result = _annual(low, high, match.group(5) or match.group(6))
        if result:
            found.append(result)
    if not found:
        for match in SINGLE.finditer(text):
            value = _value(match.group(1), match.group(2))
            result = _annual(value, value, match.group(3) or match.group(4))
            if result:
                found.append(result)
    if not found:
        return None
    # Several ranges usually mean location tiers; report the full span.
    low, high = min(f[0] for f in found), max(f[1] for f in found)
    hourly = all(f[2] for f in found)
    return {'min': int(low), 'max': int(high), 'label': _label(low, high, hourly)}
