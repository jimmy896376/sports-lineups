#!/usr/bin/env python3
"""Lightweight 5-minute check for confirmed lineups & soccer benches on imminent/live matches."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from recent_form import enrich_confirmed_lineups

PROJECTIONS = ROOT / 'dist' / 'projections.json'
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; sports-lineups-fast/1.0)'}


def fetch_json(url):
    req = Request(url, headers=HEADERS)
    with urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode('utf-8'))


def main():
    if not PROJECTIONS.exists():
        print('projections.json not found; skipping fast confirmed check')
        return 0
    payload = json.loads(PROJECTIONS.read_text(encoding='utf-8'))
    stats = enrich_confirmed_lineups(payload, fetch_json)
    print(f"fast confirmed check: checked={stats['checked']} upgraded={stats['upgraded']}")
    if stats['upgraded'] > 0:
        payload['asOf'] = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        tmp = PROJECTIONS.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
        tmp.replace(PROJECTIONS)
        print(f"updated projections.json asOf={payload['asOf']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
