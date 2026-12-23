#!/usr/bin/env python3
"""Publish verified ESPN finals for automatic Nude TV prediction settlement."""
import json
import html
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from recent_form import ESPN_PATHS

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://site.api.espn.com/apis/site/v2/sports/'


def fetch(url, headers=None):
    request = urllib.request.Request(url, headers={'User-Agent': 'sports-lineups-results/1.0', 'Accept': 'application/json', **(headers or {})})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def fetch_text(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 sports-lineups-results/1.0'})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode('utf-8', 'replace')


def text(value):
    return html.unescape(re.sub(r'<[^>]+>', ' ', value)).strip()


def parse_kbl_results(payload, start, now, checked_at):
    """Accept only ended regular-season games with an official ID and valid final score."""
    if isinstance(payload, list):
        rows = payload
    else:
        if payload.get('resultCode') not in (None, '', 'Success', '00'):
            raise ValueError('KBL official API rejected the results request')
        rows = payload.get('object') or payload.get('data') or []
    if isinstance(rows, dict):
        rows = rows.get('list') or rows.get('matches') or []
    results = []
    for match in rows if isinstance(rows, list) else []:
        if str(match.get('isEnded') or '').upper() not in ('Y', 'TRUE', '1'):
            continue
        event_id = str(match.get('gmkey') or match.get('gameId') or '')
        date = re.sub(r'[^0-9]', '', str(match.get('gameDate') or ''))[:8]
        time = re.sub(r'[^0-9]', '', str(match.get('gameStart') or match.get('startTime') or match.get('gameTime') or ''))[:4].ljust(4, '0')
        try:
            kickoff = datetime.strptime(date + time, '%Y%m%d%H%M').replace(tzinfo=ZoneInfo('Asia/Seoul')).astimezone(timezone.utc)
            home_score, away_score = int(match['scoreH']), int(match['scoreA'])
        except (KeyError, TypeError, ValueError):
            continue
        home, away = str(match.get('tnameH') or '').strip(), str(match.get('tnameA') or '').strip()
        if not event_id or not home or not away or home == away or home_score == away_score or not start <= kickoff <= now:
            continue
        results.append({'eventId': event_id, 'league': 'kbl', 'kickoff': kickoff.isoformat(), 'status': 'final',
                        'homeName': home, 'awayName': away, 'homeScore': home_score, 'awayScore': away_score,
                        'winner': 'home' if home_score > away_score else 'away', 'checkedAt': checked_at, 'note': ''})
    return results



def parse_fotmob_results(payload, league, start, now, checked_at):
    """Accept completed K League fixtures with FotMob's stable match ID."""
    results = []
    for match in (payload.get('fixtures') or {}).get('allMatches', []):
        status = match.get('status') or {}
        if status.get('finished') is not True or status.get('cancelled') or status.get('awarded'):
            continue
        try:
            kickoff = datetime.fromisoformat(str(status['utcTime']).replace('Z', '+00:00'))
            home_score, away_score = map(int, str(status['scoreStr']).split(' - '))
        except (KeyError, TypeError, ValueError):
            continue
        home = str((match.get('home') or {}).get('name') or '').strip()
        away = str((match.get('away') or {}).get('name') or '').strip()
        home_id = str((match.get('home') or {}).get('id') or '').strip()
        away_id = str((match.get('away') or {}).get('id') or '').strip()
        event_id = str(match.get('id') or '')
        if not event_id or not home or not away or home == away or not start <= kickoff <= now:
            continue
        row = {'eventId': event_id, 'league': league, 'kickoff': kickoff.isoformat(), 'status': 'final',
               'homeName': home, 'awayName': away, 'homeScore': home_score, 'awayScore': away_score,
               'winner': 'draw' if home_score == away_score else 'home' if home_score > away_score else 'away', 'checkedAt': checked_at, 'note': ''}
        if home_id:
            row['homeId'] = home_id
            row['homeLogo'] = f'https://images.fotmob.com/image_resources/logo/teamlogo/{home_id}_small.png'
        if away_id:
            row['awayId'] = away_id
            row['awayLogo'] = f'https://images.fotmob.com/image_resources/logo/teamlogo/{away_id}_small.png'
        results.append(row)
    return results


def parse_kovo_results(payload, season_start_year, start, now, checked_at):
    """Use official KOVO final scores and its schedule-number event ID mapping."""
    team_ids = {
        '1001': '대한항공', '1002': '삼성화재', '1004': 'KB손해보험', '1005': '현대캐피탈',
        '1006': '한국전력', '1008': 'OK저축은행', '1009': '우리카드', '2001': '현대건설',
        '2002': '한국도로공사', '2003': '정관장', '2004': '흥국생명', '2005': 'GS칼텍스',
        '2006': 'IBK기업은행', '2008': 'SOOP 수퍼스',
    }
    content = (payload.get('payload') or {}).get('content') or []
    results = []
    season_prefix = f"{season_start_year}{(season_start_year + 1) % 100:02d}"
    for row in content:
        if row.get('result') not in ('W', 'L'):
            continue
        try:
            kickoff_local = datetime.strptime(f"{row['gdate']} {row['gstime']}", '%Y-%m-%d %H:%M').replace(tzinfo=ZoneInfo('Asia/Seoul'))
            ended_local = datetime.strptime(f"{row['gdate']} {row['getime']}", '%Y-%m-%d %H:%M').replace(tzinfo=ZoneInfo('Asia/Seoul'))
            home_score, away_score = int(row['hspoint']), int(row['aspoint'])
            home_id, away_id = team_ids[str(row['hcode'])], team_ids[str(row['acode'])]
            game_number = int(row['gnum'])
        except (KeyError, TypeError, ValueError):
            continue
        kickoff = kickoff_local.astimezone(timezone.utc)
        ended = ended_local.astimezone(timezone.utc)
        if not start <= kickoff <= ended <= now or home_score == away_score or game_number < 1:
            continue
        league = 'v_league' if str(row.get('gender')) == '1' else 'v_league_w' if str(row.get('gender')) == '2' else ''
        if not league:
            continue
        event_id = season_prefix + f'{999 + game_number:04d}'
        results.append({'eventId': event_id, 'league': league, 'kickoff': kickoff.isoformat(),
                        'status': 'final', 'homeId': home_id, 'awayId': away_id,
                        'homeName': str(row.get('hname') or home_id), 'awayName': str(row.get('aname') or away_id),
                        'homeScore': home_score, 'awayScore': away_score,
                        'winner': 'home' if home_score > away_score else 'away',
                        'checkedAt': checked_at, 'note': '세트 점수 · KOVO 공식 기록'})
    return results


def parse_wkbl_schedule(page, year_month, start, now, checked_at):
    """Read completed games from WKBL's official monthly schedule and result pages."""
    results = []
    anchors = re.findall(r'<a\b[^>]*href=["\'][^"\']*result\.asp[^"\']*["\'][^>]*>.*?</a>', page, re.S | re.I)
    for block in anchors:
        link = re.search(r'href=["\']([^"\']*result\.asp[^"\']*)', block, re.I)
        teams = [text(value) for value in re.findall(r'<strong[^>]*class=["\'][^"\']*team_name[^"\']*["\'][^>]*>(.*?)</strong>', block, re.S | re.I)]
        scores = [int(value) for value in re.findall(r'<em[^>]*>\s*(\d+)\s*</em>', block, re.I)]
        if not link or len(teams) < 2 or len(scores) < 2:
            continue
        detail_url = urllib.parse.urljoin('https://www.wkbl.or.kr', html.unescape(link.group(1)))
        try:
            detail = fetch_text(detail_url)
        except (OSError, urllib.error.URLError):
            continue
        stamp = re.search(r'<strong[^>]*class=["\'][^"\']*txt_time[^"\']*["\'][^>]*>\s*(\d{4})\.(\d{2})\.(\d{2}).*?(\d{2}:\d{2})', detail, re.S | re.I)
        score_blocks = re.findall(r'<div[^>]*class=["\'][^"\']*score_block[^"\']*["\'][^>]*>(.*?)</div>', detail, re.S | re.I)
        detail_scores = [int(v) for block2 in score_blocks for v in re.findall(r'<em[^>]*>\s*(\d+)\s*</em>', block2, re.I)]
        if not stamp:
            continue
        try:
            kickoff = datetime.strptime(''.join(stamp.groups()), '%Y%m%d%H:%M').replace(tzinfo=ZoneInfo('Asia/Seoul')).astimezone(timezone.utc)
        except ValueError:
            continue
        if not start <= kickoff <= now:
            continue
        hs, aws = (detail_scores[:2] if len(detail_scores) >= 2 else scores[:2])
        if hs == aws or [hs, aws] != scores[:2]:
            continue
        home, away = teams[:2]
        event_id = f'wkbl-{kickoff.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat()}-{home}-{away}'
        results.append({'eventId': event_id, 'league': 'wkbl', 'kickoff': kickoff.isoformat(), 'status': 'final',
                        'homeName': home, 'awayName': away, 'homeScore': hs, 'awayScore': aws,
                        'winner': 'home' if hs > aws else 'away', 'checkedAt': checked_at, 'note': ''})
    return results


ESPN_LEAGUE_ALIASES = {
    'afcon': 'caf_nations',
    'liga_mx': 'ligamx',
    'spl': 'scottish',
}
CORE_ESPN_LEAGUES = {
    'nba', 'wnba', 'mlb', 'nhl',
    'epl', 'championship', 'laliga', 'bundesliga', 'seriea', 'ligue1',
    'eredivisie', 'jupiler', 'primeira', 'scottish', 'j1', 'mls', 'ligamx',
    'ucl', 'uel', 'uecl', 'acle', 'fa_cup', 'efl_cup',
    'copa_del_rey', 'dfb_pokal', 'coppa_italia', 'coupe_de_france', 'caf_nations',
}


def parse_espn_event(event, league, start, now):
    """Convert one completed/cancelled/postponed ESPN scoreboard event into a verified result row."""
    competition = (event.get('competitions') or [{}])[0]
    status = competition.get('status', {}).get('type', {})
    name = str(status.get('name') or '').upper()
    state = 'postponed' if 'POSTPON' in name else 'cancelled' if 'CANCEL' in name else 'final' if status.get('completed') else ''
    if not state:
        return None
    kickoff = str(event.get('date') or '')
    try:
        played = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))
    except ValueError:
        return None
    if not start <= played <= now:
        return None
    competitors = competition.get('competitors', [])
    home = next((team for team in competitors if team.get('homeAway') == 'home'), None)
    away = next((team for team in competitors if team.get('homeAway') == 'away'), None)
    if not home or not away:
        return None
    home_logo = str((home.get('team') or {}).get('logo') or '').strip()
    away_logo = str((away.get('team') or {}).get('logo') or '').strip()
    row = {'eventId': str(event.get('id') or ''), 'league': league, 'kickoff': kickoff,
           'status': state, 'homeId': str(home.get('id') or (home.get('team') or {}).get('id') or ''),
           'awayId': str(away.get('id') or (away.get('team') or {}).get('id') or ''),
           'homeName': str((home.get('team') or {}).get('displayName') or ''),
           'awayName': str((away.get('team') or {}).get('displayName') or ''),
           'checkedAt': now.isoformat(), 'note': ''}
    if home_logo.startswith('https://'):
        row['homeLogo'] = home_logo
    if away_logo.startswith('https://'):
        row['awayLogo'] = away_logo
    if state == 'final':
        try:
            hs, aws = int(home['score']), int(away['score'])
        except (KeyError, TypeError, ValueError):
            return None
        row.update(homeScore=hs, awayScore=aws)
        winner = next((team for team in competitors if team.get('winner') is True), None)
        if winner:
            row['winner'] = 'home' if winner.get('homeAway') == 'home' else 'away'
        elif hs == aws and 'PENALT' not in name and 'SHOOTOUT' not in name:
            row['winner'] = 'draw'
        else:
            return None
    return row if row['eventId'] else None


def main():
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=3)
    feed = json.loads((ROOT / 'dist/nude-feed.json').read_text())
    previous_path = ROOT / 'dist/results.json'
    previous = json.loads(previous_path.read_text()) if previous_path.exists() else {'items': []}
    active_leagues = set()
    for match in feed.get('matches', []):
        lg = ESPN_LEAGUE_ALIASES.get(str(match.get('league') or ''), str(match.get('league') or ''))
        if lg in ESPN_PATHS:
            active_leagues.add(lg)
    for item in previous.get('items', []):
        lg = ESPN_LEAGUE_ALIASES.get(str(item.get('league') or ''), str(item.get('league') or ''))
        if lg in ESPN_PATHS:
            active_leagues.add(lg)
    leagues = active_leagues | (CORE_ESPN_LEAGUES & set(ESPN_PATHS))
    dates = [(now.date() - timedelta(days=offset)).strftime('%Y%m%d') for offset in range(4)]
    supported = set(ESPN_PATHS) | {'kbl', 'khl', 'v_league', 'v_league_w', 'wkbl', 'kleague1', 'kleague2'}
    items = {str(item.get('eventId')): item for item in previous.get('items', [])
             if item.get('eventId') and item.get('league') in supported and
             start <= datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00')) <= now}
    for league in sorted(leagues):
        path = ESPN_PATHS[league]
        league_dates = dates if league in active_leagues else dates[:2]
        for day in league_dates:
            url = BASE + path + '/scoreboard?' + urllib.parse.urlencode({'dates': day, 'limit': 500})
            try:
                events = fetch(url).get('events', [])
            except (OSError, ValueError, urllib.error.URLError) as error:
                print(f'ESPN results unavailable: {league} {day}: {error}')
                continue
            for event in events:
                row = parse_espn_event(event, league, start, now)
                if row:
                    items[row['eventId']] = row
    # KBL's official API returns match ID, game date and final scores together.
    kst = ZoneInfo('Asia/Seoul')
    try:
        query = urllib.parse.urlencode({'fromDate': (now.astimezone(kst).date() - timedelta(days=3)).strftime('%Y%m%d'),
                                        'toDate': now.astimezone(kst).date().strftime('%Y%m%d'), 'tcodeList': 'all', 'seasonGrade': 1})
        payload = fetch('https://api.kbl.or.kr/match/list?' + query, {'channel': 'WEB', 'teamCode': 'XX'})
        for row in parse_kbl_results(payload, start, now, now.isoformat()):
            items[row['eventId']] = row
    except (OSError, ValueError, urllib.error.URLError) as error:
        print(f'KBL results unavailable: {error}')
    # KOVO official schedule publishes final scores and gnum used by prediction event IDs.
    try:
        season_payload = fetch('https://user-api.kovo.co.kr/stat/season-list?gcode=001')
        season_year = now.astimezone(kst).year if now.astimezone(kst).month >= 7 else now.astimezone(kst).year - 1
        season = next((item for item in (season_payload.get('payload') or [])
                       if str(item.get('ryear') or '').startswith(str(season_year) + '-')), None)
        if season:
            query = urllib.parse.urlencode({'gcode': '001', 'seasonCode': season['seasonCode'], 'leagueCode': '201'})
            schedule = fetch('https://user-api.kovo.co.kr/stat/game-schedule?' + query)
            for row in parse_kovo_results(schedule, season_year, start, now, now.isoformat()):
                items[row['eventId']] = row
    except (OSError, ValueError, urllib.error.URLError) as error:
        print(f'KOVO results unavailable: {error}')

    # KHL marks completed events with end_at and supplies final score in the same event feed.
    try:
        query = urllib.parse.urlencode({'q[start_at_gt_time_from_unixtime]': int(start.timestamp()),
                                        'q[start_at_lt_time_from_unixtime]': int(now.timestamp()),
                                        'order_direction': 'desc', 'locale': 'en'}, safe='[]')
        history = fetch('https://khl.api.webcaster.pro/api/khl_mobile/events_v2.json?' + query)
        events = history if isinstance(history, list) else history.get('events', [])
        for raw in events:
            game = raw.get('event', raw)
            event_id = str(game.get('id') or '')
            try:
                kickoff = datetime.fromtimestamp(int(game['start_at']) / 1000, timezone.utc)
                ended = datetime.fromtimestamp(int(game['end_at']) / 1000, timezone.utc)
                hs, aws = map(int, str(game.get('score') or '').split(':'))
            except (KeyError, TypeError, ValueError, OSError):
                continue
            if game.get('type_id') not in (18, 24) or not event_id or not start <= kickoff <= now or not start <= ended <= now or hs == aws:
                continue
            home, away = game.get('team_a') or {}, game.get('team_b') or {}
            khl_row = {'eventId': event_id, 'league': 'khl', 'kickoff': kickoff.isoformat(), 'status': 'final',
                       'homeId': str(home.get('id') or ''), 'awayId': str(away.get('id') or ''),
                       'homeName': str(home.get('name') or ''), 'awayName': str(away.get('name') or ''),
                       'homeScore': hs, 'awayScore': aws, 'winner': 'home' if hs > aws else 'away',
                       'checkedAt': now.isoformat(), 'note': ''}
            hl = str(home.get('image') or home.get('logo') or '').strip()
            al = str(away.get('image') or away.get('logo') or '').strip()
            if hl.startswith('https://'):
                khl_row['homeLogo'] = hl
            if al.startswith('https://'):
                khl_row['awayLogo'] = al
            items[event_id] = khl_row
    except (OSError, ValueError, urllib.error.URLError) as error:
        print(f'KHL results unavailable: {error}')

    # WKBL official monthly schedule links each final row to its official score page.
    for offset in range(4):
        month = (now.astimezone(kst).date() - timedelta(days=offset)).strftime('%Y%m')
        try:
            page = fetch_text('https://www.wkbl.or.kr/m/game/schedule.asp?' + urllib.parse.urlencode({'sch_ym': month}))
            for row in parse_wkbl_schedule(page, month, start, now, now.isoformat()):
                items[row['eventId']] = row
        except (OSError, ValueError, urllib.error.URLError) as error:
            print(f'WKBL results unavailable: {month}: {error}')
    # FotMob exposes completed K League fixtures and IDs used by the prediction feed.
    for league_id, league in ((9080, 'kleague1'), (9116, 'kleague2')):
        try:
            query = urllib.parse.urlencode({'id': league_id, 'ccode3': 'KOR', 'season': str(now.astimezone(kst).year)})
            payload = fetch('https://www.fotmob.com/api/data/leagues?' + query)
            for row in parse_fotmob_results(payload, league, start, now, now.isoformat()):
                items[row['eventId']] = row
        except (OSError, ValueError, urllib.error.URLError) as error:
            print(f'K League results unavailable: {league}: {error}')
    # Fill missing homeLogo / awayLogo from current feed logos and known K-League fallbacks
    def _norm(v):
        return re.sub(r'[^a-z0-9가-힣]+', '', re.sub(r'\b(fc|cf|sc|afc|ac|club)\b', '', str(v or '').lower()))
    known_logos = {
        'jeonbukhyundaimotors': 'https://images.fotmob.com/image_resources/logo/teamlogo/46038_small.png',
        '전북현대모터스': 'https://images.fotmob.com/image_resources/logo/teamlogo/46038_small.png',
        'daejeonhanacitizen': 'https://images.fotmob.com/image_resources/logo/teamlogo/133900_small.png',
        '대전하나시티즌': 'https://images.fotmob.com/image_resources/logo/teamlogo/133900_small.png',
    }
    for match in feed.get('matches', []):
        ml = match.get('logos') or {}
        for t in (match.get('teams') or []):
            if isinstance(t, dict):
                u = str(t.get('logo') or ml.get(t.get('side', '')) or '').strip()
                if u.startswith('https://'):
                    for nm in (t.get('name'), t.get('rawName')):
                        k = _norm(nm)
                        if k and k not in known_logos:
                            known_logos[k] = u
    for row in items.values():
        if not row.get('homeLogo'):
            u = known_logos.get(_norm(row.get('homeName')))
            if u:
                row['homeLogo'] = u
        if not row.get('awayLogo'):
            u = known_logos.get(_norm(row.get('awayName')))
            if u:
                row['awayLogo'] = u
    payload = {'schemaVersion': 1, 'asOf': now.isoformat(), 'windowStart': start.isoformat(),
               'windowEnd': now.isoformat(), 'items': sorted(items.values(), key=lambda item: item['kickoff'])}
    previous_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n')
    print(f'Published {len(payload["items"])} verified ESPN results for {len(leagues)} leagues')


if __name__ == '__main__':
    main()
