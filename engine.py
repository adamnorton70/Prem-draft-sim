"""Draft model v2: shared skill scales, context-aware inputs and auditable odds.
Scoring slopes remain heuristic. League-average home/away rates are calibrated
from official completed-season club totals, not fitted to this draft's winner.
"""
import hashlib
import json
import math
import random
import statistics

MODEL_VERSION = '2026-12-04-context-v2'
HOME_BASELINE = 1.5973684210526315  # BASELINE_HOME_MARKER
AWAY_BASELINE = 1.3294736842105264  # BASELINE_AWAY_MARKER
BASELINE_SEASONS = [2021, 2022, 2023, 2024, 2025]  # BASELINE_SEASONS_MARKER
FEATURES = {
    'attack': {'goals':.70,'goalAssists':.30},
    'creation': {'keyPassesAttemptAssists':.65,'goalAssists':.35},
    'control': {'totalPasses':.35,'pass_completion':.35,'successfulDribbles':.20,'forwardPasses':.10},
    'defence': {'interceptions':.20,'tacklesWon':.15,'aerial_success':.20,'ground_success':.20,'team_defence':.25},
}
KEEPING={'save_fraction':.45,'goals_prevented':.55}
DISTRIBUTION={'pass_completion':.60,'long_completion':.40}

def _clamp(value,low=15,high=85):
    return min(high,max(low,value))

def _ratio(stats,won,total,lost=None,min_total=20):
    attempts=stats.get(total)
    successes=stats.get(won)
    failures=stats.get(lost) if lost else None
    if attempts is None and successes is not None and failures is not None:attempts=successes+failures
    if successes is None and attempts is not None and failures is not None:successes=attempts-failures
    if attempts is None or successes is None or attempts<min_total or not 0<=successes<=attempts:return None
    return successes/attempts

def rate(records,min_minutes=900,min_appearances=10,team_context=None):
    """Use one outfield benchmark for each skill; keep GK metrics separate.
    Basic goals/assists are measured counts throughout PL history; sparse absent
    values on a played record mean zero for those two fields only. Other absent
    metrics remain unknown. Pre-2006 partial event counts are not used.
    """
    context=team_context or {};rows=[]
    for record in records:
        stats=record['stats'];minutes=stats.get('timePlayed')
        apps=stats.get('appearances',stats.get('gamesPlayed'))
        if minutes is not None:
            if minutes<=0 or minutes<min_minutes:continue
            denominator,scale,basis=minutes,90,'per90';shrink=minutes/(minutes+900)
        else:
            if apps is None or apps<min_appearances:continue
            denominator,scale,basis=apps,1,'per_appearance';shrink=apps/(apps+10)
        modern=record['season']>=2006;keeper=record['position']=='Goalkeeper'
        club=context.get(f"{record['season']}/{record.get('club_id','')}",{})
        possession=club.get('possession') if modern else None
        opportunity=_clamp(.5/(1-possession/100),.7,1.7) if possession is not None else 1
        fields={key for spec in FEATURES.values() for key in spec}|set(KEEPING)|set(DISTRIBUTION)
        features=dict.fromkeys(fields)
        for key in ['goals','goalAssists']:
            features[key]=scale*stats.get(key,0)/denominator
        if modern:
            for key in ['keyPassesAttemptAssists','totalPasses','successfulDribbles','forwardPasses','interceptions','tacklesWon']:
                if stats.get(key) is not None:
                    features[key]=scale*stats[key]/denominator*(opportunity if key in ('interceptions','tacklesWon') else 1)
            # A shared completion metric is applicable to outfielders and GK,
            # but goalkeepers are normalised against other goalkeepers.
            complete=stats.get('successfulShortPasses',0)+stats.get('successfulLongPasses',0)
            passes=stats.get('totalPasses')
            if passes is not None and passes>=100 and 0<=complete<=passes:
                features['pass_completion']=complete/passes
            features['long_completion']=_ratio(stats,'successfulLongPasses','longPasses','unsuccessfulLongPasses',30)
            features['aerial_success']=_ratio(stats,'aerialDuelsWon','aerialDuels','aerialDuelsLost')
            features['ground_success']=_ratio(stats,'groundDuelsWon','groundDuels','groundDuelsLost')
        if club.get('defence_score') is not None:
            # Team results are an explicitly limited prior, never fabricated
            # individual tackles, positioning or shot-stopping measurements.
            gp=club.get('games',0);context_shrink=gp/(gp+5) if gp else 0
            features['team_defence']=50+(club['defence_score']-50)*context_shrink
        if keeper and modern:
            saves=stats.get('savesMade');conceded=stats.get('goalsConceded')
            if saves is not None and conceded is not None and saves+conceded>=50:
                features['save_fraction']=saves/(saves+conceded)
                xgot=stats.get('expectedGoalsOnTargetConceded')
                if record['season']>=2012 and xgot is not None and xgot>0:
                    features['goals_prevented']=scale*(xgot-conceded)/denominator
        row={**record,'_features':features,'_shrink':shrink,'rate_basis':basis,'_group':'GK' if keeper else 'outfield'}
        rows.append(row)
    cohorts={};provider_cohorts={}
    for row in rows:
        for key,value in row['_features'].items():
            if value is not None and key!='team_defence':cohorts.setdefault((row['season'],row['rate_basis'],row['_group'],key),[]).append(value)
        provider=row.get('match_rating')
        if provider is not None:provider_cohorts.setdefault((row['season'],row['position']),[]).append(provider['value'])
    reference={key:(len(v),statistics.mean(v),statistics.pstdev(v)) for key,v in cohorts.items()}
    provider_ref={key:(len(v),statistics.mean(v),statistics.pstdev(v)) for key,v in provider_cohorts.items()}
    for row in rows:
        ratings={};coverage={};confidence={};sources={}
        specs={**FEATURES,'keeping':KEEPING}
        if row['_group']=='GK':specs['control']=DISTRIBUTION
        for ability,weights in specs.items():
            values=[];observed=0;prior=False
            for key,weight in weights.items():
                value=row['_features'].get(key)
                if key=='team_defence' and value is not None:
                    values.append((value,weight));prior=True;continue
                n,mean,sd=reference.get((row['season'],row['rate_basis'],row['_group'],key),(0,0,0))
                if value is None or n<5:
                    values.append((50,weight));continue
                z=(value-mean)/sd if sd else 0
                values.append((_clamp(50+15*z*row['_shrink']),weight));observed+=weight
            total=sum(weights.values())
            result=sum(v*w for v,w in values)/total
            if ability=='keeping':
                if row['_group']!='GK':result=50;observed=0
                elif observed:
                    # Do not halve an older keeper's measured save-rate signal
                    # merely because the provider has no xGOT in that season.
                    result=50+(result-50)*total/observed
                elif row['_features'].get('team_defence') is not None:
                    result=50+.35*(row['_features']['team_defence']-50)*row['_shrink'];prior=True
            ratings[ability]=_clamp(result)
            coverage[ability]=observed/total
            confidence[ability]=coverage[ability]
            if prior and not observed:confidence[ability]=.20
            elif prior:confidence[ability]=min(1,confidence[ability]+.10)
            sources[ability]='individual statistics + team context' if prior and observed else 'team-context proxy' if prior else 'individual statistics' if observed else 'unmeasured neutral prior'
        row['ratings'],row['coverage'],row['rating_confidence'],row['rating_sources']=ratings,coverage,confidence,sources
        row['provider_quality']=None
        provider=row.get('match_rating')
        n,mean,sd=provider_ref.get((row['season'],row['position']),(0,0,0))
        if provider is not None and n>=5:
            row['provider_quality']=_clamp(50+15*((provider['value']-mean)/sd if sd else 0)*row['_shrink'])
        for key in ('_features','_shrink','_group'):del row[key]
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


# Phase weights distinguish the selected role rather than rewarding a change in
# broad source tag. All teams use fixed 4-3-3 reference totals around neutral 50.
ROLE_WEIGHTS={
    'GK':(0,.05,.5,0), 'CB':(.025,.10,.40,1.10),
    'LB':(.10,.35,.50,.85), 'RB':(.10,.35,.50,.85),
    'LWB':(.20,.50,.65,.65), 'RWB':(.20,.50,.65,.65),
    'DM':(.10,.40,1,.90), 'CM':(.25,.85,1,.40),
    'CAM':(.45,1.15,.80,.15), 'LM':(.50,.80,.60,.25), 'RM':(.50,.80,.60,.25),
    'LW':(.80,.70,.35,.10), 'RW':(.80,.70,.35,.10), 'ST':(1,.40,.15,.05),
}
_REFERENCE=['GK','LB','CB','CB','RB','DM','CM','CM','LW','ST','RW']
_REFERENCE_TOTALS=[sum(ROLE_WEIGHTS[r][i] for r in _REFERENCE) for i in range(4)]

def _role(player):
    role=player.get('selected_slot','').rstrip('0123456789')
    return role if role in ROLE_WEIGHTS else {'Goalkeeper':'GK','Defender':'CB','Midfielder':'CM','Forward':'ST'}[player['position']]

def strength(team):
    players=team['players'];phases=[];observed=0;possible=0
    for index,ability in enumerate(('attack','creation','control','defence')):
        excess=0
        for player in players:
            weight=ROLE_WEIGHTS[_role(player)][index]
            excess+=(player['ratings'][ability]-50)*weight
            observed+=weight*player.get('coverage',{}).get(ability,0);possible+=weight
        phases.append(_clamp(50+excess/_REFERENCE_TOTALS[index],10,90))
    keeper=next(p for p in players if p['position']=='Goalkeeper')
    observed+=keeper.get('coverage',{}).get('keeping',0);possible+=1
    return {'attack':.70*phases[0]+.30*phases[1],'creation':phases[1],
            'control':phases[2],'defence':phases[3],'keeping':keeper['ratings']['keeping'],
            'evidence_coverage':observed/possible if possible else 0}

def _goal_rates(x,y,home_advantage=None):
    if home_advantage is None:home_base,away_base=HOME_BASELINE,AWAY_BASELINE
    else:
        neutral=math.sqrt(HOME_BASELINE*AWAY_BASELINE)
        home_base,away_base=neutral*math.exp(home_advantage),neutral
    def lam(p,q,baseline):
        offset=.018*(p['attack']-q['defence'])+.008*(p['control']-q['control'])-.012*(q['keeping']-50)
        return min(5,max(.15,baseline*math.exp(offset)))
    return lam(x,y,home_base),lam(y,x,away_base)

def expected_goals(a,b,home_advantage=None):
    return _goal_rates(strength(a),strength(b),home_advantage)

def _cdf(lam):
    if not math.isfinite(lam) or lam<0:raise ValueError('Poisson mean must be finite and nonnegative')
    p=math.exp(-lam);values=[p]
    for k in range(1,100):
        if values[-1]>=1-1e-13:break
        p*=lam/k;values.append(values[-1]+p)
    values[-1]=1.0
    return values

def _quantile(cdf,u):
    from bisect import bisect_left
    return bisect_left(cdf,u)

def poisson(lam,rng):
    return _quantile(_cdf(lam),rng.random())

def _outcome_probabilities(home_cdf,away_cdf):
    home=[home_cdf[0]]+[home_cdf[i]-home_cdf[i-1] for i in range(1,len(home_cdf))]
    away=[away_cdf[0]]+[away_cdf[i]-away_cdf[i-1] for i in range(1,len(away_cdf))]
    win=sum(p*(away_cdf[min(i-1,len(away_cdf)-1)] if i else 0) for i,p in enumerate(home))
    draw=sum(home[i]*away[i] for i in range(min(len(home),len(away))))
    return win,draw,max(0,1-win-draw)

def _team_key(team):
    # Names and list order are presentation only. Changing a team name must not
    # grant it a different run of luck. Ratings are omitted so the same fixture
    # retains comparable random draws after a small ability adjustment.
    lineup=sorted((str(p['player_id']),_role(p)) for p in team['players'])
    return hashlib.sha256(json.dumps(lineup,separators=(',',':')).encode()).hexdigest()

def _prepare(teams,home_advantage=None):
    validate_teams(teams)
    entries=sorted([{'name':t['name'],'key':_team_key(t),'strength':strength(t)} for t in teams],key=lambda e:e['key'])
    fixtures=[]
    for home in entries:
        for away in entries:
            if home is away:continue
            h,a=_goal_rates(home['strength'],away['strength'],home_advantage)
            hc,ac=_cdf(h),_cdf(a)
            fixtures.append({'home':home['name'],'away':away['name'],'h':h,'a':a,'hc':hc,'ac':ac,
                             'probabilities':_outcome_probabilities(hc,ac),
                             'key':(home['key']+'|'+away['key']).encode()})
    return entries,fixtures

def _sample(entries,plan,seed):
    rows={e['name']:{'Team':e['name'],'P':0,'W':0,'D':0,'L':0,'GF':0,'GA':0,'GD':0,'Pts':0} for e in entries}
    fixtures=[];seed_bytes=str(int(seed)).encode()
    for game in plan:
        bits=hashlib.blake2b(seed_bytes+b'|'+game['key'],digest_size=16).digest()
        u=(int.from_bytes(bits[:8],'big')>>11)/2**53;v=(int.from_bytes(bits[8:],'big')>>11)/2**53
        hg,ag=_quantile(game['hc'],u),_quantile(game['ac'],v)
        fixtures.append({'Home':game['home'],'Away':game['away'],'HG':hg,'AG':ag,
                         'Home expected goals':round(game['h'],2),'Away expected goals':round(game['a'],2)})
        for name,gf,ga in ((game['home'],hg,ag),(game['away'],ag,hg)):
            row=rows[name];row['P']+=1;row['GF']+=gf;row['GA']+=ga;row['GD']=row['GF']-row['GA']
            outcome='W' if gf>ga else 'D' if gf==ga else 'L';row[outcome]+=1
            row['Pts']+=3 if outcome=='W' else 1 if outcome=='D' else 0
    tie={e['name']:hashlib.blake2b(seed_bytes+b'|lots|'+e['key'].encode(),digest_size=8).digest() for e in entries}
    table=sorted(rows.values(),key=lambda r:(r['Pts'],r['GD'],r['GF'],tie[r['Team']]),reverse=True)
    return table,fixtures

def league(teams,seed=42,home_advantage=None):
    entries,plan=_prepare(teams,home_advantage)
    return _sample(entries,plan,seed)

def expected_standings(teams,home_advantage=None):
    """Deterministic model expectations, not an integer-score season result."""
    entries,plan=_prepare(teams,home_advantage)
    rows={e['name']:{'Team':e['name'],'P':0,'Expected wins':0.,'Expected draws':0.,'Expected losses':0.,
                     'Expected GF':0.,'Expected GA':0.,'Expected GD':0.,'Expected points':0.} for e in entries}
    fixtures=[]
    for game in plan:
        w,d,l=game['probabilities']
        for name,win,draw,loss,gf,ga in ((game['home'],w,d,l,game['h'],game['a']),(game['away'],l,d,w,game['a'],game['h'])):
            row=rows[name];row['P']+=1;row['Expected wins']+=win;row['Expected draws']+=draw;row['Expected losses']+=loss
            row['Expected GF']+=gf;row['Expected GA']+=ga;row['Expected GD']=row['Expected GF']-row['Expected GA']
            row['Expected points']+=3*win+draw
        fixtures.append({'Home':game['home'],'Away':game['away'],'Home win %':100*w,'Draw %':100*d,'Away win %':100*l,
                         'Home expected goals':game['h'],'Away expected goals':game['a']})
    table=sorted(rows.values(),key=lambda r:(round(r['Expected points'],12),round(r['Expected GD'],12)),reverse=True)
    return table,fixtures

def _wilson(wins,runs):
    z=1.95996398454;p=wins/runs;den=1+z*z/runs
    center=(p+z*z/(2*runs))/den
    half=z*math.sqrt(p*(1-p)/runs+z*z/(4*runs*runs))/den
    return 100*max(0,center-half),100*min(1,center+half)

def analyse(teams,runs=10000,seed=42):
    if not 1<=runs<=100000:raise ValueError('Runs must be 1..100000')
    entries,plan=_prepare(teams);wins={e['name']:0 for e in entries};points=dict.fromkeys(wins,0)
    unbeaten=dict.fromkeys(wins,0);positions=dict.fromkeys(wins,0)
    rng=random.Random(int(seed))
    for _ in range(runs):
        table,_=_sample(entries,plan,rng.getrandbits(64))
        wins[table[0]['Team']]+=1
        for position,row in enumerate(table,1):
            name=row['Team'];points[name]+=row['Pts'];positions[name]+=position;unbeaten[name]+=row['L']==0
    result=[]
    for name in wins:
        low,high=_wilson(wins[name],runs)
        result.append({'Team':name,'Title %':100*wins[name]/runs,'Average points':points[name]/runs,
                       'Average position':positions[name]/runs,'Unbeaten %':100*unbeaten[name]/runs,
                       'Title MC 95% low':low,'Title MC 95% high':high,'Runs':runs})
    return sorted(result,key=lambda r:(r['Title %'],r['Average points']),reverse=True)

def model_info():
    return {'version':MODEL_VERSION,'home_baseline':HOME_BASELINE,'away_baseline':AWAY_BASELINE,
            'baseline_seasons':BASELINE_SEASONS,'goal_model':'independent Poisson',
            'goal_coefficients':{'attack_minus_defence':.018,'control_difference':.008,'opposing_keeper':-.012},
            'validation':'scoring baseline calibrated to league aggregates; skill slopes remain heuristic, not forecast-validated'}
