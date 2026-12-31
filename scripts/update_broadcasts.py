#!/usr/bin/env python3
"""Courtside Australian NBA and NCAA broadcast collector.

ESPN scoreboard broadcast names are US hints, NEVER Australian verification.
Foxtel EPG listings are matched to NBA fixtures by both teams and start time.
Existing manually verified entries remain supported.
"""
import json
import html
from html.parser import HTMLParser
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data' / 'broadcasts_au.json'
VERIFIED = ROOT / 'data' / 'broadcast_verified_au.json'
SCOREBOARD = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard'
FOX_BASE = 'https://www.foxtel.com.au/webepg/ws/foxtel/channel'
FOX_REGION = os.environ.get('COURTSIDE_FOXTEL_REGION', '8336')
CHANNELS = {'ESP': 'ESPN', 'ES2': 'ESPN2'}
ALLOWED = {'Prime Video', 'ESPN', 'Disney+', 'Foxtel', 'Foxtel Now', 'Kayo Sports', 'NBA League Pass', 'SBS', 'SBS On Demand', '9Now'}
SYDNEY = ZoneInfo('Australia/Sydney')
EASTERN = ZoneInfo('America/New_York')
PRIME_URL = 'https://www.nba.com/news/every-nba-game-on-prime-video-in-2026-27'
SMW_URL = 'https://www.sportsmediawatch.com/tv-schedules/nba-tv-schedule/'
PRIME_RIGHTS = 'https://www.aboutamazon.com.au/news/entertainment/prime-video-reaches-a-landmark-11-year-streaming-deal-with-the-nba-and-the-wnba'
LEAGUE_PASS = 'https://support.watch.nba.com/hc/en-us/articles/115002481154-League-Pass-Blackout-Guide'
DISNEY_AU = 'https://www.disneyplus.com/en-au/explore/articles/where-to-watch-nba'
LABELS = ['NBA League Pass', 'ESPN/Disney+', 'Prime Video']

TEAM_ALIASES = {
    'Atlanta Hawks': ['atlanta', 'hawks'], 'Boston Celtics': ['boston', 'celtics'],
    'Brooklyn Nets': ['brooklyn', 'nets'], 'Charlotte Hornets': ['charlotte', 'hornets'],
    'Chicago Bulls': ['chicago', 'bulls'], 'Cleveland Cavaliers': ['cleveland', 'cavaliers', 'cavs'],
    'Dallas Mavericks': ['dallas', 'mavericks', 'mavs'], 'Denver Nuggets': ['denver', 'nuggets'],
    'Detroit Pistons': ['detroit', 'pistons'], 'Golden State Warriors': ['golden state', 'warriors'],
    'Houston Rockets': ['houston', 'rockets'], 'Indiana Pacers': ['indiana', 'pacers'],
    'LA Clippers': ['la clippers', 'los angeles clippers', 'clippers', 'los angeles', 'la'],
    'Los Angeles Lakers': ['los angeles lakers', 'la lakers', 'lakers', 'los angeles'],
    'Memphis Grizzlies': ['memphis', 'grizzlies'], 'Miami Heat': ['miami', 'heat'],
    'Milwaukee Bucks': ['milwaukee', 'bucks'], 'Minnesota Timberwolves': ['minnesota', 'timberwolves', 'wolves'],
    'New Orleans Pelicans': ['new orleans', 'pelicans'], 'New York Knicks': ['new york', 'knicks'],
    'Oklahoma City Thunder': ['oklahoma city', 'thunder', 'okc'], 'Orlando Magic': ['orlando', 'magic'],
    'Philadelphia 76ers': ['philadelphia', '76ers', 'sixers'], 'Phoenix Suns': ['phoenix', 'suns'],
    'Portland Trail Blazers': ['portland', 'trail blazers', 'trailblazers', 'blazers'],
    'Sacramento Kings': ['sacramento', 'kings'], 'San Antonio Spurs': ['san antonio', 'spurs'],
    'Toronto Raptors': ['toronto', 'raptors'], 'Utah Jazz': ['utah', 'jazz'],
    'Washington Wizards': ['washington', 'wizards'],
}


def read_json(path, fallback):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else fallback


def fetch_json(url):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (compatible; Courtside/1.1; Australian basketball schedule)',
        'Accept': 'application/json', 'Referer': 'https://www.foxtel.com.au/tv-guide/',
    })
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.load(response)


def get_day(day):
    return fetch_json(f'{SCOREBOARD}?dates={day:%Y%m%d}&limit=100').get('events', [])


def parse_date(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, TypeError):
        return None


def normalise(value):
    return re.sub(r'[^a-z0-9]+', ' ', str(value).lower()).strip()


def team_mentioned(text, team):
    aliases = TEAM_ALIASES.get(team, [team])
    cleaned = f' {normalise(text)} '
    return bool(team) and any(f' {normalise(alias)} ' in cleaned for alias in aliases if alias not in ('la', 'los angeles'))


def is_live_nba_game(event):
    title = str(event.get('programTitle') or '')
    episode = str(event.get('episodeTitle') or '')
    combined = normalise(title + ' ' + episode)
    if not re.search(r'\bnba\b', combined):
        return False
    if re.search(r'\b(mini|minis|today|countdown|highlights|replay|classic|classics|recap|review|preview|studio|sportscenter|the jump|nba action)\b', combined):
        return False
    # Require an explicit LIVE indicator to avoid replay/mini misclassification.
    if event.get('pashTag') != 'LIVE' and not title.lower().startswith('live:'):
        return False
    return True


def foxtel_events(channel, day):
    # Local midnight boundaries correctly handle Australian daylight saving time.
    start = datetime(day.year, day.month, day.day, tzinfo=SYDNEY)
    end = start + timedelta(days=1)
    params = urllib.parse.urlencode({
        'movieHeight': 110, 'tvShowHeight': 90,
        'startDate': int(start.timestamp() * 1000),
        'endDate': int(end.timestamp() * 1000) - 1,
        'regionId': FOX_REGION,
    })
    url = f'{FOX_BASE}/{channel}/events?{params}'
    payload = fetch_json(url)
    if not isinstance(payload, dict) or not isinstance(payload.get('events'), list):
        raise ValueError(f'Unexpected Foxtel response for {channel} on {day}')
    return payload['events'], url


def candidate_from_event(event):
    competitions = event.get('competitions') or []
    if not competitions:
        return None
    comp = competitions[0]
    competitors = comp.get('competitors') or []
    home = next((c for c in competitors if c.get('homeAway') == 'home'), {})
    away = next((c for c in competitors if c.get('homeAway') == 'away'), {})
    us = [name for b in comp.get('broadcasts', []) for name in (b.get('names') or [])]
    return {
        'espnEventId': str(event.get('id', '')), 'date': event.get('date'),
        'homeTeam': home.get('team', {}).get('displayName', ''),
        'awayTeam': away.get('team', {}).get('displayName', ''),
        'usBroadcastHints': sorted(set(us)),
        'seasonType': (event.get('season') or {}).get('type'),
        'state': (comp.get('status') or event.get('status') or {}).get('type', {}).get('state'),
        'statusName': (comp.get('status') or event.get('status') or {}).get('type', {}).get('name'),
        'note': 'US-oriented source; NOT Australian broadcast confirmation',
    }


def match_foxtel(event, candidates):
    title = str(event.get('programTitle') or '')
    episode = str(event.get('episodeTitle') or '')
    combined = title + ' ' + episode
    start_ms = event.get('scheduledDate')
    if not isinstance(start_ms, (int, float)) or not is_live_nba_game(event):
        return None
    broadcast_start = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc)
    matches = []
    for candidate in candidates:
        game_start = parse_date(candidate.get('date'))
        if not game_start:
            continue
        # Broadcast may begin before tip-off (pregame), or a little after.
        delta = (broadcast_start - game_start).total_seconds() / 60
        if not -120 <= delta <= 60:
            continue
        if team_mentioned(combined, candidate.get('homeTeam', '')) and team_mentioned(combined, candidate.get('awayTeam', '')):
            matches.append((abs(delta), candidate))
    # Ambiguous team/title matches are not verified automatically.
    if len(matches) != 1:
        return None
    return matches[0][1]


NCAA_SCOREBOARDS = {
    'NCAA MBB': 'mens-college-basketball',
    'NCAA WBB': 'womens-college-basketball',
}


def ncaa_listing_league(event):
    title = str(event.get('programTitle') or '')
    if event.get('pashTag') != 'LIVE' and not title.lower().startswith('live:'):
        return None
    clean = normalise(title)
    if re.search(r'\b(replay|highlights|mini|recap|preview|studio|countdown|scoreboard)\b', clean):
        return None
    for pattern, league in ((r'\b(?:ncaa|college) women s basketball\b', 'NCAA WBB'),
                            (r'\b(?:ncaa|college) men s basketball\b', 'NCAA MBB')):
        if re.search(pattern, clean):
            return league
    return None


def ncaa_team_name(value):
    # Strip ranking prefixes only, not numerals in school names (e.g. 49ers).
    value = re.sub(r'^\s*(?:#\s*\d+|\(\d+\))\s*', '', str(value))
    return normalise(value)


def ncaa_candidates(league, day):
    slug = NCAA_SCOREBOARDS[league]
    url = f'https://site.api.espn.com/apis/site/v2/sports/basketball/{slug}/scoreboard?dates={day:%Y%m%d}&groups=50&limit=1000'
    payload = fetch_json(url)
    if not isinstance(payload.get('events'), list):
        raise ValueError('Unexpected NCAA scoreboard response')
    result = []
    for event in payload['events']:
        c = candidate_from_event(event)
        if not c or not c['espnEventId'] or c['state'] != 'pre' or c['statusName'] in ('STATUS_POSTPONED', 'STATUS_CANCELED', 'STATUS_CANCELLED', 'STATUS_DELAYED'):
            continue
        teams = {}
        for side in event['competitions'][0].get('competitors', []):
            team = side.get('team') or {}
            teams[side.get('homeAway')] = {ncaa_team_name(team.get(k, '')) for k in ('displayName','shortDisplayName','location','abbreviation') if team.get(k)}
        if not teams.get('home') or not teams.get('away'):
            continue
        c.update(league=league, homeAliases=teams['home'], awayAliases=teams['away'])
        result.append(c)
    return result


def match_ncaa_foxtel(event, candidates):
    league = ncaa_listing_league(event)
    start_ms = event.get('scheduledDate')
    if not league or not isinstance(start_ms, (int,float)):
        return None
    # The episode title contains the two schools; never match by nickname substrings.
    episode = str(event.get('episodeTitle') or '')
    sides = re.split(r'\s+(?:vs\.?|v\.?|at|@)\s+', episode, flags=re.I)
    if len(sides) != 2:
        return None
    a, b = map(ncaa_team_name, sides)
    start = datetime.fromtimestamp(start_ms/1000, timezone.utc)
    matches = {}
    for c in candidates:
        dt = parse_date(c.get('date'))
        if c.get('league') != league or not dt or not -120 <= (start-dt).total_seconds()/60 <= 60:
            continue
        home, away = c['homeAliases'], c['awayAliases']
        if (a in home and b in away) or (b in home and a in away):
            matches[c['espnEventId']] = c
    return next(iter(matches.values())) if len(matches) == 1 else None


def collect_ncaa_foxtel(listings, now, end, errors):
    cache = {}
    verified = {}
    for event, url, channel in listings:
        league = ncaa_listing_league(event)
        start_ms = event.get('scheduledDate')
        if not league or not isinstance(start_ms, (int,float)):
            continue
        start = datetime.fromtimestamp(start_ms/1000, timezone.utc)
        if not now-timedelta(hours=2) <= start < end+timedelta(hours=1):
            continue
        # Fetch the Eastern game date(s) covered by the matching time window.
        first = (start-timedelta(hours=1)).astimezone(EASTERN).date()
        last = (start+timedelta(hours=2)).astimezone(EASTERN).date()
        candidates = []
        for day in {first,last}:
            key = (league, day)
            if key not in cache:
                try:
                    cache[key] = ncaa_candidates(league, day)
                except Exception as exc:
                    errors.append(f'{league} {day}: {exc}')
                    cache[key] = []
            candidates.extend(cache[key])
        c = match_ncaa_foxtel(event, candidates)
        if not c or not now <= parse_date(c['date']) < end:
            continue
        key = (league,c['espnEventId'])
        if key not in verified:
            verified[key] = make_entry(c, 'ESPN/Disney+', url, now, 'foxtel_epg_ncaa_team_and_time',
                league=league, channel=channel, programTitle=event.get('programTitle'),
                episodeTitle=event.get('episodeTitle'), broadcastStart=stamp(start))
        else:
            record = verified[key]
            if channel != record['channel']:
                record.setdefault('additionalChannels', [])
                if channel not in record['additionalChannels']:
                    record['additionalChannels'].append(channel)
    return sorted(verified.values(), key=lambda x:x['date'])


class ListItems(HTMLParser):
    """Extract text from HTML list items without third-party dependencies."""
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.current = []
        self.items = []

    def handle_starttag(self, tag, attrs):
        if tag == 'li':
            if self.depth == 0:
                self.current = []
            self.depth += 1

    def handle_endtag(self, tag):
        if tag == 'li' and self.depth:
            self.depth -= 1
            if not self.depth:
                self.items.append(html.unescape(' '.join(self.current)).strip())

    def handle_data(self, data):
        if self.depth:
            self.current.append(data)


def fetch_html(url):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (compatible; Courtside/1.2)',
        'Accept': 'text/html',
    })
    with urllib.request.urlopen(req, timeout=20) as response:
        document = response.read().decode('utf-8', errors='replace')
    return document


def fetch_prime_listings():
    return parse_prime_listings(fetch_html(PRIME_URL))


def parse_prime_listings(document):
    parser = ListItems()
    parser.feed(document)
    # Official schedule uses US Eastern dates and times; convert using DST-aware zone.
    pattern = re.compile(r'\b([A-Z][a-z]{2})\.?\s+(\d{1,2}):\s*(.*?)\s+[—–-]\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\s*ET\b', re.I)
    months = {name: i for i, name in enumerate(('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'), 1)}
    listings = []
    for item in parser.items:
        match = pattern.search(' '.join(item.split()))
        if not match:
            continue
        month, day, matchup, hour, minute, meridiem = match.groups()
        month_num = months.get(month.title())
        if not month_num:
            continue
        year = 2026 if month_num >= 10 else 2027
        hour = int(hour) % 12 + (12 if meridiem.lower().startswith('p') else 0)
        local = datetime(year, month_num, int(day), hour, int(minute or 0), tzinfo=EASTERN)
        listings.append({'matchup': matchup.strip(), 'startUtc': local.astimezone(timezone.utc), 'publishedText': item})
    if not listings:
        raise ValueError('No dated Prime Video games parsed; official page may have changed')
    return listings


class SMWTable(HTMLParser):
    """Read schedule-table rows, machine UTC timestamps and first national network.
    Ignore navigation, promo cards, local/Canadian networks and affiliate links.
    """
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.table = False
        self.row = None
        self.capture = None
        self.parts = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        css = set(attrs.get('class', '').split())
        if tag == 'table':
            self.table = 'schedule-table' in css
        if not self.table:
            return
        if tag == 'tr':
            self.row = {'teams': [], 'network': '', 'startUtc': None}
        if self.row is None or tag != 'span':
            return
        if 'local-time' in css:
            self.row['startUtc'] = parse_date(attrs.get('data-timestamp'))
        elif 'team-text' in css:
            self.capture, self.parts = 'team', []
        elif 'networkfcolor' in css and not self.row['network']:
            self.capture, self.parts = 'network', []

    def handle_data(self, data):
        if self.capture:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == 'span' and self.capture and self.row is not None:
            value = ' '.join(' '.join(self.parts).split())
            if self.capture == 'team':
                self.row['teams'].append(value)
            else:
                self.row['network'] = value
            self.capture = None
        if tag == 'tr' and self.row is not None:
            if self.row['startUtc'] and len(self.row['teams']) == 2 and self.row['network']:
                self.rows.append(self.row)
            self.row = None
            self.capture = None
        if tag == 'table':
            self.table = False


def parse_smw(document):
    parser = SMWTable()
    parser.feed(document)
    if not parser.rows:
        raise ValueError('No dated Sports Media Watch schedule-table rows parsed')
    return parser.rows


def canonical_team(value):
    name = normalise(value)
    # Full names only for SMW/scoreboard identities.
    if name == 'los angeles clippers':
        name = 'la clippers'
    return name


def side_matches(text, team):
    canonical = canonical_team(team)
    aliases = TEAM_ALIASES.get(next((k for k in TEAM_ALIASES if canonical_team(k) == canonical), team), [])
    return bool(canonical) and normalise(text) in {normalise(x) for x in [team, *aliases]}


def match_listing(sides, start, candidates, exact=False):
    """Both sides separately, same Eastern game date, <=30 minutes, unique ID."""
    if len(sides) != 2 or not start:
        return None
    matches = {}
    for c in candidates:
        dt = parse_date(c.get('date'))
        if not dt or not c.get('espnEventId') or abs((dt - start).total_seconds()) > 1800:
            continue
        if dt.astimezone(EASTERN).date() != start.astimezone(EASTERN).date():
            continue
        home, away = c.get('homeTeam', ''), c.get('awayTeam', '')
        if not home or not away:
            continue
        if exact:
            ok = sorted(map(canonical_team, sides)) == sorted(map(canonical_team, [home, away]))
        else:
            ok = ((side_matches(sides[0], home) and side_matches(sides[1], away)) or
                  (side_matches(sides[1], home) and side_matches(sides[0], away)))
        if ok:
            matches[c['espnEventId']] = c
    return next(iter(matches.values())) if len(matches) == 1 else None


def smw_matches(rows, candidates):
    result = {}
    for row in rows:
        c = match_listing(row['teams'], row['startUtc'], candidates, exact=True)
        if c:
            result.setdefault(c['espnEventId'], set()).add(row['network'])
    return result


def prime_matches(listings, candidates, smw):
    """Official season schedule + Australian global rights; SMW corroborates
    or vetoes conflicting listings. No Amazon account data or US ESPN inference.
    """
    found = {}
    for listing in listings:
        sides = re.split(r'\s+(?:vs\.?|at|@)\s+', listing['matchup'], maxsplit=1, flags=re.I)
        c = match_listing(sides, listing['startUtc'], candidates)
        if not c:
            continue
        # Only named regular-season games in the published 2026-27 package.
        if c.get('seasonType') not in (2, '2'):
            continue
        event_id = c['espnEventId']
        channels = smw.get(event_id, set())
        prime = any(normalise(v) in ('prime video', 'amazon prime video') for v in channels)
        conflict = any(normalise(v) not in ('prime video', 'amazon prime video') for v in channels)
        # LA/Los Angeles can identify either LA franchise; require SMW corroboration.
        ambiguous = any(normalise(x) in ('la', 'los angeles') for x in sides)
        if conflict or (ambiguous and not prime):
            continue
        found[event_id] = {
            **{k: c[k] for k in ('espnEventId', 'date', 'homeTeam', 'awayTeam')},
            'provider': 'Prime Video', 'sourceUrl': PRIME_URL,
            'rightsSourceUrl': PRIME_RIGHTS, 'market': 'AU',
            'status': 'verified', 'smwCorroborated': prime,
            'verificationMethod': 'official_prime_schedule_global_rights' + ('_smw' if prime else ''),
            'smwSourceUrl': SMW_URL if prime else None,
            'note': 'Standard Prime package, not a League Pass add-on; subject to schedule changes.',
        }
    return list(found.values())


def manual_providers(providers):
    # Preserve existing manual input file (legacy provider names accepted),
    # but only expose the three requested provider categories.
    labels = set()
    for p in providers:
        if p in ('ESPN', 'ESPN2', 'Disney+', 'ESPN/Disney+'):
            labels.add('ESPN/Disney+')
        elif p in ('Prime Video', 'NBA League Pass'):
            labels.add(p)
    return [p for p in LABELS if p in labels]


def stamp(now):
    return now.isoformat(timespec='seconds').replace('+00:00', 'Z')


def make_entry(c, provider, url, now, method, **extra):
    return {**{k: c[k] for k in ('espnEventId', 'date', 'homeTeam', 'awayTeam')},
            'providers': [provider], 'sourceUrl': url, 'checkedAt': stamp(now),
            'league': 'NBA', 'market': 'AU', 'status': 'verified',
            'verificationMethod': method, **extra}


def combine_entries(entries):
    # Merge by actual event ID; manual team/date-only records are matched first
    # by the caller. Keep evidence per provider and source.
    merged = {}
    for entry in entries:
        key = entry.get('espnEventId') or (entry.get('date'), entry.get('homeTeam'), entry.get('awayTeam'))
        evidence = {k: v for k, v in entry.items() if k not in ('providers', 'additionalSources')}
        evidence['providers'] = entry['providers']
        if key not in merged:
            merged[key] = {**entry, 'additionalSources': [], 'evidence': []}
        record = merged[key]
        record['providers'] = [p for p in LABELS if p in set(record['providers'] + entry['providers'])]
        record['evidence'].append(evidence)
        if len(record['evidence']) > 1:
            record['additionalSources'].append({'provider': entry['providers'][0], 'sourceUrl': entry['sourceUrl'],
                                                'checkedAt': entry['checkedAt'], 'channel': entry.get('channel')})
    return list(merged.values())


def main():
    now = datetime.now(timezone.utc)
    local_today = now.astimezone(SYDNEY).date()
    end = datetime.combine(local_today + timedelta(days=8), datetime.min.time(), SYDNEY)
    old = read_json(OUT, {})
    manual = read_json(VERIFIED, {'games': []})
    if not isinstance(manual, dict) or not isinstance(manual.get('games'), list):
        raise ValueError('broadcast_verified_au.json must contain a games array')
    entries, errors = [], []
    by_id = {}
    failed_days = set()
    # ESPN date queries use Eastern dates; cover all eight Sydney calendar days.
    first_et = datetime.combine(local_today, datetime.min.time(), SYDNEY).astimezone(EASTERN).date()
    last_et = end.astimezone(EASTERN).date()
    for offset in range((last_et - first_et).days + 1):
        day = first_et + timedelta(days=offset)
        try:
            for e in get_day(day):
                c = candidate_from_event(e)
                if c and c['espnEventId']:
                    by_id[c['espnEventId']] = c
        except Exception as exc:
            failed_days.add(day)
            errors.append(f'NBA {day}: {exc}')
    for c in old.get('candidates', []):
        dt = parse_date(c.get('date'))
        if dt and dt.astimezone(EASTERN).date() in failed_days and c.get('espnEventId'):
            by_id.setdefault(c['espnEventId'], c)
    if len(failed_days) == (last_et - first_et).days + 1 and not by_id:
        raise ValueError('NBA fixture source unavailable; existing broadcasts left untouched')
    candidates = []
    for c in by_id.values():
        dt = parse_date(c.get('date'))
        if dt and now <= dt < end and c.get('homeTeam') and c.get('awayTeam') and c.get('state') in (None, 'pre') and c.get('statusName') not in ('STATUS_POSTPONED', 'STATUS_CANCELED', 'STATUS_CANCELLED', 'STATUS_DELAYED'):
            candidates.append(c)
    candidates.sort(key=lambda c: c['date'])
    # Manual records first: their source takes precedence in the existing UI.
    for record in manual['games']:
        if not isinstance(record, dict):
            raise ValueError('Each verified game must be an object')
        providers = record.get('providers', [])
        if not isinstance(providers, list) or not providers or any(p not in ALLOWED | set(LABELS) | {'ESPN2'} for p in providers):
            raise ValueError('Each verified game needs recognised providers')
        if not str(record.get('sourceUrl', '')).startswith('https://') or not record.get('checkedAt'):
            raise ValueError('Verified games require sourceUrl (https) and checkedAt')
        if not (record.get('espnEventId') or (record.get('homeTeam') and record.get('awayTeam') and record.get('date'))):
            raise ValueError('Verified games need espnEventId or both teams and ISO date')
        labels = manual_providers(providers)
        if not labels:
            continue
        c = next((c for c in candidates if str(record.get('espnEventId', '')) == c['espnEventId']), None)
        if not c and not record.get('espnEventId'):
            c = match_listing([record['homeTeam'], record['awayTeam']], parse_date(record['date']), candidates, exact=True)
        if c:
            entries.append({**record, **{k:c[k] for k in ('espnEventId','date','homeTeam','awayTeam')},
                            'providers': labels, 'league': 'NBA', 'market': 'AU', 'status': 'verified'})
    smw_rows, smw = [], {}
    try:
        smw_rows = parse_smw(fetch_html(SMW_URL))
        smw = smw_matches(smw_rows, candidates)
    except Exception as exc:
        errors.append(f'Sports Media Watch: {exc}')
    prime_listings, prime = [], []
    try:
        prime_listings = fetch_prime_listings()
        prime = prime_matches(prime_listings, candidates, smw)
    except Exception as exc:
        errors.append(f'Prime Video official schedule: {exc}')
    foxtel_programs = foxtel_live_nba = 0
    fox = {}
    ncaa_listings = []
    for offset in range(8):
        day = local_today + timedelta(days=offset)
        for tag, channel_name in CHANNELS.items():
            try:
                events, url = foxtel_events(tag, day)
                foxtel_programs += len(events)
                for event in events:
                    if ncaa_listing_league(event):
                        ncaa_listings.append((event, url, channel_name))
                    if not is_live_nba_game(event):
                        continue
                    foxtel_live_nba += 1
                    c = match_foxtel(event, candidates)
                    if not c:
                        continue
                    fox[(c['espnEventId'], channel_name)] = make_entry(
                        c, 'ESPN/Disney+', url, now, 'foxtel_epg_team_and_time',
                        channel=channel_name, programTitle=event.get('programTitle'), episodeTitle=event.get('episodeTitle'),
                        broadcastStart=stamp(datetime.fromtimestamp(event['scheduledDate']/1000, timezone.utc)),
                        disneySourceUrl=DISNEY_AU)
            except Exception as exc:
                errors.append(f'Foxtel {channel_name} {day}: {exc}')
    ncaa_verified = collect_ncaa_foxtel(ncaa_listings, now, end, errors)
    entries.extend(fox.values())
    for p in prime:
        c = by_id[p['espnEventId']]
        entries.append(make_entry(c, 'Prime Video', p['sourceUrl'], now, p['verificationMethod'],
                                  rightsSourceUrl=PRIME_RIGHTS, smwSourceUrl=p['smwSourceUrl'],
                                  smwCorroborated=p['smwCorroborated']))
    for c in candidates:
        entries.append(make_entry(c, 'NBA League Pass', LEAGUE_PASS, now, 'nba_international_league_pass_policy'))
    verified = combine_entries(entries)
    verified.sort(key=lambda x: x['date'])
    result = {
        'market': 'AU', 'league': 'NBA', 'updatedAt': stamp(now),
        'verified': verified, 'ncaaVerified': ncaa_verified, 'ncaaStats': {'liveListings': len(ncaa_listings), 'matchedFixtures': len(ncaa_verified)}, 'candidates': candidates, 'primeCandidates': prime, 'errors': errors,
        'primeStats': {'publishedListings': len(prime_listings), 'matchedCandidates': len(prime),
                       'verifiedAustralianGames': len(prime), 'smwCorroborated': sum(p['smwCorroborated'] for p in prime)},
        'smwStats': {'parsedRows': len(smw_rows), 'matchedFixtures': len(smw),
                     'primeListingsMatched': sum(any(normalise(x) in ('prime video','amazon prime video') for x in v) for v in smw.values())},
        'foxtelStats': {'programsFetched': foxtel_programs, 'liveNbaListings': foxtel_live_nba, 'matchedListings': len(fox)},
        'notes': 'AU League Pass policy applies to upcoming NBA fixtures. ESPN/Disney+ requires AU Foxtel live EPG matching or manual evidence. Standard Prime uses NBA published 2026-27 regular-season schedule and Amazon Australia global rights, corroborated by SMW where available; conflicting US listings withheld. No Amazon login or internal API. US ESPN hints are diagnostics only.',
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    temp = OUT.with_suffix('.tmp')
    temp.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    os.replace(temp, OUT)
    print(f'AU broadcasts: {len(verified)} verified games; {len(candidates)} NBA schedule candidates; {len(errors)} fetch warnings')
    print(f'Foxtel: {foxtel_programs} programmes; {foxtel_live_nba} live NBA listings; {len(fox)} matched ESPN channel listings')
    print(f'NCAA: {len(ncaa_listings)} live AU ESPN/ESPN2 listings; {sum(c["league"] == "NCAA MBB" for c in ncaa_verified)} men’s and {sum(c["league"] == "NCAA WBB" for c in ncaa_verified)} women’s fixtures matched')
    print(f'Sports Media Watch: {len(smw_rows)} rows; {len(smw)} matched fixtures')
    print(f'Prime Video: {len(prime_listings)} official listings; {len(prime)} standard Prime fixtures; {sum(p["smwCorroborated"] for p in prime)} corroborated by Sports Media Watch')
    print(f'NBA League Pass: {len(candidates)} upcoming fixtures')
    for error in errors[:8]:
        print('Warning:', error, file=sys.stderr)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'Broadcast collector failed; prior data preserved: {exc}', file=sys.stderr)
        sys.exit(1)
