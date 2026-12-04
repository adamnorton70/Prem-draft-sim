import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import streamlit as st
from premier import PremierClient, CLUBS
from history import DATA, load_history, sync_history, manifest, load_catalogue, snapshot, atomic_json
from engine import rate, league, analyse

# Official profile role classifications, restricted to Premier League records.
# Not an exhaustive audit of the position played in every individual match.
POSITION_NAMES = {
    'GK':'Goalkeeper', 'LB':'Left-back', 'CB':'Centre-back', 'RB':'Right-back',
    'LWB':'Left wide-back (LB/LWB)', 'RWB':'Right wide-back (RB/RWB)',
    'DM':'Defensive midfield', 'CM':'Central midfield', 'CAM':'Attacking midfield',
    'LM':'Left midfield', 'RM':'Right midfield', 'LW':'Left wing', 'RW':'Right wing', 'ST':'Striker',
}
FORMATION_ROWS = {
    '4-3-3': [('GK',),('LB','CB1','CB2','RB'),('DM','CM1','CM2'),('LW','ST','RW')],
    '4-4-2': [('GK',),('LB','CB1','CB2','RB'),('LM','CM1','CM2','RM'),('ST1','ST2')],
    '4-2-3-1': [('GK',),('LB','CB1','CB2','RB'),('DM1','DM2'),('LW','CAM','RW'),('ST',)],
    '3-5-2': [('GK',),('CB1','CB2','CB3'),('LWB','CM1','DM','CM2','RWB'),('ST1','ST2')],
    '3-4-3': [('GK',),('CB1','CB2','CB3'),('LWB','CM1','CM2','RWB'),('LW','ST','RW')],
    '4-1-2-1-2': [('GK',),('LB','CB1','CB2','RB'),('DM',),('CM1','CM2'),('CAM',),('ST1','ST2')],
    '5-3-2': [('GK',),('LWB','CB1','CB2','CB3','RWB'),('CM1','DM','CM2'),('ST1','ST2')],
    '4-5-1': [('GK',),('LB','CB1','CB2','RB'),('LM','CM1','DM','CM2','RM'),('ST',)],
}

def slot_role(slot):
    return slot.rstrip('1234567890')

def roles_from_pl_records(records):
    """Map official realPosition + side classifications; never infer from foot.
    CM includes central attacking/defensive midfield classifications. Generic
    winger records cover wide midfield/wing; side-specific strikers cover wide
    forwards. A wide-back slot explicitly admits its same-side full-back role.
    """
    roles=set()
    for record in records:
        position=(record.get('position') or '').casefold()
        if position in ('goalkeeper','gk'):
            roles.add('GK')
        detail=record.get('extendedPosition') or {}
        kind=''.join(c for c in str(detail.get('realPosition') or '').casefold() if c.isalpha())
        side=str(detail.get('realPositionSide') or '').casefold()
        left,right='left' in side,'right' in side
        centre='centre' in side or 'center' in side or 'central' in side
        if kind in ('goalkeeper','keeper'):roles.add('GK')
        elif kind in ('centreback','centerback','centraldefender','centredefender','centerdefender'):
            roles.add('CB')
        elif kind in ('fullback','wingback'):
            if left:roles.add('LB' if kind=='fullback' else 'LWB')
            if right:roles.add('RB' if kind=='fullback' else 'RWB')
        elif kind=='defender' and centre:
            roles.add('CB')
        elif kind in ('defensivemidfielder','defensivemidfield'):
            if centre:roles.update(('DM','CM'))
            if left:roles.add('LM')
            if right:roles.add('RM')
        elif kind in ('attackingmidfielder','attackingmidfield'):
            if centre:roles.update(('CAM','CM'))
            if left:roles.update(('LM','LW'))
            if right:roles.update(('RM','RW'))
        elif kind in ('midfielder','centralmidfielder','centremidfielder','centermidfielder'):
            if centre or kind!='midfielder':roles.add('CM')
            if left:roles.add('LM')
            if right:roles.add('RM')
        elif kind in ('winger','widemidfielder'):
            if left:roles.update(('LM','LW'))
            if right:roles.update(('RM','RW'))
        elif kind in ('striker','secondstriker','forward','centreforward','centerforward','attacker'):
            if centre or (not left and not right and kind in ('striker','secondstriker','centreforward','centerforward')):roles.add('ST')
            if left:roles.add('LW')
            if right:roles.add('RW')
    return sorted(roles)

def roles_from_official_profile(source):
    if not isinstance(source,list):
        raise ValueError('Official player-profile schema changed')
    pl=[r for r in source if str((r.get('id') or {}).get('competitionId'))=='8']
    return roles_from_pl_records(pl)

def can_fill_slot(roles,slot):
    role=slot_role(slot)
    required={'LB','LWB'} if role=='LWB' else {'RB','RWB'} if role=='RWB' else {role}
    return bool(set(roles)&required)

def position_for_slot(slot):
    role=slot_role(slot)
    if role=='GK':return 'Goalkeeper'
    if role in ('LB','CB','RB','LWB','RWB'):return 'Defender'
    if role in ('DM','CM','CAM','LM','RM'):return 'Midfielder'
    return 'Forward'

# Updated by the release builder from saved official /v2/players/{id} responses.
BUILTIN_POSITION_ROLES = {"100059":["LB"],"100180":["RB"],"10089":["LM","LW"],"102826":["LB"],"103025":["LM","LW","RM","RW"],"10367":[],"103912":["LM","LW","RM","RW"],"103955":["LW","RW","ST"],"104542":["GK"],"10602":[],"1071":[],"10726":[],"10790":[],"10866":["ST"],"1090":[],"110979":["CAM","CM","LM","LW","RM","RW"],"112":[],"112338":["CM","RM"],"11248":["CB"],"114283":["CAM","CM","LM","LW","RM","RW"],"116535":["GK"],"116643":["CM","DM"],"11675":[],"1170":["GK"],"1181":[],"1184":[],"1187":[],"118748":["LM","LW","RM","RW","ST"],"1188":["CM","DM"],"1190":[],"1191":[],"11958":["LB"],"11991":["ST"],"12002":["LM","LW","RM","RW"],"1201":[],"1202":[],"1211":[],"121145":["RB"],"121160":["GK"],"1212":["RM","RW"],"122798":["LB"],"1231":["LW","RW","ST"],"1242":[],"12450":["CB"],"1249":[],"126184":["CB"],"12875":[],"1315":[],"13308":["LM","LW","RM","RW"],"13310":["LB"],"13594":["CAM","CM","LM","LW","RM","RW"],"1374":[],"1413":["LB"],"14402":["ST"],"1451":[],"14664":["CM"],"146941":["CB"],"14926":["LB"],"15076":["CM","DM"],"15107":["CAM","CM","LM","LW","RM","RW"],"15157":["CAM","CM","LB","LM","LW","RB","RM","RW"],"15276":["CM"],"152760":["ST"],"15312":["CB"],"1553":["RB"],"1563":[],"15664":["GK"],"15674":[],"15749":["GK"],"158983":["CM","DM"],"159":[],"1590":["GK"],"16129":[],"16178":[],"16183":[],"16192":[],"1623":[],"1632":["CM","LM"],"1650":[],"165809":["CAM","CM","LM","LW"],"16884":[],"169187":["RB"],"16948":[],"1695":[],"16967":[],"16975":["GK"],"1698":[],"16986":[],"17049":[],"17058":[],"17088":[],"1710":["ST"],"171287":["CB"],"171314":["CB"],"17155":["ST"],"1716":[],"17271":["LB"],"17336":["LB"],"1739":[],"1745":["CM"],"1747":[],"17476":["CB"],"17500":["ST"],"175592":["CM"],"1764":["CB"],"1765":["ST"],"1770":[],"17740":["RM","RW"],"17748":[],"1782":["GK"],"1784":[],"1788":[],"1789":[],"1791":[],"1793":[],"1794":[],"1795":["ST"],"1796":[],"1797":[],"1798":[],"1799":[],"1800":[],"1803":["GK"],"1805":[],"1806":[],"1808":[],"1809":["CB"],"1812":["CM"],"1813":[],"1814":["CAM","CM","DM"],"1820":[],"182156":["CAM","CM","LM","LW","RM","RW"],"1822":["GK"],"18301":[],"1838":[],"1853":[],"1864":[],"1872":[],"18759":["RB"],"19053":["CB"],"1922":[],"1927":[],"1940":["LB"],"194634":["LW","RW","ST"],"19520":["LM","LW","RM","RW"],"19534":["CM","DM"],"1964":[],"1968":[],"197464":["CB"],"19921":["CM","LM","RM"],"19959":["LM","LW","RM","RW"],"200720":["GK"],"20208":["CM","LM"],"20310":["GK"],"20312":["ST"],"2041":[],"204716":["CB"],"20481":["CM"],"2049":[],"20492":["RB"],"204936":["GK"],"2051":["CM"],"2055":[],"205651":["LW","RW","ST"],"2058":[],"206325":["CAM","CM","LB"],"20658":["RB"],"2066":[],"20664":["CAM","CM","LM","LW","RM","RW"],"206915":["CM"],"209036":["CB"],"209244":["CAM","CM","RM","RW"],"21094":["CB"],"211975":["CB"],"215379":["CM"],"216094":["RB"],"2161":[],"219168":["ST"],"220566":["CM"],"223094":["ST"],"224444":["CM","RM"],"22488":[],"2272":[],"2289":[],"2336":[],"2414":[],"243016":["CAM","CM","LM","LW","RM","RW"],"243298":["ST"],"244731":["LM","LW","RM","RW"],"248875":["LM","LW","RM","RW"],"26725":["LB"],"26793":["CB"],"27789":["CM","DM"],"27792":[],"28554":["CAM","CM","LM","LW","RM","RW"],"2912":["GK"],"3201":["GK"],"32644":["CM","DM"],"33148":["GK"],"33871":["CB"],"3429":[],"3508":[],"3628":[],"3646":[],"3657":[],"3658":["RM","RW"],"3663":[],"3665":["LB"],"37572":["ST"],"3759":[],"3763":[],"3773":["ST"],"37748":["RB"],"38328":["ST"],"38454":["CB"],"38462":["RB"],"3897":["ST"],"39155":["CAM","CM","LM","LW","RM","RW"],"39336":["LW","RW","ST"],"3949":[],"3952":["GK"],"39680":[],"39888":["CM"],"40142":["ST"],"40555":["CM"],"40615":["LB"],"4069":[],"40691":["CB"],"40755":["ST"],"40784":["CB"],"4098":["LB"],"4106":[],"4156":[],"41733":["CAM","CM","LM","LW","RM","RW"],"41823":["CM","LM"],"4223":[],"424876":["CAM","CM","LM","LW","RM","RW"],"42493":["LW","RW","ST"],"42544":["ST"],"42593":["LB"],"42892":["ST"],"43191":["CM"],"433036":["CM"],"437730":["LM","LW","RM","RW","ST"],"438234":["LW","RW","ST"],"441266":["CM"],"441428":["CB"],"44354":["LB"],"444884":["CAM","CM","LM","LW","RM","RW"],"447203":["ST"],"448514":["LB"],"461358":["ST"],"465351":["CM"],"465694":["CM"],"466052":[],"4719":["RM","RW"],"472769":["CM","LB","LM"],"4738":["GK"],"477064":["RB"],"477424":["CB"],"492777":["RB"],"494595":["CAM","CM","LM","LW","RM","RW"],"50232":["CAM","CM","LM","LW","RM","RW"],"5047":[],"510281":["RM","RW"],"510663":["ST"],"51917":["GK"],"52538":["CM","DM"],"544877":["LB"],"54861":["ST"],"5543":["GK"],"55548":["CM"],"56979":["CM","RM"],"57001":["ST"],"57112":["CB"],"57328":["RB"],"57410":["CB"],"578153":["CB"],"58621":["RB"],"58786":["RB"],"5926":[],"59859":["CM"],"606702":["CB"],"60914":["CB"],"6112":[],"61366":["CAM","CM","LM","LW","RM","RW"],"61558":["CM"],"6219":["CB"],"6227":[],"6286":["ST"],"6500":[],"6557":["LM","LW","RM","RW"],"6559":[],"66797":["GK"],"670":[],"6769":["CM","DM"],"6783":[],"68312":["CAM","CM","LM","LW","RM","RW"],"6851":["GK"],"7551":["CB"],"7666":[],"7815":[],"7982":["GK"],"7984":[],"7989":[],"7993":[],"7995":[],"8003":[],"81880":["CAM","CM","LM","LW","RM","RW"],"8425":[],"8432":["GK"],"84583":["CAM","CM","LM","LW","RM","RW"],"84702":["CB"],"8821":[],"88248":["GK"],"8883":[],"8887":[],"89088":["RB"],"9":["GK"],"9047":["LB","RB"],"9084":[],"91651":["CM"],"91979":["RB"],"92217":["LW","RW","ST"],"942":[],"9505":[],"9509":[],"9511":[],"9562":["LM","LW"],"97032":["CB"],"97299":["CB"],"9766":[],"99323":["LM","LW","RM","RW"]}  # POSITION_DATA_MARKER


# "Best" is one position-weighted overall season rating. The same three
# seasons supply every averaged ability; abilities never cherry-pick years.
SEASON_SCORE_WEIGHTS = {
    'Goalkeeper': {'keeping':.85,'control':.15},
    'Defender': {'defence':.65,'control':.20,'creation':.10,'attack':.05},
    'Midfielder': {'control':.35,'creation':.30,'defence':.20,'attack':.15},
    'Forward': {'attack':.65,'creation':.25,'control':.10},
}

def season_score(player):
    weights=SEASON_SCORE_WEIGHTS.get(player['position'],{'attack':.25,'creation':.25,'control':.25,'defence':.25})
    return sum(player['ratings'].get(key,50)*weight for key,weight in weights.items())

def combine_best_seasons(records,club_ids=None,years=None):
    """One player; top THREE DISTINCT years across the selected clubs.
    Same-year transfers are blended by recorded minutes (or appearances where
    minutes are unavailable). Selected years then receive equal weight.
    Existing minutes/appearance eligibility is applied by rate(), upstream.
    """
    clubs=set(club_ids) if club_ids is not None else None
    year_filter=set(years) if years is not None else None
    buckets={}
    for row in records:
        if clubs is not None and row['club_id'] not in clubs:continue
        if year_filter is not None and row['season'] not in year_filter:continue
        buckets.setdefault(row['player_id'],{}).setdefault(row['season'],[]).append(row)
    output=[]
    for pid,year_rows in buckets.items():
        seasons=[]
        all_rows=[r for rows in year_rows.values() for r in rows]
        for year,parts in year_rows.items():
            minutes=[r['stats'].get('timePlayed') for r in parts]
            apps=[r['stats'].get('appearances',r['stats'].get('gamesPlayed')) for r in parts]
            if all(v is not None and v>0 for v in minutes):weights=minutes
            elif all(v is not None and v>0 for v in apps):weights=apps
            else:weights=[1]*len(parts)
            total=sum(weights)
            representative=max(zip(parts,weights),key=lambda item:item[1])[0]
            ratings={k:sum(r['ratings'][k]*w for r,w in zip(parts,weights))/total for k in representative['ratings']}
            coverage={k:sum(r.get('coverage',{}).get(k,0)*w for r,w in zip(parts,weights))/total for k in representative.get('coverage',{})}
            annual={'season':year,'position':representative['position'],'ratings':ratings,'coverage':coverage,
                    'club_ids':sorted({r['club_id'] for r in parts}),
                    'minutes':sum(v for v in minutes if v is not None),
                    'appearances':sum(v for v in apps if v is not None)}
            annual['score']=season_score(annual)
            seasons.append(annual)
        seasons.sort(key=lambda r:(r['score'],r['minutes'],r['appearances'],r['season']),reverse=True)
        chosen=seasons[:3]
        count=len(chosen)
        latest=max(all_rows,key=lambda r:r['season'])
        output.append({'player_id':pid,'name':latest['name'],'position':chosen[0]['position'],
                       'stats':{},'ratings':{k:sum(s['ratings'][k] for s in chosen)/count for k in chosen[0]['ratings']},
                       'coverage':{k:sum(s['coverage'][k] for s in chosen)/count for k in chosen[0]['coverage']},
                       'rate_basis':'best_seasons_average','season_count':count,
                       'contributing_seasons':chosen,
                       'club_ids':sorted({cid for s in chosen for cid in s['club_ids']}),
                       'eligible_season_count':len(seasons)})
    return output

def player_season_text(player,club_names):
    if 'contributing_seasons' not in player:
        return f"{player['season']}/{str(player['season']+1)[2:]} · {club_names[player['club_id']]}"
    return '; '.join(f"{s['season']}/{str(s['season']+1)[2:]} ({', '.join(club_names[cid] for cid in s['club_ids'])})" for s in player['contributing_seasons'])

def player_rating_basis(player):
    if 'contributing_seasons' not in player:return 'Individual season'
    n=player['season_count']
    return 'Best available season' if n==1 else f'Best {n} seasons — average'


st.set_page_config(page_title='Premier League Draft Simulator',layout='wide')
st.title('Premier League Draft Simulator')
st.caption('Official player-season data • experimental, uncalibrated match model')

@st.cache_data(show_spinner=False)
def read_records(signature):
    rows=load_history()
    # Also support a freshly extracted original prototype with just players.json.
    if not rows and (DATA/'players.json').exists():
        rows=json.loads((DATA/'players.json').read_text())
    return rows

files=list((DATA/'history').glob('*/*.json'))
snapshot_file=DATA.parent/'history_snapshot.json.gz'
signature=tuple(sorted((str(p),p.stat().st_mtime_ns) for p in files+[snapshot_file,DATA/'players.json'] if p.exists()))
records=read_records(signature)
catalogue_path=DATA/'catalogue.json'
catalogue=load_catalogue()
years=sorted({int(y) for y in catalogue['seasons']}|{r['season'] for r in records},reverse=True)
with st.sidebar.expander('Import official history'):
    st.caption('Saved records work without the feed. Downloads resume from the last completed club-season. Cloud restarts may discard new downloads: export a backup below.')
    scope=st.selectbox('Download scope',['City and Liverpool — all seasons','Entire Premier League — all clubs and seasons','Choose seasons'])
    chosen=st.multiselect('Season start years',years,default=years[:1]) if scope=='Choose seasons' else None
    refresh=st.checkbox('Refresh already downloaded records',False)
    if st.button('Download / resume history'):
        progress=st.progress(0); message=st.empty()
        def update(n,total,text):
            progress.progress(n/total if total else 1);message.write(f'{n}/{total}: {text}')
        try:
            sync_history(chosen,set(CLUBS.values()) if scope.startswith('City') else None,refresh,progress=update)
            st.cache_data.clear();st.rerun()
        except Exception as e:
            st.error(str(e))
            st.caption('Completed downloads were saved. Click Reload saved records below to use them.')
    if st.button('Reload saved records'):
        st.cache_data.clear();st.rerun()

if not records:
    st.info('Download official history from the sidebar to begin.');st.stop()
club_names={r['club_id']:r.get('club_name',next((k for k,v in CLUBS.items() if v==r['club_id']),r['club_id'])) for r in records}
loaded_years=sorted({r['season'] for r in records})
st.write(f"{len(records):,} player-club-season records · {len({r['player_id'] for r in records}):,} players · {len(club_names)} clubs · {loaded_years[0]}/{str(loaded_years[0]+1)[2:]}–{loaded_years[-1]}/{str(loaded_years[-1]+1)[2:]}")
status=manifest()
st.caption(f"{len(status.get('completed',{}))} saved club-seasons. Coverage is limited to downloaded clubs; use Entire Premier League to expand the benchmark.")
if status.get('errors'): st.warning(f"{len(status['errors'])} imports need retrying. See the coverage report below.")
with st.expander('Coverage report and backup'):
    warnings=dict(snapshot().get('warnings',{}))
    for path in files:
        packet=json.loads(path.read_text())
        warnings[f"{packet['season']}/{packet['club_id']}"]=packet.get('warnings',[])
    warning_count=sum(len(v) for v in warnings.values())
    st.caption(f'{warning_count} unidentified source rows are excluded from the draft pool; their original records are retained for review.')
    coverage=[]
    for year,season in sorted(catalogue['seasons'].items()):
        expected=[str(c['id']) for c in season['clubs']]
        downloaded={r['club_id'] for r in records if r['season']==int(year)}
        coverage.append({'Season':season['label'],'Clubs saved':len(downloaded),'Clubs expected':len(expected),'All clubs downloaded':set(expected)<=downloaded,'Unidentified source rows':sum(len(v) for k,v in warnings.items() if k.startswith(year+'/'))})
    st.dataframe(coverage)
    st.download_button('Download player-data backup',json.dumps(records,separators=(',',':')),'players.json')
    if status.get('errors'): st.json(status['errors'])

minimum=st.sidebar.slider('Minimum season minutes',0,2000,900,100)
min_apps=st.sidebar.slider('Minimum appearances when minutes unavailable',1,30,10)
@st.cache_data(show_spinner='Calculating player ratings…')
def rated(signature,minimum,min_apps):
    return rate(read_records(signature),minimum,min_apps)
players=rated(signature,minimum,min_apps)
all_clubs=st.sidebar.toggle('All clubs',value=False,key='all_clubs')
if all_clubs:
    selected_clubs=list(club_names)
    st.sidebar.caption(f'All {len(selected_clubs)} clubs are eligible.')
else:
    selected_clubs=st.sidebar.multiselect('Draft eligible clubs',sorted(club_names,key=lambda x:club_names[x]),default=[c for c in ['14','43'] if c in club_names],format_func=lambda c:club_names[c])
individual_seasons=st.sidebar.toggle('Select individual seasons',value=False,key='individual_seasons')
year_range=st.sidebar.slider('Draft season range (start years)',loaded_years[0],loaded_years[-1],(loaded_years[0],loaded_years[-1])) if len(loaded_years)>1 else (loaded_years[0],loaded_years[0])
selected_years=list(range(year_range[0],year_range[1]+1))
# Rate against ALL imported history first, then filter the draft pool.
players=[p for p in players if p['club_id'] in selected_clubs and p['season'] in selected_years]
if not players:
    st.info('No eligible players. Adjust club, season or appearance filters.');st.stop()
if not individual_seasons:
    players=combine_best_seasons(players,selected_clubs,selected_years)
name_counts={}
for p in players:name_counts[p['name']]=name_counts.get(p['name'],0)+1
labels={}
for p in players:
    if individual_seasons:
        label=f"{p['name']} · {player_season_text(p,club_names)}"
    else:
        label=p['name']
        if name_counts[p['name']]>1:
            label+=f" · {p['position']} · {', '.join(club_names[c] for c in p['club_ids'])}"
    if label in labels:label+=f" [{p['player_id']}]"
    labels[label]=p
previous_labels=st.session_state.get('_draft_label_player_ids',{})
preferred={}
for label,p in labels.items():
    pid=p['player_id']
    if pid not in preferred or (individual_seasons and season_score(p)>season_score(labels[preferred[pid]])):
        preferred[pid]=label
mode_text='individual season versions' if individual_seasons else 'combined players'
st.caption(f"Draft pool: {len(labels):,} {mode_text}. Each player may be drafted once.")
if not individual_seasons:
    st.caption('Combined history: average ratings from the best three eligible seasons across the selected clubs and year range. If fewer than three qualify, use all available. Existing minutes/appearance thresholds still apply.')
with st.expander('Inspect ratings and data coverage'):
    st.dataframe([{'Player':k,'Position':p['position'],'Rating basis':player_rating_basis(p),'Seasons used':player_season_text(p,club_names),**p['ratings'],**{f'{a} coverage':v for a,v in p['coverage'].items()}} for k,p in labels.items()])
    st.caption('Best seasons are ranked by a position-weighted overall rating: goalkeepers emphasise keeping, defenders defence, midfielders control/creation and forwards attack. The same selected seasons supply every averaged ability. A transfer year counts once; selected club stints are blended by minutes, or appearances when minutes are unavailable. The selected years are then averaged equally.')
    st.caption('Before 2006/07 only goals and assists enter ratings; other abilities use neutral estimates. Players without minutes use separate per-appearance comparisons. Detailed role eligibility is handled separately below.')
# Use bundled official position classifications offline, then overlay records
# fetched for newly selected clubs. No arbitrary Defender -> LB/CB/RB fallback.
position_roles=dict(BUILTIN_POSITION_ROLES)
role_file=DATA/'position_roles.json'
if role_file.exists():
    position_roles.update(json.loads(role_file.read_text()))
for p in players:
    if p['position']=='Goalkeeper':
        position_roles[p['player_id']]=sorted(set(position_roles.get(p['player_id'],[]))|{'GK'})
# Manual additions stay private to this draft session and are labelled below.
confirmed=st.session_state.get('confirmed_position_roles',{})
for pid,roles in confirmed.items():
    position_roles[pid]=sorted(set(position_roles.get(pid,[]))|set(roles))
pool_ids={p['player_id'] for p in players}
player_names={p['player_id']:p['name'] for p in players}
with st.sidebar.expander('Confirm an additional historic role'):
    st.caption('Older profiles can lack specific roles, and profile classifications may omit secondary positions. Add a role only if you know the player has played it. These additions apply to your current draft session.')
    who=st.selectbox('Player',sorted(pool_ids,key=lambda pid:player_names[pid].casefold()),index=None,format_func=lambda pid:player_names.get(pid,str(pid)),key='confirm_role_player')
    additions=st.multiselect('Confirmed roles',list(POSITION_NAMES),format_func=lambda role:f'{role} · {POSITION_NAMES[role]}',key='confirm_role_values')
    if st.button('Add confirmed roles',disabled=not who or not additions):
        confirmed[who]=sorted(set(confirmed.get(who,[]))|set(additions))
        st.session_state['confirmed_position_roles']=confirmed
        st.rerun()
    if confirmed:
        st.caption('Your role additions: '+ '; '.join(f"{player_names.get(pid,pid)}: {', '.join(roles)}" for pid,roles in confirmed.items()))

missing=sorted(pool_ids-set(position_roles))
unknown=sum(not position_roles.get(pid) for pid in pool_ids)
with st.sidebar.expander('Position eligibility'):
    st.caption('Specific roles come from official Premier League player-profile records across their PL history. These classifications are not a match-by-match audit. Central midfield includes recorded central attacking/defensive midfield; wide-back slots admit the same-side full-back.')
    st.write(f'{len(pool_ids)-unknown}/{len(pool_ids)} players have a recorded or confirmed specific role.')
    if missing:
        st.caption(f'{len(missing)} player profiles need loading for this draft pool.')
    if st.button('Load positions for this draft pool',disabled=not missing):
        client=PremierClient(cache=DATA/'cache')
        saved=json.loads(role_file.read_text()) if role_file.exists() else {}
        bar=st.progress(0)
        def fetch_roles(pid):
            source=client.get('/v2/players/'+pid)
            return roles_from_official_profile(source)
        try:
            done=0
            with ThreadPoolExecutor(max_workers=3) as pool:
                for start in range(0,len(missing),3):
                    batch=missing[start:start+3]
                    futures=[pool.submit(fetch_roles,pid) for pid in batch]
                    errors=[]
                    for pid,future in zip(batch,futures):
                        try:
                            saved[pid]=future.result()
                            atomic_json(role_file,saved)
                            done+=1;bar.progress(done/len(missing))
                        except Exception as exc:errors.append(str(exc))
                    if errors:raise RuntimeError('; '.join(errors))
            st.rerun()
        except Exception as exc:
            st.error(f'Position loading stopped: {exc}. Completed profiles are saved; click again to resume.')
if unknown:
    st.info(f'{unknown} players in this pool have no loaded specific role and are hidden from position dropdowns. Load official records or confirm a known historic role in the sidebar.')

count=st.number_input('Number of teams',2,8,4)
count=int(count)
# Resolve every active selection before rendering any slot, so picks made in a
# later team are also unavailable to earlier teams on the next rerun.
active=[]
for i in range(count):
    fkey=f'formation_{i}'
    if st.session_state.get(fkey) not in FORMATION_ROWS:st.session_state[fkey]='4-3-3'
    for row in FORMATION_ROWS[st.session_state[fkey]]:
        active.extend((f'draft_{i}_{slot}',slot) for slot in row)
active_keys={key for key,slot in active}
for stale_key in list(st.session_state):
    if stale_key.startswith('draft_') and stale_key not in active_keys:
        del st.session_state[stale_key]
reserved={}
for key,slot in active:
    choice=st.session_state.get(key)
    old_pid=previous_labels.get(choice)
    if old_pid is not None and (choice not in labels or labels[choice]['player_id']!=old_pid):
        choice=preferred.get(old_pid)
        st.session_state[key]=choice
    player=labels.get(choice)
    if player is None or not can_fill_slot(position_roles.get(player['player_id'],[]),slot) or player['player_id'] in reserved:
        if choice is not None:st.session_state[key]=None
    else:
        reserved[player['player_id']]=key
st.session_state['_draft_label_player_ids']={label:p['player_id'] for label,p in labels.items()}
options_by_role={role:[label for label,p in labels.items() if can_fill_slot(position_roles.get(p['player_id'],[]),role)] for role in POSITION_NAMES}
for values in options_by_role.values():
    values.sort(key=lambda label:(labels[label]['name'].casefold(),-max((s['season'] for s in labels[label].get('contributing_seasons',[])),default=labels[label].get('season',0)),','.join(labels[label].get('club_ids',[labels[label].get('club_id','')]))))
teams=[]
tab_names=[st.session_state.get(f'name{i}',f'Team {i+1}') or f'Team {i+1}' for i in range(count)]
for i,tab in enumerate(st.tabs(tab_names)):
    with tab:
        name=st.text_input('Manager/team name',f'Team {i+1}',key=f'name{i}')
        formation=st.selectbox('Formation',list(FORMATION_ROWS),key=f'formation_{i}')
        selected=[];lineup=[]
        st.caption(('Choose a season version' if individual_seasons else 'Choose a player')+' for each position. Eligibility uses recorded PL roles plus any historic roles you confirm. Drafted players are hidden from other slots and teams.')
        for row_number,row in enumerate(FORMATION_ROWS[formation]):
            cols=st.columns(len(row))
            for column,slot in zip(cols,row):
                with column:
                    role=slot_role(slot);key=f'draft_{i}_{slot}'
                    choices=[label for label in options_by_role[role] if reserved.get(labels[label]['player_id'],key)==key]
                    label=st.selectbox(f'{slot} · {POSITION_NAMES[role]}',choices,index=None,key=key,
                                       placeholder='Choose player',disabled=not choices,
                                       help='Only players with a compatible recorded PL role or a role you have confirmed are shown. All season versions of a drafted player are reserved together.')
                    if not choices:st.caption('No eligible players available.')
                    if label:
                        p=labels[label]
                        selected.append({**p,'source_position':p['position'],'position':position_for_slot(slot),'selected_slot':slot})
                        lineup.append({'Slot':slot,'Player':p['name'],'Rating basis':player_rating_basis(p),'Seasons used':player_season_text(p,club_names)})
        st.caption(f'{len(selected)}/11 positions filled')
        if lineup:
            with st.expander('View selected XI'):st.dataframe(lineup,hide_index=True)
        teams.append({'name':name,'formation':formation,'players':selected})
seed=st.number_input('Random seed',0,2**32-1,42)
runs=st.select_slider('Repeated leagues',options=[100,1000,5000,10000],value=1000)
if st.button('Simulate mini-league',disabled=any(len(t['players'])!=11 for t in teams)):
    try:
        table,fixtures=league(teams,int(seed))
        st.session_state['result']={'teams':teams,'individual_seasons':individual_seasons,'seed':int(seed),'table':table,'fixtures':fixtures,'probabilities':analyse(teams,runs,int(seed))}
    except ValueError as e:
        st.error(str(e))
result=st.session_state.get('result')
if result:
    st.caption('Results reflect the last simulated lineups. Simulate again after changing your selections.')
    st.subheader('League table');st.dataframe(result['table'])
    st.subheader('Fixtures');st.dataframe(result['fixtures'])
    st.subheader('Title chances');st.dataframe(result['probabilities'])
    st.download_button('Download teams and results',json.dumps(result,indent=2),'draft_results.json')
