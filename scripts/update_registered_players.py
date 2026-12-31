#!/usr/bin/env python3
"""Courtside opt-in player registration. Public data, owner-approved GitHub issues only."""
import argparse, concurrent.futures, datetime as dt, json, os, re, sys, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
REGISTRY = DATA / 'player_registry.json'
FEED = DATA / 'registered_players.json'
DIRECTORY = DATA / 'au_player_directory.json'
CACHE = DATA / 'au_registration_cache.json'
ESPN = {'NBA':'nba','WNBA':'wnba','NCAA MBB':'mens-college-basketball','NCAA WBB':'womens-college-basketball'}
AU = {'NBL':'nbl','WNBL':'wnbl'}
TITLE = '[Courtside] Register players'
OWNER = 'glenncurrie-oss'
MAX_PLAYERS = 100
UTC = dt.timezone.utc
FIELDS = {'MIN':'minutes','PTS':'points','REB':'rebounds','AST':'assists','STL':'steals','BLK':'blocks','TO':'turnovers'}
UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
 
def read(path, default):
    return json.loads(path.read_text(encoding='utf8')) if path.exists() else default

def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, separators=(',',':'))+'\n',encoding='utf8')
    os.replace(tmp,path)

def fetch(url, token=None):
    headers={'User-Agent':'Courtside-player-registration/1.0','Accept':'application/json'}
    if token: headers.update(Authorization='Bearer '+token, Accept='application/vnd.github+json')
    with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=25) as r:
        return json.load(r)

def nowstr(now):
    return now.astimezone(UTC).isoformat(timespec='seconds').replace('+00:00','Z')

def date(value):
    try:
        v=dt.datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return v.astimezone(UTC) if v.tzinfo else None
    except (ValueError,TypeError):return None

def key(row):
    return row['league']+':'+str(row['sourceId'])

def validate_request(body):
    """No arbitrary URLs, shell text, names or executable input can enter registry."""
    if not isinstance(body,str) or len(body)>10000:raise ValueError('Invalid request size')
    obj=json.loads(body)
    if not isinstance(obj,dict) or obj.get('version')!=1 or not isinstance(obj.get('players'),list) or not 1<=len(obj['players'])<=15:
        raise ValueError('Expected 1–15 selected player IDs')
    out={}
    for p in obj['players']:
        if not isinstance(p,dict):raise ValueError('Malformed player')
        league=p.get('league'); ident=p.get('sourceId')
        if not isinstance(league,str) or not isinstance(ident,str):raise ValueError('Invalid player ID')
        if league in ESPN:
            if not re.fullmatch(r'[1-9][0-9]{0,11}',ident):raise ValueError('Invalid ESPN athlete ID')
        elif league in AU:
            if not UUID.fullmatch(ident):raise ValueError('Invalid Australian athlete ID')
        else:raise ValueError('Unsupported league')
        out[league+':'+ident]={'league':league,'sourceId':ident}
    return list(out.values())

def owner_issue(issue):
    return isinstance(issue,dict) and issue.get('title')==TITLE and (issue.get('user') or {}).get('login','').lower()==OWNER and issue.get('author_association')=='OWNER' and 'pull_request' not in issue

def open_requests():
    token=os.environ.get('GH_TOKEN')
    if not token:return []
    repo=os.environ.get('GITHUB_REPOSITORY','')
    if repo.lower()!=OWNER+'/courtside':raise ValueError('Unexpected repository')
    all_issues=[]
    for page in range(1,6):
        rows=fetch(f'https://api.github.com/repos/{repo}/issues?state=open&per_page=100&page={page}',token)
        if not isinstance(rows,list):raise ValueError('Issue list unavailable')
        all_issues.extend(x for x in rows if owner_issue(x))
        if len(rows)<100:break
    return all_issues

def espn_profile(row):
    slug=ESPN[row['league']]
    url=f'https://site.web.api.espn.com/apis/common/v3/sports/basketball/{slug}/athletes/{row["sourceId"]}'
    athlete=fetch(url).get('athlete') or {}
    if str(athlete.get('id'))!=row['sourceId'] or not athlete.get('displayName'):
        raise ValueError('Athlete not verified by ESPN')
    team=athlete.get('team') or {}
    return {**row,'name':athlete['displayName'],'team':team.get('displayName') or '', 'teamId':str(team.get('id') or ''),
            'headshot':(athlete.get('headshot') or {}).get('href'),'active':athlete.get('active') is True,
            'teamBasis':'ESPN player profile','source':'ESPN'}

def get_team_schedule(league,team_id,year,cache):
    k=(league,team_id,str(year))
    if k not in cache:
        slug=ESPN[league]; q=('?season='+str(year)) if year else ''
        data=fetch(f'https://site.api.espn.com/apis/site/v2/sports/basketball/{slug}/teams/{team_id}/schedule'+q)
        if not isinstance(data.get('events'),list):raise ValueError('Unexpected team schedule')
        cache[k]=data
    return cache[k]

def current_seasons(log):
    opts=next((f.get('options',[]) for f in log.get('filters',[]) if f.get('name')=='season'),[])
    return [str(o['value']) for o in opts if re.fullmatch(r'20\d\d',str(o.get('value','')))]

def parse_espn_log(log,profile,year,schedule_cache,errors):
    labels=log.get('labels') or []; events=log.get('events') or {}
    records={}
    for season in log.get('seasonTypes',[]):
        for category in season.get('categories',[]):
            for line in category.get('events',[]):
                eid=str(line.get('eventId') or '')
                event=events.get(eid) or {}; vals=line.get('stats')
                if not eid or not isinstance(vals,list) or len(vals)!=len(labels) or not labels:continue
                stats=dict(zip(labels,vals))
                if stats.get('MIN') in (None,'','--','DNP') or stats.get('PTS') in (None,'','--'):continue
                team=event.get('team') or {}; opp=event.get('opponent') or {}; tid=str(team.get('id') or '')
                if not tid or not opp.get('displayName'):continue
                home=str(event.get('homeTeamId'))==tid
                if not home and str(event.get('awayTeamId'))!=tid:continue
                score=event.get('homeTeamScore' if home else 'awayTeamScore')
                other=event.get('awayTeamScore' if home else 'homeTeamScore')
                if score is None or other is None:continue
                name=team.get('displayName') or team.get('abbreviation')
                when=event.get('gameDate')
                try:
                    schedule=get_team_schedule(profile['league'],tid,year,schedule_cache)
                    name=(schedule.get('team') or {}).get('displayName') or name
                    match=next((x for x in schedule['events'] if str(x.get('id'))==eid),None)
                    if match:when=match.get('date') or when
                except Exception as e:
                    errors.append(f'{profile["name"]} team schedule: {e}')
                    # cache failure for this run to avoid repeated requests
                    schedule_cache[(profile['league'],tid,str(year))]={'events':[],'team':{}}
                if not date(when) or not name:continue
                records[eid]={'id':eid,'espnEventId':eid,'player':profile['name'],'sourcePlayerId':profile['sourceId'],
                  'league':profile['league'],'team':name,'opponent':opp['displayName'],'date':when,'home':home,
                  'teamScore':score,'opponentScore':other,'status':'Final','stats':stats,'headshot':profile.get('headshot')}
                for label,a,b in (('FG','fieldGoalsMade','fieldGoalsAttempted'),('3PT','threePointsMade','threePointsAttempted'),('FT','freeThrowsMade','freeThrowsAttempted')):
                    m=re.fullmatch(r'(\d+)-(\d+)',str(stats.get(label,'')))
                    if m:records[eid].update({a:int(m[1]),b:int(m[2])})
    return list(records.values())

def espn_collect(profile, prior, now, schedule_cache, errors, backfill=False):
    slug=ESPN[profile['league']]
    url=f'https://site.web.api.espn.com/apis/common/v3/sports/basketball/{slug}/athletes/{profile["sourceId"]}/gamelog'
    log=fetch(url)
    if not isinstance(log.get('seasonTypes'),list):raise ValueError('Individual game log unavailable')
    current=next((str(f.get('value')) for f in log.get('filters',[]) if f.get('name')=='season'),None)
    if not current or not re.fullmatch(r'20\d\d',current):raise ValueError('Game log season unavailable')
    games=parse_espn_log(log,profile,current,schedule_cache,errors)
    if backfill or not prior:
        # Current season + up to two prior seasons; old games persist thereafter.
        for year in [y for y in current_seasons(log) if y!=current][:2]:
            try:
                past=fetch(url+'?season='+year)
                actual=next((str(f.get('value')) for f in past.get('filters',[]) if f.get('name')=='season'),None)
                if actual!=year:raise ValueError('Requested historical season not returned')
                games+=parse_espn_log(past,profile,year,schedule_cache,errors)
            except Exception as e:errors.append(f'{profile["name"]} {year}: {e}')
    fixtures=[]
    if profile.get('active') and profile.get('teamId'):
        try:
            # Default endpoint chooses the current season; this avoids WNBA off-season assumptions.
            board=get_team_schedule(profile['league'],profile['teamId'],None,schedule_cache)
            for event in board['events']:
                comp=(event.get('competitions') or [{}])[0]
                status=(comp.get('status') or event.get('status') or {}).get('type') or {}
                when=date(event.get('date')); sides=comp.get('competitors') or []
                if status.get('state')!='pre' or status.get('name') in ('STATUS_POSTPONED','STATUS_CANCELED','STATUS_CANCELLED','STATUS_DELAYED') or not when or when<now or len(sides)!=2:continue
                ours=next((x for x in sides if str((x.get('team') or {}).get('id'))==profile['teamId']),None)
                if not ours:continue
                other=next(x for x in sides if x is not ours); oid=str(event.get('id') or '')
                if not oid:continue
                fixtures.append({'id':oid,'espnEventId':oid,'player':profile['name'],'sourcePlayerId':profile['sourceId'],'league':profile['league'],
                    'team':(ours.get('team') or {}).get('displayName') or profile['team'],'opponent':(other.get('team') or {}).get('displayName'),
                    'date':event['date'],'home':ours.get('homeAway')=='home','status':'Scheduled'})
        except Exception as e:
            errors.append(f'{profile["name"]} fixtures: {e}')
            fixtures=None # preserve still-future previous fixtures on source failure
    return games,fixtures

def au_year(now):return now.year if now.month>=7 else now.year-1

def au_url(league,endpoint,params):
    slug=AU[league]
    return f'https://schedule.{slug}.com.au/api/calendar/{endpoint}?'+urllib.parse.urlencode({'league':slug,**params})

def au_schedule(league,year):
    url=au_url(league,'schedule',{'limit':500,'offset':0,'year':year})
    d=fetch(url); rows=d.get('matches')
    if not isinstance(rows,list) or len(rows)<30 or d.get('fallback') or d.get('year')!=year or d.get('total')!=len(rows):
        raise ValueError('Australian schedule unavailable or incomplete')
    return [r for r in rows if r.get('id') and r.get('starts_at_ms') and r.get('home',{}).get('name') and r.get('away',{}).get('name') and r.get('season_type')!='test']

def au_teams(m):return [m['home']['name'],m['away']['name']]
def au_time(m):return dt.datetime.fromtimestamp(m['starts_at_ms']/1000,UTC)
def au_complete(m):return m.get('phase')=='complete' and m.get('home_score') is not None and m.get('away_score') is not None

def au_box(league,m):
    payload=fetch(au_url(league,'match',{'match':m['id']})); match=payload.get('match') or {}
    rows=match.get('player_match_statistics')
    if match.get('phase')!='complete' or not isinstance(rows,list):raise ValueError('Missing completed box score')
    full=[r for r in rows if str(r.get('period'))=='0']
    if len(full)<10:raise ValueError('Incomplete full-game rows')
    teams=au_teams(m)
    if [(match.get(k+'_team') or {}).get('name') for k in ('home','away')]!=teams:raise ValueError('Team mismatch')
    if any(str(match.get(k+'_score'))!=str(m.get(k+'_score')) for k in ('home','away')):raise ValueError('Score mismatch')
    result=[]
    for r in full:
        p=r.get('player') or {}; ident=str(p.get('external_id') or p.get('id') or '').lower()
        name=p.get('full_name') or ' '.join(str(p.get(k) or '') for k in ('first_name','last_name')).strip()
        team=(r.get('team') or {}).get('name')
        if not UUID.fullmatch(ident) or not name or team not in teams:continue
        if league=='NBL' and name=='Josh Bannan':name='Joshua Bannan' # existing Courtside naming
        row={'league':league,'sourceId':ident,'name':name,'team':team,'headshot':p.get('image') or p.get('external_player_image'),
             'lastSeen':nowstr(au_time(m)),'teamBasis':'Latest official box score (not verified roster)','source':'Official Game Centre'}
        minutes=r.get('minutes')
        if r.get('participated') is not False and minutes not in (None,'','0','00:00','0:00',0) and all(r.get(k) is not None for k in ('points','rebounds','assists')):
            home=team==teams[0]
            game={'id':AU[league]+':'+m['id']+':'+ident,'matchId':m['id'],'sourcePlayerId':ident,'player':name,'league':league,'team':team,
                  'opponent':teams[1] if home else teams[0],'date':row['lastSeen'],'home':home,'status':'Final',
                  'teamScore':m['home_score'] if home else m['away_score'],'opponentScore':m['away_score'] if home else m['home_score'],
                  'stats':{k:r[v] for k,v in FIELDS.items() if r.get(v) is not None},'headshot':row['headshot'],'seasonType':m.get('season_type')}
            for a,b in [('fieldGoalsMade','field_goals_made'),('fieldGoalsAttempted','field_goals_attempted'),('threePointsMade','three_points_made'),('threePointsAttempted','three_points_attempted'),('freeThrowsMade','free_throws_made'),('freeThrowsAttempted','free_throws_attempted')]:
                if r.get(b) is not None:game[a]=r[b]
            row['game']=game
        result.append(row)
    if len(result)<10:raise ValueError('Insufficient verified player identities')
    if len({r['sourceId'] for r in result})!=len(result):raise ValueError('Duplicate full-game player IDs')
    return result

def au_scan(league,matches,cache,errors):
    todo=[m for m in matches if league+':'+m['id'] not in cache]
    def run(m):
        try:return m['id'],au_box(league,m),None
        except Exception as e:return m['id'],None,str(e)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for mid,rows,error in pool.map(run,todo):
            if error:errors.append(f'{league} {mid}: {error}')
            else:cache[league+':'+mid]=rows

def au_catalog(cache,league,year):
    directory={}
    for k,rows in cache.items():
        if not k.startswith(league+':'):continue
        for r in rows:
            day=date(r.get('lastSeen'))
            if not day or au_year(day)!=year:continue
            pk=key(r)
            if pk not in directory or r['lastSeen']>directory[pk]['lastSeen']:
                directory[pk]={k:v for k,v in r.items() if k!='game'}
    return directory

def au_prepare(league,rows,cache,errors):
    # Discover recent players from at most two latest completed games per team.
    completed=sorted((m for m in rows if au_complete(m)),key=lambda m:m['starts_at_ms'],reverse=True)
    counts={};selected=[]
    for m in completed:
        teams=au_teams(m)
        if any(counts.get(t,0)<2 for t in teams):
            selected.append(m)
            for t in teams:counts[t]=counts.get(t,0)+1
    au_scan(league,selected,cache,errors)

def au_collect(profile,matches,cache,now,errors):
    league=profile['league']; ident=profile['sourceId']
    # Backfill all current-season games of teams known from official box scores.
    teams={profile['team']}
    for k,rows in cache.items():
        if k.startswith(league+':'):
            teams.update(r['team'] for r in rows if r['sourceId']==ident)
    au_scan(league,[m for m in matches if au_complete(m) and teams.intersection(au_teams(m))],cache,errors)
    games=[r['game'] for k,rows in cache.items() if k.startswith(league+':') for r in rows if r['sourceId']==ident and r.get('game')]
    fixtures=[]
    if date(profile.get('lastSeen')) and date(profile['lastSeen'])>=now-dt.timedelta(days=45):
        for m in matches:
            if m.get('phase')!='upcoming' or au_time(m)<now or profile['team'] not in au_teams(m):continue
            home=profile['team']==m['home']['name']
            fixtures.append({'id':AU[league]+':'+m['id']+':'+ident,'matchId':m['id'],'sourcePlayerId':ident,'player':profile['name'],'league':league,
              'team':profile['team'],'opponent':m['away' if home else 'home']['name'],'date':nowstr(au_time(m)),'home':home,'status':'Scheduled',
              'note':'Team from latest official box score; participation and current roster not guaranteed.'})
    return games,fixtures

def merge_games(old,new):
    return list({(g['league'],str(g.get('sourcePlayerId')),str(g.get('matchId') or g['id'])):g for g in old+new}.values())

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--backfill',action='store_true');ap.add_argument('--no-issues',action='store_true');args=ap.parse_args()
    now=dt.datetime.now(UTC); year=au_year(now); errors=[]
    old=read(FEED,{'players':[],'games':[],'upcoming':[]}); registry={key(p):p for p in read(REGISTRY,{'players':[]})['players']}
    cache=read(CACHE,{'matches':{}})['matches']
    # Keep current and previous season cache only; verified registered history stays in FEED.
    cache={k:v for k,v in cache.items() if v and date(v[0].get('lastSeen')) and au_year(date(v[0]['lastSeen']))>=year-1}
    directory={}; schedules={}
    for league in AU:
        try:
            schedules[league]=au_schedule(league,year)
            au_prepare(league,schedules[league],cache,errors)
            directory.update(au_catalog(cache,league,year))
        except Exception as e:
            errors.append(f'{league} directory: {e}')
            # Keep the last good directory, but never use a stale schedule as fresh.
            directory.update({key(p):p for p in read(DIRECTORY,{'players':[]})['players'] if p['league']==league})
    profiles={key(p):p for p in old['players']}; closed=[]
    if not args.no_issues:
        for issue in open_requests():
            try:
                requested=validate_request(issue['body'])
                if len(set(registry)|{key(r) for r in requested})>MAX_PLAYERS:raise ValueError('Registry limit reached')
                verified=[]
                for row in requested:
                    if key(row) in registry:continue
                    profile=espn_profile(row) if row['league'] in ESPN else directory.get(key(row))
                    if not profile:raise ValueError('Player ID not found in official directory')
                    # Existing UI is name based: reject same-name different IDs in one league.
                    if any(p['league']==profile['league'] and p['name'].casefold()==profile['name'].casefold() and key(p)!=key(profile) for p in list(profiles.values())+verified):
                        raise ValueError('Ambiguous duplicate name; needs manual review')
                    verified.append(profile)
                for p in verified:
                    registry[key(p)]={'league':p['league'],'sourceId':p['sourceId']}
                    profiles[key(p)]=p
                closed.append(int(issue['number']))
            except Exception as e:errors.append(f'Registration issue #{issue.get("number")}: {e}')
    games=old['games']; fixtures=[]; schedule_cache={}; previous={key(p):p for p in old['players']}
    for pk,row in registry.items():
        prev=previous.get(pk); profile=profiles.get(pk)
        try:
            profile=espn_profile(row) if row['league'] in ESPN else directory.get(pk)
            if not profile:raise ValueError('Verified current-season player entry unavailable')
            if row['league'] in ESPN:
                g,f=espn_collect(profile,prev,now,schedule_cache,errors,args.backfill)
            else:
                if row['league'] not in schedules:raise ValueError('No fresh Australian schedule')
                g,f=au_collect(profile,schedules[row['league']],cache,now,errors)
            games=merge_games(games,g)
            profiles[pk]={**profile,'updatedAt':nowstr(now),'syncStatus':'connected'}
            if f is not None:fixtures.extend(f);continue
        except Exception as e:
            errors.append(f'{pk}: {e}')
            if profile:profiles[pk]={**profile,'syncStatus':'retrying'}
        fixtures.extend(g for g in old['upcoming'] if g['league']==row['league'] and str(g.get('sourcePlayerId'))==row['sourceId'] and date(g.get('date')) and date(g['date'])>=now)
    # New backfilled Australian matches may reveal more players.
    for league in schedules:directory.update(au_catalog(cache,league,year))
    write(CACHE,{'matches':cache});write(DIRECTORY,{'updatedAt':nowstr(now),'players':sorted(directory.values(),key=lambda p:(p['league'],p['name']))})
    write(REGISTRY,{'players':list(registry.values())})
    write(FEED,{'updatedAt':nowstr(now),'players':list(profiles.values()),'games':sorted(games,key=lambda g:g['date'],reverse=True),'upcoming':sorted(fixtures,key=lambda g:g['date']),'warnings':errors[:100]})
    Path(os.environ.get('RUNNER_TEMP','/tmp'),'courtside-closed-issues.txt').write_text(''.join(str(n)+'\n' for n in closed))
    print(f'Registration: {len(registry)} players; {len(directory)} Australian directory entries; {len(games)} game logs; {len(fixtures)} upcoming; {len(errors)} warnings')
    for e in errors[:15]:print('Warning:',e)
if __name__=='__main__':main()
