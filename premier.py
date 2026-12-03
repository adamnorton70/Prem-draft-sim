"""Adapter for the public feed used by premierleague.com, verified 2026-12-03."""
import hashlib
import json
import time
import threading
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError

BASE = 'https://sdp-prem-prod.premier-league-prod.pulselive.com/api'
CLUBS = {'Liverpool': '14', 'Manchester City': '43'}

class PremierClient:
    def __init__(self, cache='data/cache', ttl=86400, interval=1.1):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.ttl, self.interval, self.last = ttl, interval, 0
        self._request_lock = threading.Lock()
        self.quality_warnings = {}

    def get(self, path, params=None):
        url = BASE + path + ('?' + urlencode(params) if params else '')
        file = self.cache / (hashlib.sha256(url.encode()).hexdigest() + '.json')
        if file.exists() and time.time() - file.stat().st_mtime < self.ttl:
            return json.loads(file.read_text())['response']
        with self._request_lock:
            time.sleep(max(0, self.interval - (time.monotonic() - self.last)))
            self.last = time.monotonic()
        try:
            with urlopen(Request(url, headers={'Accept': 'application/json', 'User-Agent': 'PLDraftResearch/0.1'}), timeout=30) as response:
                data = json.load(response)
        except HTTPError as e:
            raise RuntimeError(f'Official feed returned HTTP {e.code}. Stop and retry later; no access-control bypass is attempted.') from e
        temporary = file.with_name(file.name + f'.{threading.get_ident()}.tmp')
        temporary.write_text(json.dumps({'url': url, 'retrieved_at': time.time(), 'response': data}))
        temporary.replace(file)
        return data

    def seasons(self):
        data = self.get('/v2/competitions/8/details')
        if data.get('id') != '8' or not isinstance(data.get('seasons'), list):
            raise ValueError('Competition schema changed')
        return [{**s, 'start_year': int(s['season'].split()[-1].split('/')[0])} for s in data['seasons']]

    def club_season(self, season, club_id):
        # The team-specific endpoint and team parameter scope statistics to the
        # historical club. currentTeam in playerMetadata is NOT historical.
        catalogue = {s['start_year']: s['id'] for s in self.seasons()}
        if int(season) not in catalogue:
            raise ValueError('Unknown season start year')
        season_id = catalogue[int(season)]
        path = f'/v1/competitions/8/seasons/{season_id}/teams/players/stats/leaderboard'
        params = {'team': str(club_id), '_limit': 100}
        seen_cursors, seen_players, records = set(), set(), []
        for _ in range(100):
            data = self.get(path, params)
            if not isinstance(data.get('data'), list) or 'pagination' not in data:
                raise ValueError('Leaderboard schema changed')
            for row in data['data']:
                meta, stats = row['playerMetadata'], row.get('stats') or {}
                if not meta.get('id'):
                    key=f'{season}/{club_id}'
                    self.quality_warnings.setdefault(key,[]).append({
                        'reason':'Unidentified source record excluded from draft pool',
                        'source_record':row})
                    continue
                pid = str(meta['id'])
                if pid in seen_players:
                    raise ValueError('Duplicate player: pagination or team filtering changed')
                seen_players.add(pid)
                records.append({'player_id': pid, 'name': meta['name'], 'position': meta['position'],
                                'season': int(season), 'club_id': str(club_id), 'stats': stats})
            cursor = data['pagination'].get('_next')
            if not cursor:
                return records
            if cursor in seen_cursors:
                raise ValueError('Repeated pagination cursor')
            seen_cursors.add(cursor)
            params['_next'] = cursor
        raise ValueError('Pagination safety limit exceeded')

    def season_teams(self, season):
        catalogue = {s['start_year']: s['id'] for s in self.seasons()}
        path = f'/v1/competitions/8/seasons/{catalogue[int(season)]}/teams'
        params, result, seen = {'_limit': 100}, [], set()
        for _ in range(100):
            data = self.get(path, params)
            if not isinstance(data.get('data'), list):
                raise ValueError('Season teams schema changed')
            result.extend(data['data'])
            cursor = data.get('pagination', {}).get('_next')
            if not cursor:
                return result
            if cursor in seen: raise ValueError('Repeated teams cursor')
            seen.add(cursor); params['_next'] = cursor
        raise ValueError('Season teams pagination limit exceeded')
