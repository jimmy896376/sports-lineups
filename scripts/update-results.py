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
        raw_time = re.sub(r'[^0-9]', '', str(match.get('gameTime') or match.get('startTime') or ''))[:4]
        time = raw_time.zfill(4) if len(raw_time) == 3 else raw_time.ljust(4, '0')
        try:
            kickoff = datetime.strptime(date + time, '%Y%m%d%H%M').replace(tzinfo=ZoneInfo('Asia/Seoul')).astimezone(timezone.utc)
            home_score, away_score = int(match['scoreH']), int(match['scoreA'])
        except (KeyError, TypeError, ValueError):
            continue
        home, away = str(match.get('tnameH') or '').strip(), str(match.get('tnameA') or '').strip()
        if not event_id or not home or not away or home == away or home_score < 0 or away_score < 0 or home_score == away_score or not start <= kickoff <= now:
            continue
        results.append({'eventId': event_id, 'league': 'kbl', 'kickoff': kickoff.isoformat(), 'status': 'final',
                        'homeName': home, 'awayName': away, 'homeScore': home_score, 'awayScore': away_score,
                        'winner': 'home' if home_score > away_score else 'away', 'checkedAt': checked_at, 'note': ''})
    return results


def parse_wkbl_results(page, year, month, start, now, checked_at, known_games=None):
    """Parse completed WKBL games from the official monthly schedule page."""
    schedule = re.search(r'<ul\s+class="list_schedule"[^>]*>(.*?)</ul>', page, re.S)
    if not schedule:
        raise ValueError('WKBL official schedule list is missing')
    known = known_games or {}
    results = []
    for block in re.findall(r'<li\b[^>]*>(.*?)</li>', schedule.group(1), re.S):
        date_match = re.search(r'class="date"[^>]*>\s*(\d{1,2})\.(\d{1,2})', block)
        teams = [html.unescape(name).strip() for name in re.findall(r'class="team_name"[^>]*>\s*([^<]+)', block)]
        place = re.search(r'class="place_block".*?(\d{1,2}:\d{2})\s*</span>', block, re.S)
        scores = [int(score) for score in re.findall(r'<em>\s*(\d+)\s*</em>', block)[:2]]
        if place or len(scores) != 2 or not date_match or len(teams) != 2:
            continue
        if 'result.asp' not in block and 'game_type=' not in block:
            continue
        found_month, day = map(int, date_match.groups())
        if found_month != month:
            continue
        home, away = teams[0], teams[1]
        home_score, away_score = scores[0], scores[1]
        if not home or not away or home == away or home_score == away_score:
            continue
        try:
            kst_date = datetime(year, month, day, tzinfo=ZoneInfo('Asia/Seoul')).strftime('%Y-%m-%d')
        except ValueError:
            continue
        matched = known.get((kst_date, home, away))
        if matched:
            event_id, kickoff_str = matched
            try:
                kickoff_dt = datetime.fromisoformat(kickoff_str.replace('Z', '+00:00'))
            except ValueError:
                kickoff_dt = datetime.strptime(kst_date, '%Y-%m-%d').replace(tzinfo=timezone.utc)
                kickoff_str = kickoff_dt.isoformat()
        else:
            event_id = f'wkbl-{kst_date}-{home}-{away}'
            kickoff_dt = datetime.strptime(kst_date, '%Y-%m-%d').replace(tzinfo=timezone.utc)
            kickoff_str = kickoff_dt.isoformat()
        if not start <= kickoff_dt <= now:
            continue
        results.append({'eventId': event_id, 'league': 'wkbl', 'kickoff': kickoff_str, 'status': 'final',
                        'homeName': home, 'awayName': away, 'homeScore': home_score, 'awayScore': away_score,
                        'winner': 'home' if home_score > away_score else 'away', 'checkedAt': checked_at, 'note': ''})
    return results


def parse_kovo_results(page, start, now, checked_at):
    """Parse completed or cancelled V-League matches from bkvolley public JSON."""
    source = re.search(r'<script id="volley-public-data" type="application/json">(.*?)</script>', page, re.S)
    public = json.loads(source.group(1)).get('data', {}) if source else {}
    results = []
    for match in public.get('recentMatches', []):
        raw_status = str(match.get('status') or '').strip().lower()
        state = 'postponed' if 'postpon' in raw_status else 'cancelled' if 'cancel' in raw_status else 'final' if raw_status == 'finished' else ''
        if not state or not match.get('matchDate'):
            continue
        try:
            kickoff = datetime.fromisoformat(str(match['matchDate']).replace('Z', '+00:00'))
            if kickoff.tzinfo is None:
                kickoff = kickoff.replace(tzinfo=ZoneInfo('Asia/Seoul')).astimezone(timezone.utc)
        except ValueError:
            continue
        event_id = str(match.get('id') or '')
        if not event_id or not start <= kickoff <= now:
            continue
        division = str(match.get('league') or match.get('division') or '').lower()
        league = 'v_league_w' if '여' in division or 'women' in division else 'v_league'
        row = {'eventId': event_id, 'league': league, 'kickoff': kickoff.isoformat(), 'status': state,
               'homeId': str(match.get('homeTeamId') or ''), 'awayId': str(match.get('awayTeamId') or ''),
               'homeName': str(match.get('homeTeamName') or ''), 'awayName': str(match.get('awayTeamName') or ''),
               'checkedAt': checked_at, 'note': '세트 점수' if state == 'final' else ''}
        if state == 'final':
            raw_home, raw_away = match.get('homeSets'), match.get('awaySets')
            if isinstance(raw_home, bool) or isinstance(raw_away, bool):
                continue
            try:
                home, away = int(raw_home), int(raw_away)
            except (TypeError, ValueError):
                continue
            if not (0 <= home <= 5 and 0 <= away <= 5) or home == away:
                continue
            row.update(homeScore=home, awayScore=away, winner='home' if home > away else 'away')
        results.append(row)
    return results


def main():
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=3)
    feed = json.loads((ROOT / 'dist/nude-feed.json').read_text())
    previous_path = ROOT / 'dist/results.json'
    previous = json.loads(previous_path.read_text()) if previous_path.exists() else {'items': []}
    leagues = {str(match.get('league')) for match in feed.get('matches', []) if match.get('league') in ESPN_PATHS}
    leagues.update(str(item.get('league')) for item in previous.get('items', []) if item.get('league') in ESPN_PATHS)
    dates = [(now.date() - timedelta(days=offset)).strftime('%Y%m%d') for offset in range(4)]
    supported = set(ESPN_PATHS) | {'kbl', 'wkbl', 'khl', 'v_league', 'v_league_w'}
    items = {str(item.get('eventId')): item for item in previous.get('items', [])
             if item.get('eventId') and item.get('league') in supported and
             start <= datetime.fromisoformat(item['kickoff'].replace('Z', '+00:00')) <= now}
    for league in sorted(leagues):
        path = ESPN_PATHS[league]
        for day in dates:
            url = BASE + path + '/scoreboard?' + urllib.parse.urlencode({'dates': day, 'limit': 500})
            try:
                events = fetch(url).get('events', [])
            except (OSError, ValueError, urllib.error.URLError) as error:
                print(f'ESPN results unavailable: {league} {day}: {error}')
                continue
            for event in events:
                competition = (event.get('competitions') or [{}])[0]
                status = competition.get('status', {}).get('type', {})
                name = str(status.get('name') or '').upper()
                state = 'postponed' if 'POSTPON' in name else 'cancelled' if 'CANCEL' in name else 'final' if status.get('completed') else ''
                if not state:
                    continue
                kickoff = str(event.get('date') or '')
                try:
                    played = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))
                except ValueError:
                    continue
                if not start <= played <= now:
                    continue
                competitors = competition.get('competitors', [])
                home = next((team for team in competitors if team.get('homeAway') == 'home'), None)
                away = next((team for team in competitors if team.get('homeAway') == 'away'), None)
                if not home or not away:
                    continue
                row = {'eventId': str(event.get('id') or ''), 'league': league, 'kickoff': kickoff,
                       'status': state, 'homeId': str(home.get('id') or (home.get('team') or {}).get('id') or ''),
                       'awayId': str(away.get('id') or (away.get('team') or {}).get('id') or ''),
                       'homeName': str((home.get('team') or {}).get('displayName') or ''),
                       'awayName': str((away.get('team') or {}).get('displayName') or ''),
                       'checkedAt': now.isoformat(), 'note': ''}
                if state == 'final':
                    try:
                        hs, aws = int(home['score']), int(away['score'])
                    except (KeyError, TypeError, ValueError):
                        continue
                    row.update(homeScore=hs, awayScore=aws)
                    winner = next((team for team in competitors if team.get('winner') is True), None)
                    if winner:
                        row['winner'] = 'home' if winner.get('homeAway') == 'home' else 'away'
                    elif hs == aws and league not in ('ucl', 'uel'):
                        row['winner'] = 'draw'
                    else:
                        continue
                if row['eventId']:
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
    # WKBL's official monthly schedule publishes final scores once games finish.
    known_wkbl = {}
    for prev_item in previous.get('items', []):
        if prev_item.get('league') == 'wkbl' and prev_item.get('eventId') and prev_item.get('kickoff'):
            try:
                kst_day = datetime.fromisoformat(prev_item['kickoff'].replace('Z', '+00:00')).astimezone(kst).strftime('%Y-%m-%d')
                known_wkbl[(kst_day, prev_item.get('homeName', ''), prev_item.get('awayName', ''))] = (str(prev_item['eventId']), prev_item['kickoff'])
            except ValueError:
                pass
    for match in feed.get('matches', []):
        if match.get('league') == 'wkbl' and match.get('eventId') and match.get('kickoff'):
            try:
                kst_day = datetime.fromtimestamp(float(match['kickoff']) / 1000, tz=timezone.utc).astimezone(kst).strftime('%Y-%m-%d')
                teams = match.get('teams') or []
                if len(teams) == 2:
                    known_wkbl[(kst_day, str(teams[0].get('name') or ''), str(teams[1].get('name') or ''))] = (
                        str(match['eventId']), datetime.fromtimestamp(float(match['kickoff']) / 1000, tz=timezone.utc).isoformat()
                    )
            except (TypeError, ValueError):
                pass
    wkbl_months = sorted({(d.year, d.month) for d in (start.astimezone(kst).date(), now.astimezone(kst).date())})
    for yr, mo in wkbl_months:
        try:
            wkbl_page = fetch_text(f'https://www.wkbl.or.kr/m/game/schedule.asp?sch_ym={yr}{mo:02}')
            for row in parse_wkbl_results(wkbl_page, yr, mo, start, now, now.isoformat(), known_wkbl):
                items[row['eventId']] = row
        except (OSError, ValueError, urllib.error.URLError) as error:
            print(f'WKBL results unavailable ({yr}{mo:02}): {error}')
    # KOVO's public match data includes final set scores and feed-matching match IDs.
    try:
        page = fetch_text('https://bkvolley.kr/matches')
        for row in parse_kovo_results(page, start, now, now.isoformat()):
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
            items[event_id] = {'eventId': event_id, 'league': 'khl', 'kickoff': kickoff.isoformat(), 'status': 'final',
                               'homeId': str(home.get('id') or ''), 'awayId': str(away.get('id') or ''),
                               'homeName': str(home.get('name') or ''), 'awayName': str(away.get('name') or ''),
                               'homeScore': hs, 'awayScore': aws, 'winner': 'home' if hs > aws else 'away',
                               'checkedAt': now.isoformat(), 'note': ''}
    except (OSError, ValueError, urllib.error.URLError) as error:
        print(f'KHL results unavailable: {error}')
    payload = {'schemaVersion': 1, 'asOf': now.isoformat(), 'windowStart': start.isoformat(),
               'windowEnd': now.isoformat(), 'items': sorted(items.values(), key=lambda item: item['kickoff'])}
    previous_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n')
    print(f'Published {len(payload["items"])} verified ESPN results for {len(leagues)} leagues')


if __name__ == '__main__':
    main()
