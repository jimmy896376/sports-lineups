import importlib.util
from datetime import datetime, timezone
from pathlib import Path
from unittest import TestCase, main

spec = importlib.util.spec_from_file_location('update_results', Path(__file__).with_name('update-results.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class KBLResults(TestCase):
    def test_uses_official_id_date_and_final_score(self):
        now = datetime(2026, 11, 12, 15, tzinfo=timezone.utc)
        rows = module.parse_kbl_results([
            {'gmkey': 'S49G01N65', 'gameDate': '20261112', 'gameTime': '19:00', 'isEnded': 'Y', 'scoreH': '87', 'scoreA': '88', 'tnameH': '대구 한국가스공사', 'tnameA': '고양 소노'},
            {'gmkey': 'wrong-date', 'gameDate': '20261113', 'gameTime': '19:00', 'isEnded': 'Y', 'scoreH': '87', 'scoreA': '88', 'tnameH': 'A', 'tnameA': 'B'},
            {'gmkey': 'not-final', 'gameDate': '20261112', 'gameTime': '19:00', 'isEnded': 'N', 'scoreH': '0', 'scoreA': '0', 'tnameH': 'A', 'tnameA': 'B'},
        ], datetime(2026, 11, 9, tzinfo=timezone.utc), now, 'checked')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['eventId'], 'S49G01N65')
        self.assertEqual(rows[0]['kickoff'], datetime(2026, 11, 12, 10, tzinfo=timezone.utc).isoformat())
        self.assertEqual(rows[0]['winner'], 'away')


class WKBLResults(TestCase):
    def test_parses_completed_wkbl_games_and_preserves_feed_kickoff(self):
        now = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
        start = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)
        page = (
            '<ul class="list_schedule">'
            '<li><a href="/m/game/result.asp?game_type=01">'
            '<span class="date">12.01</span><strong class="team_name">KB스타즈</strong><em>74</em>'
            '<strong class="team_name">BNK 썸</strong><em>68</em></a></li>'
            '<li><span class="date">12.02</span><strong class="team_name">우리은행</strong>'
            '<strong class="team_name">신한은행</strong><div class="place_block"><span>19:00</span></div></li>'
            '</ul>'
        )
        known = {('2026-12-01', 'KB스타즈', 'BNK 썸'): ('wkbl-2026-12-01-KB스타즈-BNK 썸', '2026-12-01T10:00:00+00:00')}
        rows = module.parse_wkbl_results(page, 2026, 12, start, now, 'checked', known)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['eventId'], 'wkbl-2026-12-01-KB스타즈-BNK 썸')
        self.assertEqual(rows[0]['kickoff'], '2026-12-01T10:00:00+00:00')
        self.assertEqual(rows[0]['homeScore'], 74)
        self.assertEqual(rows[0]['awayScore'], 68)
        self.assertEqual(rows[0]['winner'], 'home')

    def test_generates_fallback_event_id_when_not_in_feed(self):
        now = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
        start = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)
        page = (
            '<ul class="list_schedule">'
            '<li><a href="/m/game/result.asp?game_type=02">'
            '<span class="date">11.30</span><strong class="team_name">하나은행</strong><em>61</em>'
            '<strong class="team_name">삼성생명</strong><em>69</em></a></li>'
            '</ul>'
        )
        rows = module.parse_wkbl_results(page, 2026, 11, start, now, 'checked')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['eventId'], 'wkbl-2026-11-30-하나은행-삼성생명')
        self.assertEqual(rows[0]['winner'], 'away')


class KOVOResults(TestCase):
    def test_parses_kovo_sets_and_cancelled_matches(self):
        now = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
        start = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)
        page = (
            '<script id="volley-public-data" type="application/json">'
            '{"data":{"recentMatches":['
            '{"id":"2026271050","status":"finished","matchDate":"2026-12-01T10:00:00Z","league":"여자부","homeTeamName":"흥국생명","awayTeamName":"정관장","homeSets":"3","awaySets":1},'
            '{"id":"2026271051","status":"cancelled","matchDate":"2026-12-01T10:00:00Z","league":"남자부","homeTeamName":"대한항공","awayTeamName":"현대캐피탈"}'
            ']}}</script>'
        )
        rows = module.parse_kovo_results(page, start, now, 'checked')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['league'], 'v_league_w')
        self.assertEqual(rows[0]['winner'], 'home')
        self.assertEqual(rows[0]['homeScore'], 3)
        self.assertEqual(rows[1]['league'], 'v_league')
        self.assertEqual(rows[1]['status'], 'cancelled')


if __name__ == '__main__':
    main()
