import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import './source-adapter.cjs';
import './contract.cjs';
const createPlayerNameFallback=createRequire(import.meta.url)('../../dist/player-name-fallback.js');

export function matchState(match,now=Date.now()){
 const age=now-match.kickoff,checked=Date.parse(match.checkedAt);
 if(match.matchStatus==='finished')return 'finished';
 const hardLimit=({축구:4,야구:8,농구:5,배구:5,하키:5}[match.sport]||5)*3600000;
 if(age>hardLimit)return 'finished';
 if(match.matchStatus==='live'&&now-checked<3600000)return 'live';
 // When a provider omits both live and final status (e.g. bkvolley), cap fallback live duration tightly.
 const fallbackLimit=({축구:3,야구:6,농구:3.5,배구:3.5,하키:3.5}[match.sport]||4)*3600000;
 if(age>fallbackLimit)return 'finished';
 return age>=0?'live':'scheduled';
}

function findFinalResult(match,results){
 const items=Array.isArray(results?.items)?results.items:[];
 if(!items.length)return null;
 const norm=v=>String(v||'').trim().toLowerCase();
 const homeKeys=new Set([norm(match.teams?.[0]?.id),norm(match.teams?.[0]?.name)].filter(Boolean));
 const awayKeys=new Set([norm(match.teams?.[1]?.id),norm(match.teams?.[1]?.name)].filter(Boolean));
 for(const row of items){
  if(row?.status!=='final'||row.league!==match.league)continue;
  if(row.eventId&&match.eventId&&String(row.eventId)===String(match.eventId))return row;
  const rk=Date.parse(row.kickoff);
  if(!Number.isFinite(rk)||Math.abs(rk-match.kickoff)>30*60000)continue;
  const rHome=[norm(row.homeId),norm(row.homeName)].filter(Boolean);
  const rAway=[norm(row.awayId),norm(row.awayName)].filter(Boolean);
  if(rHome.some(k=>homeKeys.has(k))&&rAway.some(k=>awayKeys.has(k)))return row;
 }
 return null;
}

export function buildFeed(snapshot,catalog,teams,config,revision,scorebase={matches:[]},results={items:[]}){
 for(const rows of Object.values(snapshot.domestic||{}))if(Array.isArray(rows))for(const row of rows){
  const event=Date.parse(row.event?.date),prediction=Date.parse(row.prediction?.kickoff);
  if(Number.isFinite(event)&&Number.isFinite(prediction)&&Math.abs(event-prediction)>60000)
   throw Error(`Schedule/lineup kickoff mismatch: ${row.prediction?.league||'domestic'} ${row.event?.id||''}`);
 }
 const playerNames={...catalog.players};
 const nameKey=name=>String(name||'').normalize('NFKD').replace(/\p{M}/gu,'').toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
 const reviewed=new Map();
 for(const [name,korean] of Object.entries(playerNames)){
  const key=nameKey(name);
  if(reviewed.has(key)&&reviewed.get(key)!==korean)reviewed.set(key,null);
  else if(!reviewed.has(key))reviewed.set(key,korean);
 }
 const projections=[...(snapshot.items||[]),...Object.values(snapshot.domestic||{}).flat().map(row=>row.prediction||{})];
 const observed=projections.flatMap(row=>[...Object.values(row.lineups||{}),...Object.values(row.benches||{})].flat().map(player=>player?.name||player));
 for(const name of observed)if(typeof name==='string'&&!Object.hasOwn(playerNames,name)){
  const korean=reviewed.get(nameKey(name));
  if(korean)playerNames[name]=korean;
 }
 const reviewedCatalog={...catalog,players:playerNames};
 const model=globalThis.NudeLineupData.normalize(snapshot,reviewedCatalog,teams);
 if(model.rejected)throw Error(`${model.rejected} source rows rejected; update scripts/nude/source-adapter.cjs before publishing.`);
 const fallback=createPlayerNameFallback(playerNames);
 const INJURY_STATUS_KO={
  out:['out','결장'],inactive:['out','결장'],injured:['out','결장'],
  ques:['ques','출전 불투명'],questionable:['ques','출전 불투명'],doubt:['ques','출전 불투명'],doubtful:['ques','출전 불확실'],
  sus:['sus','출장정지'],susp:['sus','출장정지'],suspension:['sus','출장정지'],suspended:['sus','출장정지'],
  'injured reserve':['ir','부상자 명단'],ir:['ir','부상자 명단'],ltir:['ir','장기 부상자 명단'],il:['ir','부상자 명단'],
  '7-day il':['ir','7일 부상자 명단'],'10-day il':['ir','10일 부상자 명단'],'15-day il':['ir','15일 부상자 명단'],'60-day il':['ir','60일 부상자 명단'],
  pup:['ir','출전 불가 명단'],nfi:['ir','비경기 부상 명단'],
  'day-to-day':['dtd','당일 결정'],dtd:['dtd','당일 결정'],gtd:['dtd','당일 결정'],'game-time decision':['dtd','당일 결정'],
  prob:['prob','출전 유력'],probable:['prob','출전 유력'],
 };
 const DOMESTIC_TEAM_COLORS={
  '울산 HD':['#004a99','#f5d000'],'전북 현대':['#006b3f','#ffffff'],'FC 서울':['#c8102e','#111111'],'포항 스틸러스':['#c8102e','#111111'],
  '강원 FC':['#e85d04','#005f3c'],'김천 상무':['#c8102e','#1d3557'],'수원 FC':['#1d3557','#c8102e'],'제주 유나이티드':['#f36f21','#ffffff'],
  '제주 SK':['#f36f21','#ffffff'],'대전 하나 시티즌':['#7a1c3f','#007a53'],'광주 FC':['#f4c430','#111111'],'대구 FC':['#6ec6f5','#ffffff'],
  '인천 유나이티드':['#00529b','#111111'],'수원 삼성':['#00529b','#ffffff'],'FC 안양':['#5b2c86','#ffffff'],
  '서울 SK':['#d71920','#ffffff'],'창원 LG':['#a50034','#f5c518'],'울산 현대모비스':['#c8102e','#ffffff'],'수원 KT':['#111111','#e60012'],
  '원주 DB':['#006b3f','#ffffff'],'부산 KCC':['#00338d','#ffffff'],'안양 정관장':['#b5121b','#ffffff'],'대구 한국가스공사':['#0054a6','#ffffff'],
  '고양 소노':['#0085ca','#ffffff'],'서울 삼성':['#00529b','#ffffff'],
  '청주 KB스타즈':['#f5b800','#4a3b2c'],'아산 우리은행':['#0067b1','#ffffff'],'용인 삼성생명':['#00529b','#ffffff'],
  '부천 하나은행':['#008485','#ffffff'],'인천 신한은행':['#0046ff','#ffffff'],'부산 BNK썸':['#c8102e','#ffffff'],
  '대한항공':['#0066b3','#ffffff'],'현대캐피탈':['#003b7a','#ffffff'],'우리카드':['#0067b1','#ffffff'],'KB손해보험':['#f5b800','#111111'],
  '한국전력':['#c8102e','#ffffff'],'OK저축은행':['#f36f21','#111111'],'삼성화재':['#00529b','#ffffff'],
  '흥국생명':['#e6007e','#ffffff'],'현대건설':['#006b3f','#ffffff'],'정관장':['#b5121b','#ffffff'],'GS칼텍스':['#009988','#ffffff'],
  'IBK기업은행':['#00529b','#ffffff'],'한국도로공사':['#1d3557','#ffffff'],'페퍼저축은행':['#e11d48','#ffffff'],
  'LG 트윈스':['#c30452','#111111'],'KIA 타이거즈':['#ea0029','#111111'],'삼성 라이온즈':['#074ca1','#ffffff'],'두산 베어스':['#131230','#ffffff'],
  'KT 위즈':['#111111','#e60012'],'SSG 랜더스':['#ce0e2d','#f5c518'],'롯데 자이언츠':['#041e42','#d00f31'],'한화 이글스':['#ff6600','#111111'],
  'NC 다이노스':['#315288','#c7a07a'],'키움 히어로즈':['#570514','#ffffff'],
 };
 const logoByTeam=new Map(),colorByTeam=new Map();
 for(const match of model.matches)for(const team of match.teams){
  team.name=teams[team.name]||team.name;
  if(team.logo&&!logoByTeam.has(team.name))logoByTeam.set(team.name,team.logo);
  if(team.color&&!colorByTeam.has(team.name))colorByTeam.set(team.name,[team.color,team.altColor||'']);
  for(const player of team.players)player.name=fallback(player.name);
  for(const player of team.bench||[])player.name=fallback(player.name);
  for(const player of team.injuries||[]){
   player.name=fallback(player.name);
   if((!player.statusLabel||!player.statusKind)&&player.status){
    const mapped=INJURY_STATUS_KO[String(player.status).trim().toLowerCase()];
    if(mapped){
     if(!player.statusKind)player.statusKind=mapped[0];
     if(!player.statusLabel)player.statusLabel=mapped[1];
    }
   }
  }
  if(typeof team.pitcher==='string')team.pitcher=fallback(team.pitcher);
  else if(team.pitcher?.name)team.pitcher.name=fallback(team.pitcher.name);
 }
 for(const match of model.matches)for(const team of match.teams){
  if(!team.logo&&logoByTeam.has(team.name)){
   team.logo=logoByTeam.get(team.name);
   if(match.logos&&!match.logos[team.side])match.logos[team.side]=team.logo;
  }
  if(!team.color){
   const known=colorByTeam.get(team.name)||DOMESTIC_TEAM_COLORS[team.name];
   if(known){team.color=known[0];if(!team.altColor&&known[1])team.altColor=known[1];}
  }
 }
 model.matches.sort((a,b)=>a.kickoff-b.kickoff||a.id.localeCompare(b.id));
 for(const match of model.matches){
  const finalRow=findFinalResult(match,results);
  if(finalRow){
   match.matchStatus='finished';
   if(Number.isFinite(finalRow.homeScore)&&Number.isFinite(finalRow.awayScore)){
    match.score={home:finalRow.homeScore,away:finalRow.awayScore};
   }
  }
  match.matchStatus=matchState(match);
 }
 const domesticKeep=new Set(['kbl','wkbl','v_league','v_league_w','kbo']);
 const published=model.matches.filter(match=>match.teams.some(team=>team.players.length)||domesticKeep.has(match.league));
 if(!published.length&&!config.allowEmptyFeed)throw Error('Empty feed blocked. Review collection or deliberately set allowEmptyFeed.');
 const feed={schemaVersion:1,asOf:model.asOf,pollSeconds:config.pollSeconds,revision,removalPolicy:'finished',
  leagues:scorebase.leagues||{},matches:published};
 globalThis.NudeLineupContract.validate(feed);
 return feed;
}

export function exportFeed(root=process.cwd()){
 const read=p=>JSON.parse(fs.readFileSync(path.join(root,p),'utf8'));
 const snapshot=read('dist/projections.json'),catalog=read('dist/name-catalog.json'),teams=read('dist/team-ko.json'),config=read('scripts/nude/config.json');
 catalog.teamCodes=read('scripts/nude/team-codes.json');
 let revision='local';try{revision=execFileSync('git',['rev-parse','HEAD'],{cwd:root,encoding:'utf8',stdio:['ignore','pipe','ignore']}).trim();}catch{}
 const resultsPath=path.join(root,'dist/results.json');
 const results=fs.existsSync(resultsPath)?JSON.parse(fs.readFileSync(resultsPath,'utf8')):{items:[]};
 const feed=buildFeed(snapshot,catalog,teams,config,revision,{leagues:read('scripts/nude/league-catalog.json')},results);
 const target=path.join(root,'dist/nude-feed.json');
 if(fs.existsSync(target)){
  const old=read('dist/nude-feed.json');
  if(Date.parse(old.asOf)>Date.parse(feed.asOf))throw Error('Refusing to publish older source data');
  // A workflow-only commit should not produce an endless chain of new revisions.
  const comparable=x=>JSON.stringify({...x,revision:''});
  if(comparable(old)===comparable(feed)){console.log('NUDE feed unchanged');return old;}
 }
 const output=JSON.stringify(feed)+'\n',tmp=target+'.tmp';
 fs.writeFileSync(tmp,output);fs.renameSync(tmp,target);
 console.log(`NUDE feed ${feed.matches.length} matches, asOf=${feed.asOf}, sha256=${createHash('sha256').update(output).digest('hex')}`);
 return feed;
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url))exportFeed(process.argv[2]||process.cwd());
