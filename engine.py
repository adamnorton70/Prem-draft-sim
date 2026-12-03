"""Transparent heuristic ratings and reproducible Monte Carlo league engine.
Weights are game-design assumptions, not fitted estimates of player ability.
"""
import math
import random
import statistics

# Official feed sometimes omits zero-valued metrics. We conservatively preserve
# all absent values as unknown, rather than asserting they were measured as zero.
FEATURES = {
    'attack': {'goals': .65, 'goalAssists': .35},
    'creation': {'goalAssists': .4, 'keyPassesAttemptAssists': .6},
    'control': {'totalPasses': .75, 'successfulDribbles': .25},
    'defence': {'interceptions': .35, 'tacklesWon': .35, 'aerialDuelsWon': .3},
}

def rate(records, min_minutes=900, min_appearances=10):
    """Normalize within season/position; shrink towards 50 for limited minutes.
    A minimum 5-player reference cohort is required. Import ALL league clubs
    for a league-wide benchmark; importing City/Liverpool gives a local benchmark.
    """
    rows = []
    for r in records:
        mins = r['stats'].get('timePlayed')
        appearances = r['stats'].get('appearances', r['stats'].get('gamesPlayed'))
        if mins is not None:
            if mins <= 0 or mins < min_minutes: continue
            denominator, scale, basis = mins, 90, 'per90'
        else:
            if appearances is None or appearances < min_appearances: continue
            denominator, scale, basis = appearances, 1, 'per_appearance'
        # Early feed rows contain partial event counts. Do not treat those
        # passes/tackles/shots as complete even when a number is supplied.
        safe = {'goals', 'goalAssists'} if r['season'] < 2006 else None
        f = {k: None if r['stats'].get(k) is None or (safe is not None and k not in safe)
             else scale*r['stats'][k]/denominator
             for weights in FEATURES.values() for k in weights}
        # Save percentage, not raw saves, so busy keepers aren't rewarded merely
        # for facing many shots. Penalties and team context remain unadjusted.
        saves = r['stats'].get('savesMade')
        conceded = r['stats'].get('goalsConceded')
        f['save_fraction'] = saves/(saves+conceded) if r['season'] >= 2006 and saves is not None and conceded is not None and saves+conceded > 0 else None
        rows.append({**r, '_features': f, 'rate_basis': basis})
    cohorts = {}
    for r in rows:
        for key, value in r['_features'].items():
            if value is not None:
                cohorts.setdefault((r['season'],r['position'],r['rate_basis'],key),[]).append(value)
    reference = {k:(len(v),statistics.mean(v),statistics.pstdev(v)) for k,v in cohorts.items()}
    for r in rows:
        ratings, coverage = {}, {}
        specs = {**FEATURES, 'keeping': {'save_fraction': 1}}
        for ability, weights in specs.items():
            terms, available = [], 0
            for key, weight in weights.items():
                n, mu, sd = reference.get((r['season'],r['position'],r['rate_basis'],key),(0,0,0))
                value = r['_features'].get(key)
                if value is None or n < 5:
                    terms.append((50, weight))
                    continue
                z = (value-mu)/sd if sd else 0
                exposure = r['stats'].get('timePlayed')
                if exposure is not None:
                    shrink = exposure/(exposure+900)
                else:
                    apps = r['stats'].get('appearances',r['stats'].get('gamesPlayed'))
                    shrink = apps/(apps+10)
                terms.append((max(10, min(90, 50+15*z*shrink)), weight))
                available += weight
            ratings[ability] = sum(v*w for v,w in terms)/sum(weights.values())
            coverage[ability] = available/sum(weights.values())
        r['ratings'], r['coverage'] = ratings, coverage
    for r in rows:
        del r['_features']
    return rows

def validate_teams(teams):
    if len(teams)<2 or len({t['name'] for t in teams}) != len(teams):
        raise ValueError('Use at least two uniquely named teams')
    drafted = set()
    for t in teams:
        players=t['players']
        if len(players)!=11:
            raise ValueError(f"{t['name']}: select eleven players")
        counts={p:sum(x['position']==p for x in players) for p in ['Goalkeeper','Defender','Midfielder','Forward']}
        if counts['Goalkeeper']!=1 or counts['Defender']<3 or counts['Midfielder']<2 or counts['Forward']<1:
            raise ValueError('Each XI needs 1 GK, at least 3 defenders, 2 midfielders and 1 forward')
        for p in players:
            if p['player_id'] in drafted:
                raise ValueError('A player can only be drafted once, across all seasons and clubs')
            drafted.add(p['player_id'])

def strength(team):
    ps=team['players']
    def mean(ability, weights):
        return sum(p['ratings'][ability]*weights.get(p['position'],0) for p in ps)/sum(weights.get(p['position'],0) for p in ps)
    return {
        'attack': .7*mean('attack',{'Forward':1,'Midfielder':.35,'Defender':.1}) + .3*mean('creation',{'Midfielder':1,'Forward':.5,'Defender':.2}),
        'control': mean('control',{'Midfielder':1,'Defender':.4,'Forward':.3}),
        'defence': mean('defence',{'Defender':1,'Midfielder':.4,'Forward':.1}),
        'keeping': next(p['ratings']['keeping'] for p in ps if p['position']=='Goalkeeper'),
    }

def expected_goals(a,b,home_advantage=0.12):
    x,y=strength(a),strength(b)
    def lam(p,q,home):
        lograte=math.log(1.35)+.018*(p['attack']-q['defence'])+.008*(p['control']-q['control'])-.012*(q['keeping']-50)+home
        return min(5,max(.15,math.exp(lograte)))
    return lam(x,y,home_advantage),lam(y,x,0)

def poisson(lam,rng):
    threshold,p,k=math.exp(-lam),1,0
    while p>threshold:
        p*=rng.random();k+=1
    return k-1

def league(teams, seed=42, home_advantage=.12):
    validate_teams(teams)
    rng=random.Random(seed)
    table={t['name']:{'Team':t['name'],'P':0,'W':0,'D':0,'L':0,'GF':0,'GA':0,'GD':0,'Pts':0} for t in teams}
    fixtures=[]
    for a in teams:
        for b in teams:
            if a is b: continue
            la,lb=expected_goals(a,b,home_advantage)
            ga,gb=poisson(la,rng),poisson(lb,rng)
            fixtures.append({'Home':a['name'],'Away':b['name'],'HG':ga,'AG':gb,'Home expected goals':round(la,2),'Away expected goals':round(lb,2)})
            for t,gf,gagainst in [(a,ga,gb),(b,gb,ga)]:
                r=table[t['name']];r['P']+=1;r['GF']+=gf;r['GA']+=gagainst;r['GD']=r['GF']-r['GA']
                outcome='W' if gf>gagainst else 'D' if gf==gagainst else 'L'
                r[outcome]+=1;r['Pts']+=3 if outcome=='W' else 1 if outcome=='D' else 0
    # Random lots only when points, goal difference AND goals scored are tied.
    rows=list(table.values());rng.shuffle(rows)
    rows.sort(key=lambda r:(r['Pts'],r['GD'],r['GF']),reverse=True)
    return rows, fixtures

def analyse(teams, runs=1000, seed=42):
    if not 1<=runs<=10000: raise ValueError('Runs must be 1..10000')
    wins={t['name']:0 for t in teams}; points=dict.fromkeys(wins,0)
    rng=random.Random(seed)
    for _ in range(runs):
        table,_=league(teams,rng.getrandbits(64))
        wins[table[0]['Team']]+=1
        for r in table: points[r['Team']]+=r['Pts']
    return [{'Team':n,'Title %':100*wins[n]/runs,'Average points':points[n]/runs} for n in wins]
