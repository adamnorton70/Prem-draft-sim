"""Resumable season/club import. Run python history.py --help."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import gzip
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timezone
from premier import PremierClient

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'

def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, separators=(',', ':')), encoding='utf-8')
    temp.replace(path)

@lru_cache(maxsize=2)
def _snapshot(path, modified):
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        return json.load(f)

def snapshot(directory=DATA):
    path=Path(directory).parent/'history_snapshot.json.gz'
    return _snapshot(str(path),path.stat().st_mtime_ns) if path.exists() else {}

def load_catalogue(directory=DATA):
    path=Path(directory)/'catalogue.json'
    return json.loads(path.read_text()) if path.exists() else snapshot(directory).get('catalogue',{'seasons':{}})

def load_history(directory=DATA):
    records = {}
    for row in snapshot(directory).get('records',[]):
        records[(row['player_id'], row['season'], row['club_id'])] = row
    # A refreshed club-season replaces the complete bundled club-season,
    # including removal of records that the source no longer returns.
    for path in sorted((Path(directory) / 'history').glob('*/*.json')):
        packet = json.loads(path.read_text())
        year,cid=packet['season'],packet['club_id']
        records={k:v for k,v in records.items() if not (k[1]==year and k[2]==cid)}
        for row in packet['records']:
            records[(row['player_id'], row['season'], row['club_id'])] = row
    return list(records.values())

def manifest(directory=DATA):
    path=Path(directory)/'manifest.json'
    base=snapshot(directory).get('manifest',{'completed':{},'errors':{}})
    if not path.exists(): return base
    local=json.loads(path.read_text())
    return {'completed':{**base.get('completed',{}),**local.get('completed',{})},
            'errors':local.get('errors',{})}

def sync_history(years=None, club_ids=None, refresh=False, directory=DATA, progress=None):
    """One club-season is a checkpoint. Errors don't mark failed tasks complete.
    Explicit refresh replaces only the requested snapshots, never removes others.
    Historical snapshots are reused; refresh a current season explicitly.
    """
    directory=Path(directory)
    client=PremierClient(cache=directory/'cache', ttl=0 if refresh else 86400)
    seasons=sorted(client.seasons(), key=lambda s:s['start_year'])
    seasons=[s for s in seasons if years is None or s['start_year'] in years]
    catalogue_path=directory/'catalogue.json'
    catalogue=load_catalogue(directory)
    status=manifest(directory)
    # Discover the actual clubs participating in each season (22 in early years).
    jobs=[]
    for season in seasons:
        year=season['start_year']; key=str(year)
        clubs=client.season_teams(year)
        catalogue['seasons'][key]={'label':season['season'],'id':season['id'],'clubs':clubs}
        atomic_json(catalogue_path,catalogue)
        jobs.extend((year,c) for c in clubs if club_ids is None or str(c['id']) in club_ids)
    bundled=snapshot(directory).get('manifest',{}).get('completed',{})
    pending=[]
    completed=0
    for year,club in jobs:
        cid=str(club['id']); key=f'{year}/{cid}'; path=directory/'history'/str(year)/f'{cid}.json'
        if (path.exists() or key in bundled) and not refresh:
            if path.exists():
                packet=json.loads(path.read_text())
                status['completed'][key]={'records':len(packet['records']),'retrieved_at':packet['retrieved_at']}
            else:
                status['completed'][key]=bundled[key]
            status['errors'].pop(key,None)
            completed+=1
            if progress: progress(completed,len(jobs),f'{year} {club["name"]}: already saved')
        else:
            pending.append((year,club))
    # Three in-flight requests share one global request-start limiter. Small
    # batches stop promptly on errors without queuing the entire archive.
    with ThreadPoolExecutor(max_workers=3) as pool:
        for offset in range(0,len(pending),3):
            batch=pending[offset:offset+3]
            futures=[pool.submit(client.club_season,year,str(club['id'])) for year,club in batch]
            errors=[]
            for (year,club),future in zip(batch,futures):
                cid=str(club['id']); key=f'{year}/{cid}'
                path=directory/'history'/str(year)/f'{cid}.json'
                try:
                    rows=future.result()
                    if not rows: raise ValueError('Empty response: requires review; not marked complete')
                    for row in rows: row['club_name']=club['name']
                    timestamp=datetime.now(timezone.utc).isoformat()
                    atomic_json(path,{'season':year,'club_id':cid,'club_name':club['name'],'retrieved_at':timestamp,'records':rows,'warnings':getattr(client,'quality_warnings',{}).get(key,[])})
                    status['completed'][key]={'records':len(rows),'retrieved_at':timestamp}
                    status['errors'].pop(key,None)
                    completed+=1
                    if progress: progress(completed,len(jobs),f'{year} {club["name"]}: {len(rows)} records')
                except Exception as exc:
                    status['errors'][key]=str(exc)
                    errors.append(f'{year} {club["name"]}: {exc}')
                atomic_json(directory/'manifest.json',status)
            if errors:
                raise RuntimeError('Import stopped: '+ '; '.join(errors) + '. Saved club-seasons are retained; resume later.')
    atomic_json(directory/'manifest.json',status)
    return status

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Download official Premier League history with resumable checkpoints')
    parser.add_argument('--years',nargs='+',type=int,help='Season start years; default every available season')
    parser.add_argument('--clubs',nargs='+',help='Official club IDs; default all participating clubs')
    parser.add_argument('--refresh',action='store_true',help='Refresh selected checkpoints, including current season')
    args=parser.parse_args()
    sync_history(args.years,set(args.clubs) if args.clubs else None,args.refresh,
                 progress=lambda n,total,msg:print(f'{n}/{total} {msg}',flush=True))
