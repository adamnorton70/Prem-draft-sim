import json
from pathlib import Path
import streamlit as st
from premier import PremierClient, CLUBS
from engine import rate, league, analyse

st.set_page_config(page_title='Premier League Draft Simulator',layout='wide')
st.title('Premier League Draft Simulator')
st.caption('Official player-season data • experimental, uncalibrated match model')
client=PremierClient()
try:
    seasons=client.seasons()
except Exception as e:
    st.error(f'Cannot load official season catalogue: {e}'); st.stop()
ids=sorted([s['start_year'] for s in seasons],reverse=True)
selected=st.sidebar.multiselect('Import seasons (start year)',ids,default=[2023] if 2023 in ids else ids[:1])
clubs=st.sidebar.multiselect('Clubs',list(CLUBS),default=list(CLUBS))
st.sidebar.caption('Ratings are relative to the imported clubs and seasons. Importing only two clubs is not a league-wide benchmark.')
if st.sidebar.button('Fetch official statistics'):
    try:
        records=[]
        with st.spinner('Fetching and caching official records…'):
            for season in selected:
                for club in clubs:
                    records.extend(client.club_season(season,CLUBS[club]))
        if not records: raise ValueError('No records returned for these filters')
        Path('data').mkdir(exist_ok=True)
        Path('data/players.json').write_text(json.dumps(records,indent=2))
        st.session_state['records']=records
        st.success(f'Loaded {len(records)} player-club-season records')
    except Exception as e:
        st.error(str(e))
if 'records' not in st.session_state and Path('data/players.json').exists():
    st.session_state['records']=json.loads(Path('data/players.json').read_text())
if 'records' not in st.session_state:
    st.info('Choose seasons and fetch statistics to start. No fictional player data is included.');st.stop()
minimum=st.sidebar.slider('Minimum season minutes',90,2000,900,90)
players=rate(st.session_state['records'],minimum)
if not players:
    st.warning('No eligible records. Older seasons may not contain minutes played.');st.stop()
labels={f"{p['name']} · {p['season']}/{str(p['season']+1)[2:]} · {next((k for k,v in CLUBS.items() if v==p['club_id']),p['club_id'])}":p for p in players}
with st.expander('Inspect ratings and data coverage'):
    st.dataframe([{'Player':k, 'Position':p['position'],**p['ratings'],**{f'{a} coverage':v for a,v in p['coverage'].items()}} for k,p in labels.items()])
    st.caption('Coverage 0 means a neutral estimate, not an observed rating. Missing counters remain unknown. These are broad positions; detailed tactical roles and out-of-position penalties are not implemented.')
count=st.number_input('Number of teams',2,8,4)
teams=[]
for i in range(int(count)):
    with st.expander(f'Team {i+1}',expanded=True):
        name=st.text_input('Manager/team name',f'Team {i+1}',key=f'name{i}')
        chosen=st.multiselect('Starting XI',list(labels),key=f'xi{i}',max_selections=11)
        teams.append({'name':name,'players':[labels[k] for k in chosen]})
seed=st.number_input('Random seed',0,2**32-1,42)
runs=st.select_slider('Repeated leagues',options=[100,1000,5000,10000],value=1000)
if st.button('Simulate mini-league'):
    try:
        table,fixtures=league(teams,int(seed))
        st.subheader('League table');st.dataframe(table)
        st.subheader('Fixtures');st.dataframe(fixtures)
        st.subheader('Title chances');st.dataframe(analyse(teams,runs,int(seed)))
        st.download_button('Download teams and results',json.dumps({'teams':teams,'seed':int(seed),'table':table,'fixtures':fixtures},indent=2),'draft_results.json')
    except ValueError as e:
        st.error(str(e))
