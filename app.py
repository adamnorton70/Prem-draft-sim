import json
from pathlib import Path
import streamlit as st
from premier import PremierClient, CLUBS
from history import DATA, load_history, sync_history, manifest, load_catalogue, snapshot
from engine import rate, league, analyse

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
selected_clubs=st.sidebar.multiselect('Draft eligible clubs',sorted(club_names,key=lambda x:club_names[x]),default=[c for c in ['14','43'] if c in club_names],format_func=lambda c:club_names[c])
year_range=st.sidebar.slider('Draft season range (start years)',loaded_years[0],loaded_years[-1],(loaded_years[0],loaded_years[-1])) if len(loaded_years)>1 else (loaded_years[0],loaded_years[0])
selected_years=list(range(year_range[0],year_range[1]+1))
# Rate against ALL imported history first, then filter the draft pool.
players=[p for p in players if p['club_id'] in selected_clubs and p['season'] in selected_years]
if not players:
    st.info('No eligible players. Adjust club, season or appearance filters.');st.stop()
labels={f"{p['name']} · {p['season']}/{str(p['season']+1)[2:]} · {club_names[p['club_id']]}":p for p in players}
st.caption(f"Draft pool: {len({p['player_id'] for p in players}):,} distinct players, {len(players):,} season versions. Each player may be drafted once.")
with st.expander('Inspect ratings and data coverage'):
    st.dataframe([{'Player':k,'Position':p['position'],'Basis':p['rate_basis'],**p['ratings'],**{f'{a} coverage':v for a,v in p['coverage'].items()}} for k,p in labels.items()])
    st.caption('Before 2006/07 only goals and assists enter ratings; partial event counts are excluded. Missing abilities use neutral 50. Players without minutes use a separate per-appearance comparison cohort. Broad positions only; detailed tactical roles are not implemented.')
count=st.number_input('Number of teams',2,8,4)
teams=[]
for i in range(int(count)):
    with st.expander(f'Team {i+1}',expanded=True):
        name=st.text_input('Manager/team name',f'Team {i+1}',key=f'name{i}')
        key=f'xi{i}'
        if key in st.session_state:
            st.session_state[key]=[x for x in st.session_state[key] if x in labels]
        chosen=st.multiselect('Starting XI',list(labels),key=key,max_selections=11)
        teams.append({'name':name,'players':[labels[k] for k in chosen]})
seed=st.number_input('Random seed',0,2**32-1,42)
runs=st.select_slider('Repeated leagues',options=[100,1000,5000,10000],value=1000)
if st.button('Simulate mini-league'):
    try:
        table,fixtures=league(teams,int(seed))
        st.session_state['result']={'teams':teams,'seed':int(seed),'table':table,'fixtures':fixtures,'probabilities':analyse(teams,runs,int(seed))}
    except ValueError as e:
        st.error(str(e))
result=st.session_state.get('result')
if result:
    st.caption('Results reflect the last simulated lineups. Simulate again after changing your selections.')
    st.subheader('League table');st.dataframe(result['table'])
    st.subheader('Fixtures');st.dataframe(result['fixtures'])
    st.subheader('Title chances');st.dataframe(result['probabilities'])
    st.download_button('Download teams and results',json.dumps(result,indent=2),'draft_results.json')
