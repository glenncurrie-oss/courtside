#!/usr/bin/env python3
"""Courtside NBL collector: official public schedule and completed-game box scores.
Configured pilot: Joshua (Josh) Bannan. No account, browser credentials or paid API.
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data' / 'nbl.json'
BASE = 'https://schedule.nbl.com.au/api/calendar'
ESPN = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nbl'
PROFILE = 'https://nbl.com.au/players/josh-bannan-6c291b79-410d-11f0-a3af-9dbbf7342624'
NAME = 'Joshua Bannan'
NBL_ID = '6c291b79-410d-11f0-a3af-9dbbf7342624'
ESPN_ID = '4702058'
KNOWN_TEAMS = {2023: ['Brisbane Bullets'], 2024: ['Brisbane Bullets'], 2025: ['Tasmania JackJumpers'], 2026: ['Tasmania JackJumpers']}
HEADSHOT = 'https://images.dc.connect.sportradar.com/b1sjj/5359c23ff63740f0b1bdc0c62fb37385?size=800&format=webp'
STAT_MAP = {'PTS':'points','REB':'rebounds','AST':'assists','MIN':'minutes','STL':'steals','BLK':'blocks','TO':'turnovers',
            'FGM':'field_goals_made','FGA':'field_goals_attempted','3PM':'three_points_made','3PA':'three_points_attempted',
            'FTM':'free_throws_made','FTA':'free_throws_attempted'}

def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent':'Courtside-NBL/1.0','Accept':'application/json'})
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.load(response)

def utc(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')

def date_of(match):
    return utc(datetime.fromtimestamp(match['starts_at_ms']/1000, timezone.utc))

def clean_team(name):
    return 'new zealand breakers' if str(name).lower() in ('nz breakers','bnz breakers','new zealand breakers') else ' '.join(str(name).lower().split())

def schedule_url(year):
    return BASE+'/schedule?'+urllib.parse.urlencode({'league':'nbl','limit':500,'offset':0,'year':year})

def match_url(mid):
    return BASE+'/match?'+urllib.parse.urlencode({'match':mid,'league':'nbl'})

def current_year(now):
    return now.year if now.month >= 7 else now.year-1

def resolve_roster():
    """Stable ESPN athlete ID, not a name-only guess. Require unique active roster."""
    payload=fetch(ESPN+'/teams')
    teams=payload['sports'][0]['leagues'][0]['teams']
    if len(teams)<10:
        raise ValueError('ESPN roster team list incomplete')
    def lookup(record):
        tid=record['team']['id']
        roster=fetch(ESPN+'/teams/'+str(tid)+'/roster')
        if not isinstance(roster.get('athletes'),list) or not roster['athletes']:
            raise ValueError('Roster empty for '+str(tid))
        return roster.get('team',{}).get('displayName'), [
            a for a in roster['athletes'] if str(a.get('id'))==ESPN_ID and
            str((a.get('status') or {}).get('type','active')).lower()=='active']
    matches=[]
    with ThreadPoolExecutor(max_workers=5) as pool:
        for team,athletes in pool.map(lookup,teams):
            if athletes and team:matches.append(team)
    if len(matches)!=1:
        raise ValueError(f'Expected one active roster match for {NAME}, found {matches}')
    return matches[0]

def load_schedule(year):
    result=fetch(schedule_url(year))
    rows=result.get('matches')
    if not isinstance(rows,list) or not rows or result.get('fallback') or result.get('year')!=year:
        raise ValueError(f'Invalid official {year} schedule')
    if result.get('total')!=len(rows) or len(rows)<30:
        raise ValueError(f'Official {year} schedule incomplete: {len(rows)}')
    valid=[m for m in rows if m.get('id') and m.get('starts_at_ms') and m.get('home',{}).get('name') and m.get('away',{}).get('name')
           and m.get('season_type')!='test']
    if len(valid)<30:
        raise ValueError(f'Official {year} schedule lacks sufficient valid games')
    return valid

def team_names(m):
    return m['home']['name'],m['away']['name']

def fixture(m,team,year):
    home,away=team_names(m)
    is_home=clean_team(home)==clean_team(team)
    official=[]
    for key in ('primary_broadcaster','secondary_broadcaster','tertiary_broadcaster','quarternary_broadcaster'):
        label=str((m.get(key) or {}).get('label') or '').lower()
        if ('disney' in label or 'espn' in label) and 'Disney+' not in official:
            official.append('Disney+')
        if ('9now' in label or '9go' in label) and '9Now' not in official:
            official.append('9Now')
    return {
        'player':NAME,'league':'NBL','team':home if is_home else away,'opponent':away if is_home else home,
        'home':is_home,'date':date_of(m),'status':'Scheduled','venue':m.get('venue_name') or '',
        'round':m.get('round_label'),'season':f'{year}-{str(year+1)[-2:]}','matchId':m['id'],
        'id':f'nbl:{m["id"]}:joshua-bannan',
        'broadcast':{'providers':official,'market':'AU','status':'verified' if official else 'unconfirmed',
                     'sourceUrl':schedule_url(year),'note':'Official NBL game-specific listings; team fixtures do not guarantee participation.'}
    }

def score_record(m, payload,year):
    match=payload.get('match')
    if not isinstance(match,dict) or match.get('phase')!='complete':
        raise ValueError('Game Centre match not completed')
    home,away=team_names(m)
    mh=(match.get('home_team') or {}).get('name');ma=(match.get('away_team') or {}).get('name')
    if tuple(map(clean_team,(home,away)))!=tuple(map(clean_team,(mh,ma))):
        raise ValueError('Game Centre team mismatch')
    if int(match.get('home_score'))!=int(m.get('home_score')) or int(match.get('away_score'))!=int(m.get('away_score')):
        raise ValueError('Game Centre final score differs from schedule')
    rows=match.get('player_match_statistics')
    if not isinstance(rows,list) or len(rows)<10:
        raise ValueError('Official box score missing or incomplete')
    totals=[r for r in rows if str(r.get('period'))=='0']
    if len(totals)<10 or len({clean_team((r.get('team') or {}).get('name')) for r in totals})<2:
        raise ValueError('Full-game box scores incomplete')
    found=[r for r in totals if NBL_ID in ((r.get('player') or {}).get('id'),(r.get('player') or {}).get('external_id'))]
    # Player can be absent or DNP; don't create zero stat games.
    if not found:return None
    if len(found)!=1:raise ValueError('Multiple player full-game rows')
    row=found[0]
    if row.get('participated') is False or str(row.get('minutes')) in ('00:00','0:00','0'):
        return None
    if any(row.get(k) is None for k in ('points','rebounds','assists','minutes')):
        raise ValueError('Required player stats missing')
    if row.get('participated') is not True and not row.get('minutes'):
        raise ValueError('Participation uncertain')
    team=(row.get('team') or {}).get('name')
    if clean_team(team) not in (clean_team(home),clean_team(away)):
        raise ValueError('Player team is not a fixture competitor')
    rec=fixture(m,team,year)
    rec['status']='Final'
    rec['teamScore']=m['home_score'] if rec['home'] else m['away_score']
    rec['opponentScore']=m['away_score'] if rec['home'] else m['home_score']
    rec['stats']={k:row[v] for k,v in STAT_MAP.items() if row.get(v) is not None}
    for a,b in [('fieldGoalsMade','field_goals_made'),('fieldGoalsAttempted','field_goals_attempted'),('threePointsMade','three_points_made'),('threePointsAttempted','three_points_attempted'),('freeThrowsMade','free_throws_made'),('freeThrowsAttempted','free_throws_attempted')]:
        if row.get(b) is not None:rec[a]=row[b]
    rec['headshot']=(row.get('player') or {}).get('image') or HEADSHOT
    rec.update({'source':match_url(m['id']),'sourcePlayerId':NBL_ID,'officialPlayerName':'Josh Bannan','seasonType':m.get('season_type')})
    return rec

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--backfill',action='store_true',help='Collect known NBL seasons back to 2023-24')
    args=parser.parse_args()
    now=datetime.now(timezone.utc);year=current_year(now)
    old=json.loads(OUT.read_text()) if OUT.exists() else {}
    games={g['id']:g for g in old.get('games',[]) if isinstance(g,dict) and g.get('id')}
    checked=set(old.get('checkedMatchIds',[]))
    histories={str(y):list(t) for y,t in KNOWN_TEAMS.items()}
    for y,t in old.get('trackedTeamsByYear',{}).items():
        histories[y]=list(set(histories.get(y,[])+t))
    current=resolve_roster()  # if roster unavailable, leave existing file untouched
    histories[str(year)]=sorted(set(histories.get(str(year),[])+[current]))
    rows=load_schedule(year)  # required for replacing schedule
    upcoming=[fixture(m,current,year) for m in rows if m.get('phase')=='upcoming' and
              datetime.fromtimestamp(m['starts_at_ms']/1000,timezone.utc)>=now and
              clean_team(current) in map(clean_team,team_names(m))]
    targets=[];warnings=[]
    def add_targets(season,rows):
        teams={clean_team(t) for t in histories.get(str(season),[])}
        for m in rows:
            if m.get('phase')=='complete' and m.get('home_score') is not None and m.get('away_score') is not None and m['id'] not in checked and teams.intersection(map(clean_team,team_names(m))):
                targets.append((season,m))
    add_targets(year,rows)
    if args.backfill:
        for y in sorted(int(y) for y in histories if int(y)<year):
            try:add_targets(y,load_schedule(y))
            except Exception as e:warnings.append(f'{y} schedule: {e}')
    def collect(item):
        y,m=item
        return m['id'], score_record(m,fetch(match_url(m['id'])),y)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures={pool.submit(collect,item):item for item in targets}
        for f in as_completed(futures):
            try:
                mid,rec=f.result()
                checked.add(mid)
                if rec:games[rec['id']]=rec
            except Exception as e:warnings.append(f'{futures[f][1]["id"]}: {e}')
    if not games and targets and warnings:
        raise ValueError('No verified individual game records; previous output preserved: '+str(warnings[:3]))
    records=sorted(games.values(),key=lambda g:g['date'],reverse=True)
    result={'league':'NBL','season':f'{year}-{str(year+1)[-2:]}','updatedAt':utc(now),
            'source':schedule_url(year),'playerProfiles':[{'name':NAME,'officialName':'Josh Bannan','aliases':['Josh Bannan'],'team':current,'league':'NBL','headshot':next((g['headshot'] for g in records if g.get('headshot')),HEADSHOT),'source':PROFILE,'sourcePlayerId':NBL_ID}],
            'games':records,'upcoming':sorted(upcoming,key=lambda g:g['date']),
            'checkedMatchIds':sorted(checked),'trackedTeamsByYear':histories,'warnings':warnings,
            'notes':'Official game-centre full-game totals only. DNP excluded. Current team checked against ESPN roster by athlete ID. Fixed pilot; watchlist entries are browser-local and not auto-registered.'}
    OUT.parent.mkdir(parents=True,exist_ok=True)
    temp=OUT.with_suffix('.tmp')
    temp.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    os.replace(temp,OUT)
    print(f'NBL: {NAME} -> {current}; {len(records)} verified game logs; {len(upcoming)} upcoming fixtures; {len(checked)} completed fixtures checked; {len(warnings)} warnings')
    print(f'Broadcasts: {sum("Disney+" in g["broadcast"]["providers"] for g in upcoming)} Disney+; {sum("9Now" in g["broadcast"]["providers"] for g in upcoming)} 9Now')
    for w in warnings[:10]:print('Warning:',w,file=sys.stderr)

if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(f'NBL collector failed; previous output preserved: {exc}',file=sys.stderr)
        sys.exit(1)
