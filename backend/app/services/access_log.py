"""Parse legacy, vhost-prefixed and timed nginx records without keeping URLs."""
import re
from datetime import datetime, timedelta

MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
          'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
_MONTH_NUMBER = {month: i for i, month in enumerate(MONTHS, start=1)}
_LINE = re.compile(
    r'^(?:(?P<host>[^\s:]+)(?::\d+)? )?\S+ \S+ \S+ '
    r'\[(?P<day>\d\d/[A-Za-z]{3}/\d{4}):(?P<clock>\d\d:\d\d:\d\d) (?P<tz>[+-]\d{4})\] '
    r'"[^"]*" (?P<status>\d{3}) (?P<bytes>\d{1,18}|-)(?= |$)'
)
_TAIL = re.compile(
    r' "[^"]*" "[^"]*" rt=(?P<rt>\S+) urt="(?P<urt>[^"]*)" '
    r'cs=(?P<cs>\S+) h=(?P<host>\S+)(?P<extra> .*)?$'
)
_SECONDS = re.compile(r'\d{1,12}(?:\.\d{1,9})?')
_PROTECTION = re.compile(r' lr=(\S+) lc=(\S+) tg=(public|excluded)')
_OUTCOMES = (
    ('REJECTED', 'rejected'), ('REJECTED_DRY_RUN', 'would_reject'),
    ('DELAYED', 'delayed'), ('DELAYED_DRY_RUN', 'would_delay'), ('PASSED', 'passed'),
)


def _duration_ms(value):
    return float(value) * 1000 if _SECONDS.fullmatch(value) else None


def _upstream_ms(raw):
    # nginx separates attempts with commas and internal redirects with colons.
    # A cache hit has no upstream timing, which differs from a 0 ms response.
    total = None
    for part in re.split('[,:]', raw):
        part = part.strip()
        if part == '-':
            continue
        duration = _duration_ms(part)
        if duration is None:
            return None
        total = (total or 0) + duration
    return total


def parse_line(line):
    """Return UTC request time and the original local day for daily accounting."""
    match = _LINE.match(line)
    if not match:
        return None
    day, month, year = match['day'].split('/')
    tz = match['tz']
    try:
        local = datetime(int(year), _MONTH_NUMBER[month], int(day),
                         *map(int, match['clock'].split(':')))
        offset = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:]))
        when = local - offset if tz[0] == '+' else local + offset
    except (KeyError, ValueError, OverflowError):
        return None

    tail = _TAIL.match(line, match.end())
    host = tail['host'] if tail else match['host']
    policy = _PROTECTION.fullmatch(tail['extra'] or '') if tail else None
    # Both modules may act. Count a request only once, by its strongest decision.
    outcome = None
    if policy:
        outcome = next((key for status, key in _OUTCOMES
                        if status in (policy[1], policy[2])), None)
    return {
        'time': when,
        'local_day': match['day'],
        'status': int(match['status']),
        'bytes': int(match['bytes']) if match['bytes'] != '-' else 0,
        'host': host.rstrip('.').lower() if host else None,
        'rt_ms': _duration_ms(tail['rt']) if tail else None,
        'upstream_ms': _upstream_ms(tail['urt']) if tail else None,
        'cache': tail['cs'].upper() if tail and tail['cs'] != '-' else None,
        'group': policy[3] if policy else None,
        'decision': outcome,
    }
