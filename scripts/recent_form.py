"""Attach each team's recent results and season record from ESPN to the lineup items.

For every item in a league ESPN covers, find the ESPN event (by date and team) and read its
summary page once: `lastFiveGames` gives the team's last results (all competitions), and the
header competitors give the season record plus the home/road record. Nothing is invented — a
match that cannot be found or fetched keeps empty fields.

Fields added to an item (all optional):
  espnEventId     ESPN event id used
  recentForm      {'home': ['W','L','D',...], 'away': [...]}  oldest first, newest last, max 5
  records         {'home': {'record': '4-2', 'sideRecord': '3-0'}, 'away': {...}}
                  record = ESPN season total (soccer is W-D-L, e.g. '6-1-2'); sideRecord = this
                  team's home record when home / road record when away (ESPN gives none for soccer)
  formCheckedAt   when ESPN was read (UTC ISO)

ESPN calls per run: one scoreboard per (league, ESPN date) only for items whose event id is not
known yet, plus one summary per item whose data is older than REFRESH_SECONDS. Values from the
previous snapshot are reused in between, so a 15-minute schedule does not re-read every match.
"""
import re
import time
import unicodedata
from collections import defaultdict, Counter
from html.parser import HTMLParser
from datetime import datetime, timezone
from datetime import timedelta
from zoneinfo import ZoneInfo

ESPN_PATHS = {
    'nba': 'basketball/nba', 'wnba': 'basketball/wnba', 'mlb': 'baseball/mlb', 'nhl': 'hockey/nhl',
    'epl': 'soccer/eng.1', 'championship': 'soccer/eng.2', 'laliga': 'soccer/esp.1',
    'bundesliga': 'soccer/ger.1', 'seriea': 'soccer/ita.1', 'ligue1': 'soccer/fra.1',
    'eredivisie': 'soccer/ned.1', 'jupiler': 'soccer/bel.1', 'primeira': 'soccer/por.1',
    'scottish': 'soccer/sco.1', 'j1': 'soccer/jpn.1', 'mls': 'soccer/usa.1', 'ligamx': 'soccer/mex.1',
    'ucl': 'soccer/uefa.champions', 'uel': 'soccer/uefa.europa', 'uecl': 'soccer/uefa.europa.conf',
    'acle': 'soccer/afc.champions', 'fa_cup': 'soccer/eng.fa', 'efl_cup': 'soccer/eng.league_cup',
    'copa_del_rey': 'soccer/esp.copa_del_rey', 'dfb_pokal': 'soccer/ger.dfb_pokal',
    'coppa_italia': 'soccer/ita.coppa_italia', 'coupe_de_france': 'soccer/fra.coupe_de_france',
    'wcq_afc': 'soccer/fifa.worldq.afc', 'copa_america': 'soccer/conmebol.america',
    'uefa_nl': 'soccer/uefa.nations', 'intl_friendly': 'soccer/fifa.friendly',
    'fifa_world': 'soccer/fifa.world', 'afc_asian_cup': 'soccer/afc.asian.cup',
    'caf_nations': 'soccer/caf.nations', 'uefa_euro': 'soccer/uefa.euro',
    'uefa_u21': 'soccer/uefa.euro_u21', 'super_lig': 'soccer/tur.1',
    'brasileirao': 'soccer/bra.1',
}
REFRESH_SECONDS = 3 * 3600      # form and records only change after a game; 3 hours keeps calls low
KEEP_STALE_SECONDS = 12 * 3600  # if ESPN fails, previous values younger than this are kept (they were read, not guessed)
MAX_CALLS = 900                 # cover the full five-day lineup slate including NHL & mid-tier European/Asian leagues
RESULT = {'W': 'W', 'L': 'L', 'D': 'D', 'T': 'D'}


class _KboRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell, self.inside = [], None, None, False

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell, self.inside = [], True

    def handle_data(self, data):
        if self.inside:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.inside:
            self.row.append(''.join(self.cell).strip())
            self.inside = False
        elif tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def kbo_standings(html):
    """Read regular-season W-L and home/away W-L from KBO's daily team ranking."""
    parser = _KboRows()
    parser.feed(html)
    records = {}
    for row in parser.rows:
        if len(row) < 12 or not row[0].isdigit() or not row[3].isdigit() or not row[4].isdigit():
            continue
        if not re.fullmatch(r'\d+-\d+-\d+', row[10]) or not re.fullmatch(r'\d+-\d+-\d+', row[11]):
            continue
        records[row[1]] = {'record': f'{row[3]}-{row[4]}',
                           'home': '-'.join((row[10].split('-')[0], row[10].split('-')[2])),
                           'away': '-'.join((row[11].split('-')[0], row[11].split('-')[2]))}
    return records


def enrich_kbo_form(payload, previous, fetch_schedule, fetch_standings, now=None, log=print):
    """Use official KBO final scores for last five and official regular-season standings."""
    fixtures = payload.get('domestic', {}).get('kbo', [])
    if not fixtures:
        return {'matches': 0, 'withForm': 0, 'withRecords': 0}
    now = now or datetime.now(timezone.utc)
    previous_by_id = {str(row.get('event', {}).get('id')): row for row in (previous or {}).get('domestic', {}).get('kbo', [])}
    try:
        standings = kbo_standings(fetch_standings('https://www.koreabaseball.com/Record/TeamRank/TeamRankDaily.aspx'))
    except Exception as error:
        log('KBO standings unavailable:', error)
        standings = {}
    boards = {}
    for fixture in fixtures:
        prediction = fixture.get('prediction', {})
        teams = prediction.get('teams', {})
        names = prediction.get('names', {})
        kickoff = datetime.fromisoformat(prediction['kickoff'].replace('Z', '+00:00')).astimezone(ZoneInfo('Asia/Seoul'))
        previous_row = previous_by_id.get(str(fixture.get('event', {}).get('id')), {})
        prior = previous_row.get('prediction', {})
        checked = prior.get('formCheckedAt')
        age = None
        if checked:
            try:
                age = (now - datetime.fromisoformat(checked.replace('Z', '+00:00'))).total_seconds()
            except ValueError:
                pass
        if age is not None and 0 <= age < REFRESH_SECONDS and prior.get('recentForm'):
            prediction['recentForm'] = prior['recentForm']
            prediction['formCheckedAt'] = checked
        else:
            forms = {'home': [], 'away': []}
            for days_back in range(1, 61):
                if all(len(form) >= 5 for form in forms.values()):
                    break
                day = (kickoff.date() - timedelta(days=days_back)).strftime('%Y%m%d')
                if day not in boards:
                    try:
                        boards[day] = fetch_schedule(day)
                    except Exception as error:
                        log('KBO result unavailable:', day, error)
                        boards[day] = []
                for game in reversed(boards[day]):
                    if str(game.get('GAME_STATE_SC')) != '3' or str(game.get('CANCEL_SC_ID')) not in ('0', 'None'):
                        continue
                    try:
                        home, away = int(game['B_SCORE_CN']), int(game['T_SCORE_CN'])
                    except (KeyError, TypeError, ValueError):
                        continue
                    for side, code, score, other in (('home', game.get('HOME_ID'), home, away), ('away', game.get('AWAY_ID'), away, home)):
                        if code == teams.get(side) and len(forms[side]) < 5:
                            forms[side].append('W' if score > other else 'L' if score < other else 'D')
            found = {side: list(reversed(form)) for side, form in forms.items() if form}
            if found:
                prediction['recentForm'] = found
                prediction['formCheckedAt'] = now.isoformat().replace('+00:00', 'Z')
            elif prior.get('recentForm'):
                prediction['recentForm'] = prior['recentForm']
                prediction['formCheckedAt'] = checked
        records = {}
        for side in ('home', 'away'):
            standing = standings.get(names.get(side))
            if standing:
                records[side] = {'record': standing['record'], 'sideRecord': standing[side]}
        if records:
            prediction['records'] = records
        elif prior.get('records'):
            prediction['records'] = prior['records']
    return {'matches': len(fixtures), 'withForm': sum(bool(f['prediction'].get('recentForm')) for f in fixtures),
            'withRecords': sum(bool(f['prediction'].get('records')) for f in fixtures)}
# Lineup-source codes that ESPN spells differently (checked against ESPN scoreboards 2026-11-03)
CODE_ALIASES = {
    'nba': {'GSW': 'GS', 'NYK': 'NY', 'NOP': 'NO', 'SAS': 'SA', 'UTA': 'UTAH', 'WAS': 'WSH', 'PHO': 'PHX', 'BRK': 'BKN'},
    'wnba': {'WAS': 'WSH', 'GSV': 'GS', 'NYL': 'NY', 'LVA': 'LV', 'LAS': 'LA', 'PHO': 'PHX', 'CON': 'CONN'},
    'mlb': {'CWS': 'CHW', 'WAS': 'WSH', 'AZ': 'ARI', 'KCR': 'KC', 'SDP': 'SD', 'SFG': 'SF', 'TBR': 'TB'},
}
NAME_NOISE = {'fc', 'cf', 'sc', 'afc', 'ac', 'ssc', 'club', 'de', 'the', 'cd', 'ud', 'rc', 'sv', 'vfl', 'vfb', 'tsg', 'bv', 'ogc', 'as'}
NAME_ALIASES = {'newyorkredbulls': 'redbullnewyork', 'losangelesfootball': 'lafc', 'losangelesgalaxy': 'lagalaxy',
                'glimt': 'bodoglimt', 'lask': 'lasklinz', 'deportivoalaves': 'alaves',
                'hamburger': 'hamburg', 'monchengladbach': 'borussiamonchengladbach',
                'fsvmainz05': 'mainz', '07elversberg': 'elversberg',
                '1koln': 'cologne', '1899hoffenheim': 'hoffenheim'}


class Blocked(Exception):
    """ESPN answered 403/429 — stop calling for this run."""


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def espn_date(kickoff):
    """ESPN scoreboards are grouped by US Eastern date."""
    moment = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))
    return moment.astimezone(ZoneInfo('America/New_York')).strftime('%Y%m%d')


def name_key(value):
    text = unicodedata.normalize('NFKD', str(value or '')).encode('ascii', 'ignore').decode().lower()
    words = [w for w in re.split(r'[^a-z0-9]+', text) if w and w not in NAME_NOISE]
    key = ''.join(words)
    return NAME_ALIASES.get(key, key)


def item_key(item):
    teams = item.get('teams') or {}
    return (item.get('league'), item.get('kickoff'), teams.get('home'), teams.get('away'))


def side_matches(item, side, competitor):
    team = competitor.get('team') or {}
    wanted = name_key((item.get('names') or {}).get(side))
    if wanted and ESPN_PATHS.get(item.get('league'), '').startswith('soccer/'):
        names = {name_key(team.get(k)) for k in ('displayName', 'shortDisplayName', 'name', 'location')}
        names.discard('')
        return wanted in names
    code = str((item.get('teams') or {}).get(side) or '').upper()
    code = CODE_ALIASES.get(item.get('league'), {}).get(code, code)
    if code and code == str(team.get('abbreviation') or '').upper():
        return True
    return bool(wanted and wanted in {name_key(team.get(k)) for k in ('displayName', 'shortDisplayName', 'name', 'location')})


def match_event(item, events):
    """Return the ESPN event for this item.

    Match both teams and choose the unique closest kickoff. This avoids assigning the wrong
    opponent's record or the first game of a baseball doubleheader."""
    try:
        kickoff = datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00'))
    except (KeyError, TypeError, ValueError):
        return None
    matches = []
    for event in events or []:
        competition = (event.get('competitions') or [{}])[0]
        sides = {c.get('homeAway'): c for c in competition.get('competitors') or []}
        if 'home' not in sides or 'away' not in sides:
            continue
        try:
            start = datetime.fromisoformat(str(event.get('date')).replace('Z', '+00:00'))
        except ValueError:
            continue
        difference = abs((start - kickoff).total_seconds())
        if difference > 3 * 3600:
            continue
        home, away = side_matches(item, 'home', sides['home']), side_matches(item, 'away', sides['away'])
        if home and away:
            matches.append((difference, event))
    matches.sort(key=lambda pair: pair[0])
    return matches[0][1] if matches and (len(matches) == 1 or matches[0][0] < matches[1][0]) else None


def read_summary(summary, kickoff=None):
    """lastFiveGames + header records → {'home': {...}, 'away': {...}} keyed by side."""
    competitors = ((summary.get('header') or {}).get('competitions') or [{}])[0].get('competitors') or []
    by_team = {str((g.get('team') or {}).get('id')): g.get('events') or [] for g in summary.get('lastFiveGames') or []}
    cutoff = datetime.fromisoformat(kickoff.replace('Z', '+00:00')) if kickoff else None
    result = {}
    for competitor in competitors:
        side = competitor.get('homeAway')
        if side not in ('home', 'away'):
            continue
        entry = {}
        games = sorted(by_team.get(str((competitor.get('team') or {}).get('id')), []), key=lambda g: str(g.get('gameDate') or ''))
        if cutoff:
            games = [g for g in games if g.get('gameDate') and datetime.fromisoformat(g['gameDate'].replace('Z', '+00:00')) < cutoff]
        form = [RESULT[g.get('gameResult')] for g in games if g.get('gameResult') in RESULT]
        if form:
            entry['form'] = form[-5:]
        records = {r.get('type'): r.get('summary') for r in competitor.get('record') or [] if r.get('summary')}
        if records.get('total'):
            entry['record'] = str(records['total'])[:40]
        own = records.get('home') if side == 'home' else (records.get('road') or records.get('away'))
        if own:
            entry['sideRecord'] = str(own)[:40]
        if entry:
            result[side] = entry
    return result


def venue_record(schedule, team_id, side, expected_total, kickoff):
    """Count verified completed league games only when they reproduce ESPN's season total."""
    if not re.fullmatch(r'\d+-\d+-\d+', str(expected_total or '')):
        return None
    cutoff = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))

    def compute(events):
        total = {'W': 0, 'D': 0, 'L': 0}
        venue = {'W': 0, 'D': 0, 'L': 0}
        for event in events:
            competition = (event.get('competitions') or [{}])[0]
            if not (competition.get('status') or {}).get('type', {}).get('completed'):
                continue
            try:
                date = datetime.fromisoformat(event['date'].replace('Z', '+00:00'))
                if date >= cutoff:
                    continue
                competitors = competition['competitors']
                own = next(c for c in competitors if str((c.get('team') or {}).get('id')) == str(team_id))
                opponent = next(c for c in competitors if c is not own)
                own_score = float(own['score']['value'])
                other_score = float(opponent['score']['value'])
                if own['homeAway'] not in ('home', 'away'):
                    return None
            except (KeyError, TypeError, ValueError, StopIteration):
                return None
            result = 'W' if own_score > other_score else 'L' if own_score < other_score else 'D'
            total[result] += 1
            if own['homeAway'] == side and not competition.get('neutralSite'):
                venue[result] += 1
        if '-'.join(str(total[key]) for key in ('W', 'D', 'L')) != expected_total:
            return None
        return '-'.join(str(venue[key]) for key in ('W', 'D', 'L'))

    events = schedule.get('events', [])
    direct = compute(events)
    if direct is not None:
        return direct
    # When qualifying/playoff rounds share the same schedule, accept a seasonType subset only if unique.
    by_type = defaultdict(list)
    for event in events:
        st_id = str((event.get('seasonType') or {}).get('id') or '')
        if st_id:
            by_type[st_id].append(event)
    matches = [res for subset in by_type.values() if (res := compute(subset)) is not None]
    if len(set(matches)) == 1:
        return matches[0]
    return None


def enrich_recent_form(payload, previous, fetch_json, now=None, log=print, pause=0.25):
    """Add recentForm/records to payload['items'] in place. Returns counts for the run log."""
    now = now or time.time()
    before = {item_key(item): item for item in (previous or {}).get('items', [])}
    stats = {'items': 0, 'withForm': 0, 'reused': 0, 'scoreboardCalls': 0, 'summaryCalls': 0, 'logoDirectoryCalls': 0, 'notFound': 0, 'failed': 0, 'blocked': False}
    boards = {}
    schedules = {}
    calls = 0

    def get(url):
        nonlocal calls
        if stats['blocked'] or calls >= MAX_CALLS:
            raise Blocked('call ceiling or blocked')
        calls += 1
        if pause:
            time.sleep(pause)
        try:
            return fetch_json(url)
        except Exception as error:
            if re.search(r'\b(403|429)\b', str(error)):
                stats['blocked'] = True
                raise Blocked(str(error))
            raise

    def checked_age(old):
        try:
            return now - datetime.fromisoformat(old['formCheckedAt'].replace('Z', '+00:00')).timestamp()
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    def norm_hex(value):
        raw = str(value or '').strip().lstrip('#')
        return ('#' + raw.lower()) if re.fullmatch(r'[0-9a-fA-F]{6}', raw) else ''

    def extract_colors(competitors):
        colors, alt_colors = {}, {}
        for side in ('home', 'away'):
            team = (next((c for c in competitors if c.get('homeAway') == side), {}).get('team') or {})
            c = norm_hex(team.get('color'))
            a = norm_hex(team.get('alternateColor'))
            if c:
                colors[side] = c
            if a:
                alt_colors[side] = a
        return colors, alt_colors

    def keep_previous(item, old, limit):
        age = checked_age(old) if old else None
        if age is None or age > limit:
            return False
        for field in ('espnEventId', 'recentForm', 'records', 'formCheckedAt', 'venueCheckedAt', 'logos', 'colors', 'altColors'):
            if old.get(field) is not None:
                item[field] = old[field]
        return True

    for item in payload.get('items', []):
        path = ESPN_PATHS.get(item.get('league'))
        if not path:
            continue
        stats['items'] += 1
        old = before.get(item_key(item))
        known_logos = {**((old or {}).get('logos') or {}), **(item.get('logos') or {})}
        needs_logos = not all(known_logos.get(side) for side in ('home', 'away')) and (checked_age(old) is None or checked_age(old) > REFRESH_SECONDS)
        needs_venue = bool(path.startswith('soccer/') and old and not old.get('venueCheckedAt') and any(
            (old.get('records') or {}).get(side, {}).get('record') and not old['records'][side].get('sideRecord')
            for side in ('home', 'away')))
        if not needs_logos and not needs_venue and keep_previous(item, old, REFRESH_SECONDS):
            stats['reused'] += 1
        else:
            try:
                event_id = item.get('espnEventId') or (old or {}).get('espnEventId')
                event = None
                if not event_id or needs_logos:
                    board_key = (path, espn_date(item['kickoff']))
                    if board_key not in boards:
                        boards[board_key] = get(f'https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard?dates={board_key[1]}&limit=500').get('events', [])
                        stats['scoreboardCalls'] += 1
                    event = match_event(item, boards[board_key])
                    event_id = event and str(event.get('id'))
                if event:
                    competitors = (event.get('competitions') or [{}])[0].get('competitors') or []
                    logos = {side: (next((c for c in competitors if c.get('homeAway') == side), {}).get('team') or {}).get('logo') for side in ('home', 'away')}
                    item['logos'] = {**known_logos, **{side: logo for side, logo in logos.items() if logo}}
                    ev_colors, ev_alt = extract_colors(competitors)
                    if ev_colors:
                        item['colors'] = {**((old or {}).get('colors') or {}), **(item.get('colors') or {}), **ev_colors}
                    if ev_alt:
                        item['altColors'] = {**((old or {}).get('altColors') or {}), **(item.get('altColors') or {}), **ev_alt}
                if not event_id:
                    stats['notFound'] += 1
                    keep_previous(item, old, KEEP_STALE_SECONDS)
                elif old and not needs_venue and checked_age(old) is not None and checked_age(old) <= REFRESH_SECONDS:
                    current_logos = item.get('logos')
                    keep_previous(item, old, REFRESH_SECONDS)
                    item['logos'] = {**(item.get('logos') or {}), **(current_logos or {})}
                    item['espnEventId'] = event_id
                    stats['reused'] += 1
                else:
                    summary = get(f'https://site.api.espn.com/apis/site/v2/sports/{path}/summary?event={event_id}')
                    stats['summaryCalls'] += 1
                    sum_comps = ((summary.get('header') or {}).get('competitions') or [{}])[0].get('competitors') or []
                    sum_colors, sum_alt = extract_colors(sum_comps)
                    if sum_colors:
                        item['colors'] = {**((old or {}).get('colors') or {}), **(item.get('colors') or {}), **sum_colors}
                    if sum_alt:
                        item['altColors'] = {**((old or {}).get('altColors') or {}), **(item.get('altColors') or {}), **sum_alt}
                    sides = read_summary(summary, item['kickoff'])
                    item['espnEventId'] = event_id
                    item['formCheckedAt'] = datetime.fromtimestamp(now, timezone.utc).isoformat().replace('+00:00', 'Z')
                    form = {side: v['form'] for side, v in sides.items() if v.get('form')}
                    records = {side: {k: v[k] for k in ('record', 'sideRecord') if v.get(k)} for side, v in sides.items() if v.get('record') or v.get('sideRecord')}
                    old_venue = (old or {}).get('venueCheckedAt')
                    try:
                        venue_age = now - datetime.fromisoformat(old_venue.replace('Z', '+00:00')).timestamp()
                    except (AttributeError, ValueError):
                        venue_age = None
                    if venue_age is not None and 0 <= venue_age < 12 * 3600:
                        item['venueCheckedAt'] = old_venue
                    if path.startswith('soccer/') and summary.get('header', {}).get('season', {}).get('year'):
                        competitors = ((summary.get('header') or {}).get('competitions') or [{}])[0].get('competitors') or []
                        season = summary['header']['season']['year']
                        for side in ('home', 'away'):
                            if not records.get(side, {}).get('record') or records[side].get('sideRecord'):
                                continue
                            old_record = ((old or {}).get('records') or {}).get(side) or {}
                            if (venue_age is not None and 0 <= venue_age < 12 * 3600
                                    and old_record.get('record') == records[side]['record'] and old_record.get('sideRecord')):
                                records[side]['sideRecord'] = old_record['sideRecord']
                                continue
                            team = next((c.get('team') or {} for c in competitors if c.get('homeAway') == side), {})
                            team_id = team.get('id')
                            if not team_id:
                                continue
                            key = (path, str(team_id), season)
                            if key not in schedules:
                                if calls >= MAX_CALLS - 10:
                                    continue
                                item['venueCheckedAt'] = now_iso()
                                try:
                                    schedules[key] = get(f'https://site.api.espn.com/apis/site/v2/sports/{path}/teams/{team_id}/schedule?season={season}')
                                except Exception:
                                    continue
                            else:
                                item['venueCheckedAt'] = now_iso()
                            record = venue_record(schedules[key], team_id, side, records[side]['record'], item['kickoff'])
                            if record:
                                records[side]['sideRecord'] = record
                    if form:
                        item['recentForm'] = form
                    if records:
                        item['records'] = records
            except Blocked:
                keep_previous(item, old, KEEP_STALE_SECONDS)
            except Exception as error:
                stats['failed'] += 1
                log('recent form', item.get('league'), item.get('kickoff'), 'failed:', error)
                keep_previous(item, old, KEEP_STALE_SECONDS)
        if item.get('recentForm'):
            stats['withForm'] += 1
    # Some valid fixtures are absent from ESPN scoreboards. Match their clubs in ESPN's team directory.
    missing = {}
    for item in payload.get('items', []):
        path = ESPN_PATHS.get(item.get('league'), '')
        if (path.startswith('soccer/') or path == 'hockey/nhl') and any(not (item.get('logos') or {}).get(side) for side in ('home', 'away')):
            missing.setdefault(path, []).append(item)
    for path, items in missing.items():
        try:
            directory = get(f'https://site.api.espn.com/apis/site/v2/sports/{path}/teams?limit=500')
            stats['logoDirectoryCalls'] += 1
            teams = [entry.get('team') or {} for sport in directory.get('sports', [])
                     for league in sport.get('leagues', []) for entry in league.get('teams', [])]
            for item in items:
                for side in ('home', 'away'):
                    if (item.get('logos') or {}).get(side):
                        continue
                    wanted = name_key((item.get('names') or {}).get(side))
                    code = str((item.get('teams') or {}).get(side) or '').upper()
                    matches = [team for team in teams if (wanted and wanted in {name_key(team.get(k)) for k in ('displayName', 'shortDisplayName', 'name', 'location')})
                               or (path == 'hockey/nhl' and code and code == str(team.get('abbreviation') or '').upper())]
                    if len(matches) == 1:
                        team = matches[0]
                        logo = team.get('logo') or next((value.get('href') for value in team.get('logos', []) if 'default' in value.get('rel', [])), None)
                        if logo:
                            item.setdefault('logos', {})[side] = logo
        except Blocked:
            break
        except Exception as error:
            stats['failed'] += 1
            log('logo directory', path, 'failed:', error)
    # Playoff summaries omit regular-season totals; the league standings still publishes them.
    mls_years = {datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00')).year
                 for item in payload.get('items', []) if item.get('league') == 'mls' and
                 any(not (item.get('records') or {}).get(side, {}).get('record') for side in ('home', 'away'))}
    for year in mls_years:
        try:
            standing = get(f'https://site.api.espn.com/apis/v2/sports/soccer/usa.1/standings?season={year}')
            entries = [entry for group in standing.get('children', [])
                       for entry in (group.get('standings') or {}).get('entries', [])]
            season = get(f'https://site.api.espn.com/apis/site/v2/sports/soccer/usa.1/scoreboard?dates={year}&limit=1000')
            results = defaultdict(Counter)
            for event in season.get('events', []):
                if event.get('season', {}).get('slug') != 'regular-season' or not event.get('status', {}).get('type', {}).get('completed'):
                    continue
                competitors = (event.get('competitions') or [{}])[0].get('competitors') or []
                if len(competitors) != 2:
                    continue
                try:
                    scores = [float(competitor['score'] if not isinstance(competitor['score'], dict)
                                    else competitor['score']['value']) for competitor in competitors]
                except (KeyError, TypeError, ValueError):
                    continue
                for competitor, own, opponent in zip(competitors, scores, scores[::-1]):
                    team_id = str((competitor.get('team') or {}).get('id') or '')
                    venue = competitor.get('homeAway')
                    if not team_id or venue not in ('home', 'away'):
                        continue
                    result = 'W' if own > opponent else 'L' if own < opponent else 'D'
                    results[team_id][result] += 1
                    results[team_id][venue + result] += 1
            for item in payload.get('items', []):
                if item.get('league') != 'mls' or not item['kickoff'].startswith(str(year)):
                    continue
                for side in ('home', 'away'):
                    if (item.get('records') or {}).get(side, {}).get('record'):
                        continue
                    matches = [entry for entry in entries if side_matches(item, side, {'team': entry.get('team') or {}})]
                    if len(matches) != 1:
                        continue
                    overall = next((stat.get('displayValue') for stat in matches[0].get('stats', [])
                                    if stat.get('name') == 'overall'), None)
                    if overall and re.fullmatch(r'\d+-\d+-\d+', overall):
                        record = item.setdefault('records', {}).setdefault(side, {})
                        record['record'] = overall
                        counts = results[str((matches[0].get('team') or {}).get('id') or '')]
                        if overall == f"{counts['W']}-{counts['D']}-{counts['L']}":
                            record['sideRecord'] = '-'.join(str(counts[side + result]) for result in ('W', 'D', 'L'))
        except Blocked:
            break
        except Exception as error:
            stats['failed'] += 1
            log('MLS standings', year, 'failed:', error)
    # Liga MX playoff (Liguilla) summaries also omit regular-season totals; read tournament standings + team schedule.
    ligamx_seasons = set()
    for item in payload.get('items', []):
        if item.get('league') != 'ligamx':
            continue
        if not any(not (item.get('records') or {}).get(side, {}).get('record')
                   or not (item.get('records') or {}).get(side, {}).get('sideRecord')
                   for side in ('home', 'away')):
            continue
        try:
            dt = datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00'))
        except (KeyError, TypeError, ValueError):
            continue
        ligamx_seasons.add(dt.year if dt.month >= 7 else dt.year - 1)
    for season_year in sorted(ligamx_seasons):
        try:
            standing = get(f'https://site.api.espn.com/apis/v2/sports/soccer/mex.1/standings?season={season_year}')
            children = [group for group in standing.get('children', []) if (group.get('standings') or {}).get('entries')]
            entries = (children[-1].get('standings') or {}).get('entries', []) if children else []
            if not entries:
                continue
            for item in payload.get('items', []):
                if item.get('league') != 'ligamx':
                    continue
                try:
                    dt = datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00'))
                except (KeyError, TypeError, ValueError):
                    continue
                if (dt.year if dt.month >= 7 else dt.year - 1) != season_year:
                    continue
                for side in ('home', 'away'):
                    existing_rec = (item.get('records') or {}).get(side) or {}
                    if existing_rec.get('record') and existing_rec.get('sideRecord'):
                        continue
                    matches = [entry for entry in entries if side_matches(item, side, {'team': entry.get('team') or {}})]
                    if len(matches) != 1:
                        continue
                    entry = matches[0]
                    overall = existing_rec.get('record') or next(
                        (stat.get('displayValue') for stat in entry.get('stats', []) if stat.get('name') == 'overall'),
                        None,
                    )
                    if not (overall and re.fullmatch(r'\d+-\d+-\d+', overall)):
                        continue
                    record = item.setdefault('records', {}).setdefault(side, {})
                    record['record'] = overall
                    if record.get('sideRecord'):
                        continue
                    team_id = str((entry.get('team') or {}).get('id') or '')
                    if not team_id:
                        continue
                    key = ('soccer/mex.1', team_id, season_year)
                    if key not in schedules:
                        if calls >= MAX_CALLS - 10:
                            continue
                        try:
                            schedules[key] = get(f'https://site.api.espn.com/apis/site/v2/sports/soccer/mex.1/teams/{team_id}/schedule?season={season_year}')
                        except Exception:
                            continue
                    regular_events = [
                        ev for ev in schedules[key].get('events', [])
                        if str((ev.get('seasonType') or {}).get('id') or '1') == '1'
                    ]
                    venue = venue_record({'events': regular_events}, team_id, side, overall, item['kickoff'])
                    if venue:
                        record['sideRecord'] = venue
        except Blocked:
            break
        except Exception as error:
            stats['failed'] += 1
            log('Liga MX standings', season_year, 'failed:', error)
    return stats


def refresh_match_status(payload, fetch_json, now=None, log=print):
    """Check live ESPN events by scoreboard; one request per league and game day."""
    now = now or time.time()
    boards = {}
    checked = 0
    for item in payload.get('items', []):
        path, event_id = ESPN_PATHS.get(item.get('league')), str(item.get('espnEventId') or '')
        if not path or not event_id:
            continue
        kickoff = datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00')).timestamp()
        if not kickoff - 900 <= now <= kickoff + 12 * 3600:
            continue
        key = path, espn_date(item['kickoff'])
        if key not in boards:
            try:
                board = fetch_json(f'https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard?dates={key[1]}&limit=500')
                boards[key] = {str(event.get('id')): event for event in board.get('events', [])}
            except Exception as error:
                boards[key] = {}
                log('match status unavailable:', path, key[1], error)
        event = boards[key].get(event_id)
        status = (event or {}).get('status', {}).get('type', {})
        if status.get('completed') or status.get('state') == 'post':
            item['matchStatus'] = 'finished'
        elif status.get('state') == 'in':
            item['matchStatus'] = 'live'
        elif status.get('state') == 'pre':
            item['matchStatus'] = 'scheduled'
        checked += bool(status)
    return {'boards': len(boards), 'checked': checked}


def enrich_confirmed_lineups(payload, fetch_json, now=None, log=print):
    """Upgrade near-kickoff/live ESPN soccer & NBA matches to official confirmed starters."""
    now = now or time.time()
    upgraded = 0
    checked = 0
    for item in payload.get('items', []):
        path, event_id = ESPN_PATHS.get(item.get('league')), str(item.get('espnEventId') or '')
        if not path or not event_id:
            continue
        if not (path.startswith('soccer/') or path in ('basketball/nba', 'hockey/nhl')):
            continue
        statuses = item.setdefault('statuses', {})
        benches = item.setdefault('benches', {})
        is_soccer = path.startswith('soccer/')
        if statuses.get('home') == 'confirmed' and statuses.get('away') == 'confirmed':
            if not is_soccer or (benches.get('home') and benches.get('away')):
                continue
        try:
            kickoff = datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00')).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if not kickoff - 5400 <= now <= kickoff + 4 * 3600:
            continue
        checked += 1
        try:
            summary = fetch_json(f'https://site.api.espn.com/apis/site/v2/sports/{path}/summary?event={event_id}')
        except Exception as error:
            log('confirmed lineup summary unavailable:', path, event_id, error)
            continue
        lineups = item.setdefault('lineups', {})
        changed_any = False
        if is_soccer:
            roster_by_side = {entry.get('homeAway'): entry for entry in (summary.get('rosters') or []) if isinstance(entry, dict)}
            for side in ('home', 'away'):
                roster_rows = roster_by_side.get(side, {}).get('roster') or []
                starters = [row for row in roster_rows if row.get('starter') is True]
                parsed = [
                    {'name': (row.get('athlete') or {}).get('displayName', ''),
                     'position': (row.get('position') or {}).get('abbreviation', ''),
                     'number': str(row.get('jersey') or ''),
                     'flag': ''}
                    for row in starters if (row.get('athlete') or {}).get('displayName')
                ]
                if statuses.get(side) != 'confirmed' and len(parsed) == 11:
                    lineups[side] = parsed
                    statuses[side] = 'confirmed'
                    changed_any = True
                if (statuses.get(side) == 'confirmed' or len(parsed) == 11) and not benches.get(side):
                    subs = [row for row in roster_rows if row.get('starter') is False]
                    parsed_bench = [
                        {'name': (row.get('athlete') or {}).get('displayName', ''),
                         'position': (row.get('position') or {}).get('abbreviation', ''),
                         'number': str(row.get('jersey') or ''),
                         'flag': ''}
                        for row in subs if (row.get('athlete') or {}).get('displayName')
                    ]
                    if parsed_bench:
                        benches[side] = parsed_bench
                        changed_any = True
        elif path == 'basketball/nba':
            comp = ((summary.get('header') or {}).get('competitions') or [{}])[0]
            id_to_side = {str((c.get('team') or {}).get('id') or ''): c.get('homeAway')
                          for c in (comp.get('competitors') or []) if isinstance(c, dict)}
            for team_box in (summary.get('boxscore', {}).get('players') or []):
                side = id_to_side.get(str((team_box.get('team') or {}).get('id') or ''))
                if side not in ('home', 'away') or statuses.get(side) == 'confirmed':
                    continue
                athletes = ((team_box.get('statistics') or [{}])[0]).get('athletes') or []
                starters = [row for row in athletes if row.get('starter') is True]
                parsed = [
                    {'name': (row.get('athlete') or {}).get('displayName', ''),
                     'position': ((row.get('athlete') or {}).get('position') or {}).get('abbreviation', ''),
                     'flag': ''}
                    for row in starters if (row.get('athlete') or {}).get('displayName')
                ]
                if len(parsed) == 5:
                    lineups[side] = parsed
                    statuses[side] = 'confirmed'
                    changed_any = True
        elif path == 'hockey/nhl':
            comp = ((summary.get('header') or {}).get('competitions') or [{}])[0]
            state = ((comp.get('status') or {}).get('type') or {}).get('state')
            if state in ('in', 'post'):
                id_to_side = {str((c.get('team') or {}).get('id') or ''): c.get('homeAway')
                              for c in (comp.get('competitors') or []) if isinstance(c, dict)}
                for team_box in (summary.get('boxscore', {}).get('players') or []):
                    side = id_to_side.get(str((team_box.get('team') or {}).get('id') or ''))
                    if side not in ('home', 'away') or statuses.get(side) == 'confirmed':
                        continue
                    groups = {g.get('name'): [
                        (row.get('athlete') or {}).get('displayName', '').strip()
                        for row in (g.get('athletes') or [])
                        if (row.get('athlete') or {}).get('displayName')
                    ] for g in (team_box.get('statistics') or []) if isinstance(g, dict)}
                    fwds, defs, goals = groups.get('forwards', []), groups.get('defenses', []), groups.get('goalies', [])
                    if len(fwds) >= 3 and len(defs) >= 2 and len(goals) >= 1:
                        prev = [str(p.get('name') or '').strip() for p in (lineups.get(side) or [])]
                        def pick_active(pool, preferred, count):
                            chosen = [n for n in preferred if n in pool][:count]
                            for n in pool:
                                if len(chosen) >= count:
                                    break
                                if n not in chosen:
                                    chosen.append(n)
                            return chosen[:count]
                        selected = pick_active(fwds, prev[:3], 3) + pick_active(defs, prev[3:5], 2) + pick_active(goals, prev[5:6], 1)
                        if len(selected) == 6:
                            lineups[side] = [{'name': name, 'position': '', 'flag': ''} for name in selected]
                            statuses[side] = 'confirmed'
                            changed_any = True
        if changed_any:
            upgraded += 1
            if statuses.get('home') == 'confirmed' and statuses.get('away') == 'confirmed':
                item['note'] = ''
    return {'checked': checked, 'upgraded': upgraded}


def _short_group_prefix(league, group_name):
    """Map ESPN conference/league group name to a short Korean prefix for multi-conference leagues."""
    if league not in ('nba', 'wnba', 'nhl', 'mls', 'mlb'):
        return ''
    name = str(group_name or '').strip()
    low = name.lower()
    if 'eastern' in low or 'east' == low:
        return '동부 '
    if 'western' in low or 'west' == low:
        return '서부 '
    if 'american league' in low or low == 'al':
        return 'AL '
    if 'national league' in low or low == 'nl':
        return 'NL '
    return ''


def _collect_espn_standing_entries(node, league, prefix=''):
    """Flatten ESPN standings tree into (team_dict, rank_label) pairs."""
    out = []
    if not isinstance(node, dict):
        return out
    cur_prefix = _short_group_prefix(league, node.get('name') or node.get('abbreviation')) or prefix
    entries = (node.get('standings') or {}).get('entries') or []
    if entries:
        # Sort entries by explicit rank/playoffSeed when present; otherwise keep ESPN order.
        def _rank_num(entry):
            for stat_name in ('rank', 'playoffSeed', 'seed'):
                for s in entry.get('stats') or []:
                    if s.get('name') == stat_name:
                        try:
                            val = int(float(s.get('value') if s.get('value') is not None else s.get('displayValue')))
                            if 1 <= val <= 99:
                                return val
                        except (TypeError, ValueError):
                            pass
            return None
        for idx, entry in enumerate(entries, start=1):
            team = entry.get('team') or {}
            num = _rank_num(entry) or idx
            out.append((team, f'{cur_prefix}{num}위'))
    for child in node.get('children') or []:
        out.extend(_collect_espn_standing_entries(child, league, cur_prefix))
    return out


def _scorebase_ranks_from_html(page):
    """Extract team -> 'N위' map from a Scorebase league standings table."""
    import html as _html
    table = re.search(r'팀 통계</h2>.*?<table[^>]*>(.*?)</table>', page or '', re.S)
    if not table:
        return {}
    rows = re.findall(r'<tr[^>]*>(.*?)</tr>', table.group(1), re.S)
    ranks = {}
    for pos, row in enumerate(rows[1:], start=1):
        name = re.search(r'<a\b[^>]*>(.*?)</a>', row, re.S)
        if not name:
            continue
        raw = _html.unescape(re.sub(r'<[^>]+>', '', name.group(1))).strip()
        m_num = re.match(r'^(\d+)\s*(.+)$', raw)
        num = int(m_num.group(1)) if m_num else pos
        team = (m_num.group(2) if m_num else raw).strip()
        if team and 1 <= num <= 99:
            ranks[team] = f'{num}위'
    return ranks


def _kovo_ranks_from_schedule(fetch_json):
    """Compute official V-League men/women standings ('1위'..'7위') from KOVO regular-season results."""
    now = datetime.now(ZoneInfo('Asia/Seoul'))
    season_year = now.year if now.month >= 7 else now.year - 1
    season_payload = fetch_json('https://user-api.kovo.co.kr/stat/season-list?gcode=001')
    season = next((item for item in (season_payload.get('payload') or [])
                   if str(item.get('ryear') or '').startswith(f'{season_year}-')), None)
    if not season:
        return {}
    schedule = fetch_json(
        f"https://user-api.kovo.co.kr/stat/game-schedule?gcode=001&seasonCode={season['seasonCode']}&leagueCode=201"
    )
    men_keys = ('대한항공', '삼성화재', 'KB손해보험', '현대캐피탈', '한국전력', 'OK저축은행', '우리카드')
    women_keys = ('현대건설', '한국도로공사', '정관장', '흥국생명', 'GS칼텍스', 'IBK기업은행', 'SOOP', '페퍼저축은행')
    def _canon(name):
        t = str(name or '').strip()
        for k in men_keys + women_keys:
            if k in t:
                return '페퍼저축은행' if k == 'SOOP' else k
        return t
    stats_by_div = {'men': {}, 'women': {}}
    for row in (schedule.get('payload') or {}).get('content') or []:
        if row.get('result') not in ('W', 'L'):
            continue
        try:
            hs, as_ = int(row['hspoint']), int(row['aspoint'])
        except (KeyError, TypeError, ValueError):
            continue
        if hs == as_:
            continue
        h, a = _canon(row.get('hname')), _canon(row.get('aname'))
        div = 'men' if h in men_keys else ('women' if h in women_keys or h == '페퍼저축은행' else '')
        if not div:
            continue
        bucket = stats_by_div[div]
        for team, own, opp in ((h, hs, as_), (a, as_, hs)):
            rec = bucket.setdefault(team, {'pts': 0, 'w': 0, 'sw': 0, 'sl': 0})
            rec['sw'] += own
            rec['sl'] += opp
            if own > opp:
                rec['w'] += 1
                rec['pts'] += 3 if opp <= 1 else 2
            elif own == 2:
                rec['pts'] += 1
    ranks = {}
    for div, bucket in stats_by_div.items():
        ordered = sorted(
            bucket.items(),
            key=lambda kv: (-kv[1]['pts'], -kv[1]['w'], -(kv[1]['sw'] / max(1, kv[1]['sl'])), kv[0]),
        )
        for idx, (team, _) in enumerate(ordered, start=1):
            ranks[team] = f'{idx}위'
            if team == '페퍼저축은행':
                ranks['SOOP'] = f'{idx}위'
    return ranks


def _khl_ranks_from_tables(fetch_json, now=None):
    """Read official KHL regular-season conference ranks ('서부 1위', '동부 1위', ...) from KHL mobile API."""
    today = (now or datetime.now(ZoneInfo('Asia/Seoul'))).date()
    season = f'{today.year}/{today.year + 1}' if today.month >= 7 else f'{today.year - 1}/{today.year}'
    tables = fetch_json('https://khl.api.webcaster.pro/api/khl_mobile/tables_v2.json?locale=en')
    stage = next(
        (st for yr in (tables if isinstance(tables, list) else []) if yr.get('season') == season
         for st in (yr.get('stages') or []) if st.get('type') == 'regular'),
        None,
    )
    if not stage:
        return {}
    conf_counts = {'west': 0, 'east': 0}
    ranks = {}
    for idx, row in enumerate(stage.get('regular') or [], start=1):
        name = str(row.get('name') or '').strip()
        if not name:
            continue
        ckey = str(row.get('conference_key') or '').strip().lower()
        if ckey in conf_counts:
            conf_counts[ckey] += 1
            prefix = '서부 ' if ckey == 'west' else '동부 '
            ranks[name] = f'{prefix}{conf_counts[ckey]}위'
        else:
            ranks[name] = f'{idx}위'
    return ranks


def _wkbl_ranks_from_ajax_html(page):
    """Parse official WKBL ajax_team_rank.asp table rows into {team_name: 'N위'}."""
    import html as _html
    ranks = {}
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', page or '', re.S):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        if len(cells) < 2:
            continue
        num_txt = _html.unescape(re.sub(r'<[^>]+>', '', cells[0])).strip()
        if not num_txt.isdigit():
            continue
        num = int(num_txt)
        m_kr = re.search(r'data-kr="([^"]+)"', cells[1])
        team = _html.unescape(m_kr.group(1) if m_kr else re.sub(r'<[^>]+>', '', cells[1])).strip()
        if team and 1 <= num <= 20:
            ranks[team] = f'{num}위'
    return ranks


def _wkbl_ranks_from_official(fetch_text):
    """Fetch current-season official WKBL team standings via wkbl.or.kr AJAX endpoint."""
    import urllib.parse
    import urllib.request
    landing = fetch_text('https://www.wkbl.or.kr/game/team_rank.asp')
    m = re.search(r"fnTeamRank\(\s*'([^']+)'", landing or '')
    if not m:
        return {}
    body = urllib.parse.urlencode({'season_gu': m.group(1), 'gun': '1'}).encode('utf-8')
    req = urllib.request.Request(
        'https://www.wkbl.or.kr/game/ajax/ajax_team_rank.asp',
        data=body,
        headers={
            'User-Agent': 'Mozilla/5.0',
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'Referer': 'https://www.wkbl.or.kr/game/team_rank.asp',
            'X-Requested-With': 'XMLHttpRequest',
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        ajax_html = resp.read().decode('utf-8', 'ignore')
    return _wkbl_ranks_from_ajax_html(ajax_html)


def _kbo_ranks_from_html(html_text):
    """Read official daily team rank ('1위'..'10위') from KBO TeamRankDaily.aspx."""
    parser = _KboRows()
    parser.feed(html_text or '')
    ranks = {}
    for row in parser.rows:
        if len(row) >= 5 and row[0].isdigit() and row[1] and row[3].isdigit() and row[4].isdigit():
            num = int(row[0])
            if 1 <= num <= 20:
                ranks[row[1].strip()] = f'{num}위'
    return ranks


def enrich_standings_ranks(payload, fetch_json, fetch_text=None, log=print):
    """Attach official current-season league standing ('1위', '동부 3위', etc.) to every team across all sports."""
    stats = {'leagues': 0, 'teams': 0, 'failed': 0}

    # 1) ESPN leagues (football, basketball, baseball, hockey) — 1 standings call per active league
    espn_leagues = sorted({
        item.get('league') for item in payload.get('items', [])
        if item.get('league') in ESPN_PATHS
    })
    for league in espn_leagues:
        path = ESPN_PATHS[league]
        try:
            data = fetch_json(f'https://site.web.api.espn.com/apis/v2/sports/{path}/standings')
            pairs = _collect_espn_standing_entries(data, league)
            if not pairs:
                continue
            stats['leagues'] += 1
            for item in payload.get('items', []):
                if item.get('league') != league:
                    continue
                for side in ('home', 'away'):
                    matched = [rank_lbl for team_dict, rank_lbl in pairs
                               if side_matches(item, side, {'team': team_dict})]
                    if len(matched) == 1:
                        item.setdefault('records', {}).setdefault(side, {})['rank'] = matched[0]
                        stats['teams'] += 1
        except Exception as error:
            stats['failed'] += 1
            log('standings rank', league, 'unavailable:', error)

    domestic = payload.get('domestic') or {}

    def _apply_domestic_map(league_key, rank_map):
        if not rank_map:
            return
        stats['leagues'] += 1
        norm_map = {str(k).strip(): v for k, v in rank_map.items() if k and v}
        compact_map = {re.sub(r'\s+', '', k): v for k, v in norm_map.items()}
        for entry in domestic.get(league_key) or []:
            pred = entry.get('prediction') or {}
            names = pred.get('names') or pred.get('teams') or {}
            for side in ('home', 'away'):
                tname = str(names.get(side) or '').strip()
                if not tname:
                    continue
                tcompact = re.sub(r'\s+', '', tname)
                hit = norm_map.get(tname) or compact_map.get(tcompact)
                if not hit:
                    for rk_name, rk_val in compact_map.items():
                        if len(rk_name) >= 2 and (rk_name in tcompact or tcompact in rk_name):
                            hit = rk_val
                            break
                if hit:
                    pred.setdefault('records', {}).setdefault(side, {})['rank'] = hit
                    stats['teams'] += 1

    # 2) KBL official ranking API
    if domestic.get('kbl'):
        try:
            import urllib.request
            req = urllib.request.Request('https://api.kbl.or.kr/league/rank/team', headers={
                'User-Agent': 'Mozilla/5.0', 'Origin': 'https://kbl.or.kr', 'Channel': 'WEB',
                'TeamCode': 'XX', 'lang': 'ko', 'X-Requested-With': 'XMLHttpRequest'})
            with urllib.request.urlopen(req, timeout=15) as resp:
                import json as _json
                rows = _json.load(resp)
            kbl_map = {}
            for idx, row in enumerate(rows if isinstance(rows, list) else [], start=1):
                name = str(row.get('tname') or '').strip()
                rnum = row.get('rank') or row.get('ranking') or idx
                try:
                    rnum = int(rnum)
                except (TypeError, ValueError):
                    rnum = idx
                if name and 1 <= rnum <= 20:
                    kbl_map[name] = f'{rnum}위'
            _apply_domestic_map('kbl', kbl_map)
        except Exception as error:
            stats['failed'] += 1
            log('standings rank kbl unavailable:', error)

    # 3) KOVO V-League (men & women) official regular-season schedule standings
    if domestic.get('kovo'):
        try:
            _apply_domestic_map('kovo', _kovo_ranks_from_schedule(fetch_json))
        except Exception as error:
            stats['failed'] += 1
            log('standings rank kovo unavailable:', error)

    # 4) K League 1 & 2 via FotMob official table
    for kl_key, fotmob_id in (('kleague1', 9080), ('kleague2', 9116)):
        if not domestic.get(kl_key):
            continue
        try:
            fm = fetch_json(f'https://www.fotmob.com/api/leagues?id={fotmob_id}')
            tables = fm.get('table') or []
            rows = (((tables[0].get('data') or {}).get('table') or {}).get('all') or []) if tables else []
            kl_map = {}
            for idx, r in enumerate(rows, start=1):
                name = str(r.get('name') or r.get('shortName') or '').strip()
                num = r.get('idx') or idx
                if name and isinstance(num, int) and 1 <= num <= 30:
                    kl_map[name] = f'{num}위'
            _apply_domestic_map(kl_key, kl_map)
        except Exception as error:
            stats['failed'] += 1
            log('standings rank', kl_key, 'unavailable:', error)

    # 5) KHL official mobile standings API (East/West conference ranks)
    if domestic.get('khl'):
        try:
            _apply_domestic_map('khl', _khl_ranks_from_tables(fetch_json))
        except Exception as error:
            stats['failed'] += 1
            log('standings rank khl unavailable:', error)

    # 6) WKBL official team rank AJAX endpoint
    if domestic.get('wkbl') and fetch_text:
        try:
            _apply_domestic_map('wkbl', _wkbl_ranks_from_official(fetch_text))
        except Exception as error:
            stats['failed'] += 1
            log('standings rank wkbl unavailable:', error)

    # 7) KBO official daily team rank page
    if domestic.get('kbo') and fetch_text:
        try:
            page = fetch_text('https://www.koreabaseball.com/Record/TeamRank/TeamRankDaily.aspx')
            _apply_domestic_map('kbo', _kbo_ranks_from_html(page))
        except Exception as error:
            stats['failed'] += 1
            log('standings rank kbo unavailable:', error)

    # 8) NPB via Scorebase standings (when active)
    if domestic.get('npb') and fetch_text:
        try:
            page = fetch_text('https://www.scorebase.kr/leagues/NPB')
            _apply_domestic_map('npb', _scorebase_ranks_from_html(page))
        except Exception as error:
            stats['failed'] += 1
            log('standings rank npb unavailable:', error)

    return stats
