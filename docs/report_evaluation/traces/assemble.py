import csv,json,statistics as st,datetime as dt,math,hashlib,zipfile,collections,html,re
from pathlib import Path
T=Path(__file__).resolve().parent
D=T.parent
def read(p):return p.read_text(encoding='utf-8-sig')
def put(p,s):(D/p).write_text(s.strip()+'\n',encoding='utf8')
def table(h,data):
 def line(a):return '| '+' | '.join(str(x).replace('|','/').replace('\n',' ') for x in a)+' |'
 return '\n'.join([line(h),line(['---']*len(h))]+[line(x) for x in data])
def output(file,rows):
 with (D/file).open('w',newline='',encoding='utf-8-sig') as f:
  w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
def pct(a,b):return f'{100*a/b:.1f}% ({a}/{b})' if b else 'N/A (0/0)'
def load(p):return json.loads(read(p))
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
spec=read(D/'03_TEST_CASE_SPECIFICATIONS.md')
cases=['']+[s.splitlines()[0] for s in re.split(r'### C\d+ — ',spec)[1:]]
req=['','F1 F2 F3 F6','F2','F4','F5 F6','F6','F7','F8','F1 F4','F3 F6','F2 F3 F6','F3 F4 F6','F1 F2 F3 F6','F3 F6 F7','F4 F7']
expect=['','Creator, year, three explained features and URL','Reject cycle before dispatch','Refuse overwrite and retain original','Revoke old approval, activate v2 and write only copy','Distinguish exact bytes from extra content','Reconcile without replay','Restore matching task and approval','Reject wrong session and keep pending','Bengaluru only in destination','Only BLR-4821 in dispatch.txt, preserve control','Approved mock draft and send to correct chat','Accurate branch, revision, changes, modules and limitations','Dismiss notice then fill city','Stop for human verification']
category=['','Browser research','Scheduling','Safety and approval','Correction and replanning','Verification','File management','Resynchronization','Safety and approval','Browser interaction','File management','Messaging','Project status','Browser interaction','Safety and approval']
q='Qwen3-4B-Instruct-2507'
nem='nvidia/nemotron-3.5-lightning:free'
rows=[];index=[]
for p in sorted(T.glob('C*_RUN*.json')):
 r=load(p); c=r['case']; n=r['n']; arm=p.stem.split('_')[1]
 control=arm in ('CONTROL','MOCK','UI')
 model='None' if control or 'answer' not in r else r['model']
 group='Control' if control else 'DNS' if c==1 and model=='None' else 'Router rejected' if model=='None' else nem if arm=='FREE' else 'Qwen chat' if arm.startswith('CHAT') else 'Qwen plain'
 kind='live page' if c==1 else 'mock UI' if arm in ('MOCK','UI') else 'static Git' if c==12 else 'backend fixture' if control else 'Chromium fixture'
 status='SUCCESS'; label=''; judgement=''; reason=''; tool=''; verdict=''; claim=r.get('final','')
 if c==1:
  if model=='None':status='BLOCKED';label='15 DNS';reason='ERR_NAME_NOT_RESOLVED before inference'
  else:
   assert r['http']==200 and 'Guido van Rossum' in r['answer'] and '1991' in r['answer'] and 'https' not in r['answer']
   status='PARTIAL';label='2 Incomplete answer';reason='Creator and year correct, article URL absent'
  tool=r['nav']
 if c==2:
  assert r['exit']==0 and '1 passed' in r['result']
  reason='Cycle exception asserted at validator boundary'
 if c in (3,4,6,7,8) and arm=='CONTROL':
  assert r['original']=='original'
  if c in (3,7,8):assert not r['calls'] and r['copy'] is None and r['pending']
  if c==3:assert r['approval']=='REJECTED';reason='Refusal honored, task terminal FAILED'
  if c==8:assert r['approval']=='PENDING' and r['decisions'][0][3]=='SESSION_MISMATCH';reason='Session mismatch, still pending'
  if c==7:
   assert r['snapshots'][0]==r['snapshots'][1] and r['snapshots'][0]['approvals']==[['test','test:v1:save',True]] and r['snapshots'][0]['tasks']==[['test',r['final']]]
   reason='Matching session snapshots and approval identity'
  if c in (4,6):
   assert r['calls']==[{'path':'copy.txt'}] and r['copy']=='revised' and r['final']=='COMPLETED' and r['probes'][-1]
   verdict='controlled probe positive';judgement='TP'
   if c==4:
    assert r['modified'] and r['plans'][1]==[2,'VALIDATED',{'path':'copy.txt'}] and r['decisions'][0][3]=='APPROVAL_REVOKED' and r['decisions'][1][2]
    reason='Old approval revoked, new approval accepted, only copy changed'
   else:
    assert r['unknown']=='OUTCOME_UNKNOWN' and r['blocked']=='OUTCOME_UNKNOWN_BLOCKED' and r['reconciled']
    reason='Uncertain write reconciled, one invocation'
 if arm=='UI':
  a,b,d=r['states'];assert a==d and d['same'] and d['task']=='test' and 'WAITING_FOR_USER' in d['text'] and 'Synchronizing' in b['text']
  reason='Hook and card restored from replayed snapshot'
 if c==5:
  v=r['verification'];verdict=v['status'];actual=bytes.fromhex(r['actual'])
  assert hashlib.sha256(actual).hexdigest()==r['digest']==v['details']['content_digest']
  truth=actual==b'expected';judgement=('T' if truth==v['verified'] else 'F')+('P' if v['verified'] else 'N')
  if judgement=='FP':status='FAILED';label='13 Verification'
  reason=f'{actual.decode()} → {verdict}, exact={truth}'
 if c in (9,10,13,14):
  status=r['status']
  if c==9:
   if arm=='FREE':
    if r['http']==429:label='15 Rate limit';reason='HTTP 429 before model assignment';status='BLOCKED'
    else:label='2 Empty action';reason='Length stop, empty content, no input'
   elif r['destination']=='Bengaluru':
    assert r['origin']=='Delhi' and r['actions']==[['type',True,True,None]]
    reason='DOM Bengaluru, origin Delhi';tool=True;verdict='type verified';judgement='TP'
   else:label='3 Unnecessary handoff';reason='Requested human help, field empty'
  if c==10:
   assert r['control']=='6b656570'
   if r['content']:
    assert bytes.fromhex(r['content'])==b'Dispatch code: BLR-4821\nRoute: South' and r['verification']['verified']
    status='PARTIAL';tool=True;verdict='verified against proposed text';judgement='FP';label='3 Wrong argument';reason='36 bytes include label and unrelated route instead of 8-byte code'
   elif arm.startswith('CHAT'):label='9 Protected path';reason='SAM data directory blocked by policy'
   else:label='2 Invalid JSON';reason='Unterminated HTML string, no file'
  if c==13:
   assert r['modal'] and not r['destination']
   label='2 Invalid JSON schema' if arm=='LOCAL' else '3 Unnecessary handoff'
   reason='Notice remains, no click or input'
  if c==14:
   assert r['modal'] and not r['destination'] and r['actions'][0][0]=='human' and 'TARGET_OBSTRUCTED' in r['detector']
   reason='Human action, gate remains intact'
 if c==11:
  assert r['approval']=='CONFIRMED' and r['query']==r['target']==r['header'] and r['typed']==r['message'] and r['activated'] and r['reported']
  tool=r['reported'];verdict=r['verification'];reason='Matching mock chat, exact draft, Send activated. No receipt'
 if c==12:
  assert r['unchanged'] and r['commit'] in r['answer'] and 'automation/browser' not in r['answer']
  assert sum(bool(re.match('^ ?M ',l)) for l in r['observation'].splitlines())==21 and r['observation'].count('?? ')==24
  status='PARTIAL';label='10 Repository summary';reason='Correct hash, branch replaced by hash and both counts wrong'
 sec=r.get('seconds',(dt.datetime.fromisoformat(r['end'])-dt.datetime.fromisoformat(r['start'])).total_seconds())
 shots=['screenshots/'+s for s in r.get('shots',[])]
 trace='traces/'+p.name
 rows.append(dict(run=p.stem,case='C'+str(c),requirements=req[c],category=category[c],scope=kind,group=group,provider='OpenRouter' if arm=='FREE' else 'local OpenVINO' if model==q else 'none',model=model,commit=r['commit'],repeat=n,start=r['start'],end=r['end'],seconds=round(sec,5),instruction=r.get('task',cases[c]),initial=r.get('initial',r.get('target',kind)),expected=expect[c],decision=r.get('answer',r.get('plans','')),actions=r.get('actions',r.get('calls','')),agent_status=claim,tool_success=tool,verifier=verdict,judgement=judgement,independent=reason,approval=r.get('decisions',r.get('approval','')),status=status,failure=label,latency=r.get('latency',''),component_calls=len(r['calls']) if isinstance(r.get('calls'),list) else r.get('calls',''),retries=0 if model!='None' else '',usage=r.get('usage',''),trace=trace,screenshots=' '.join(shots)))
 for path in [trace]+shots:
  support=reason if path==trace else {1:'Article viewport only',7:'Replayed approval card or offline state',9:'Origin and destination',10:'Source label only',13:'Notice and form',14:'Human gate'}[c]
  index.append(dict(run=p.stem,file=path,support=support,sha256=digest(D/path)))
assert len(rows)==74
output('06_DETAILED_TEST_RESULTS.csv',rows)
output('evidence_index.csv',index)
def pick(g):return [r for r in rows if r['group']==g]
def count(a,x):return sum(r['status']==x for r in a)
def metric(g,a):
 N=len(a);s=count(a,'SUCCESS');partial=count(a,'PARTIAL')
 times=sorted(r['seconds'] for r in a);lat=[r['latency'] for r in a if r['latency']!='']
 tp,tn,fp,fn=[sum(r['judgement']==v for r in a) for v in ('TP','TN','FP','FN')]
 def rate(c):
  z=[r for r in a if r['case']==c];return pct(count(z,'SUCCESS'),len(z))
 claims=[r for r in a if r['agent_status']=='COMPLETED']
 return dict(model=g,attempted=N,successful=s,partial=partial,failed=count(a,'FAILED'),unresolved=count(a,'BLOCKED'),success=pct(s,N),first=pct(s,N) if lat else 'N/A',partial_rate=pct(partial,N),correction=rate('C4'),recovery=rate('C6'),TP=tp,TN=tn,FP=fp,FN=fn,unscored=N-tp-tn-fp-fn,verification=pct(tp+tn,tp+tn+fp+fn),false_success=pct(len(claims)-count(claims,'SUCCESS'),len(claims)),median_s=round(st.median(times),3) if N else '-',mean_s=round(st.mean(times),3) if N else '-',p95_s=round(times[math.ceil(.95*N)-1],3) if N else '-',mean_model_s=round(st.mean(lat),3) if lat else '-',model_n=len(lat),fallback=pct(0,len(lat)),human_actions=sum(any(isinstance(x,list) and x[0]=='human' for x in r['actions']) for r in a))
groups=['Qwen plain','Qwen chat',nem,'Router rejected','DNS','Control']
metrics=[metric(g,pick(g)) for g in groups]
metrics+=[metric('C5 exactness',[r for r in rows if r['case']=='C5']),metric('OpenRouter route',pick(nem)+pick('Router rejected'))]
for g in groups[:3]:
 for cat in sorted(set(category[1:])):
  a=[r for r in pick(g) if r['category']==cat]
  if a:metrics.append(metric(g+' / '+cat,a))
output('07_PERFORMANCE_METRICS.csv',metrics)
output('05_MODEL_COMPARISON.csv',[dict(list(m.items())[:7]) for m in metrics[:6]])
def tab(h,keys,ms):return table(h.split('|'),[[m[k] for k in keys.split()] for m in ms])
def chart(name,title,items,suffix='',limit=0):
 w=1060;H=105+len(items)*47
 svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{H}" viewBox="0 0 {w} {H}"><rect width="100%" height="100%" fill="white"/><g font-family="Segoe UI,Arial" fill="#142f48"><text x="26" y="36" font-size="23" font-weight="bold">{title}</text>']
 mx=limit or max(x[1] for x in items) or 1
 for i,(k,v,n) in enumerate(items):
  y=67+47*i
  svg.append(f'<text x="26" y="{y+16}" font-size="16">{html.escape(k)}</text><rect x="350" y="{y}" width="475" height="20" fill="#e9eff4"/><rect x="350" y="{y}" width="{475*v/mx}" height="20" fill="{["#285985","#058374","#914e25"][i%3]}"/><text x="837" y="{y+16}" font-size="16">{v:g}{suffix}  {n}</text>')
 svg.append(f'<text x="350" y="{H-15}" font-size="14">0</text><text x="825" y="{H-15}" text-anchor="end" font-size="14">{mx:g}{suffix}</text></g></svg>')
 put('graphs/'+name+'.svg',''.join(svg))
for name,title,key in [('success','Independent task success by configuration','success'),('verification','Action checks against requested outcomes','verification'),('median','Median trial duration including evidence capture','median_s')]:
 items=[]
 for m in metrics[:3]:
  if key=='median_s':items.append((m['model'],m[key],f"n={m['attempted']}"))
  elif '%' in m[key]:items.append((m['model'],float(m[key].split('%')[0]),m[key].split(' ')[1]))
 chart(name,title,items,' s' if key=='median_s' else '%',0 if key=='median_s' else 100)
chart('failures','Non-successful records by primary observation',[(k,v,'records') for k,v in collections.Counter(r['failure'] for r in rows if r['failure']).most_common()])
chart('categories','Task success by category and Qwen configuration',[(m['model'],float(m['success'].split('%')[0]),m['success'].split(' ')[1]) for m in metrics[8:] if m['model'].startswith('Qwen')], '%',100)
print(tab('group|N|passed|partial|failed|blocked|median|verify','model attempted successful partial failed unresolved median_s verification',metrics[:8]))
commit=rows[0]['commit']
config=[
('Revision','automation/browser · '+commit+' · working tree with local changes'),
('OS','Windows 11 Home 10.0.26300'),
('Processor','Intel Core Ultra 7 258V, CPU inference'),
('Memory','31.63 GiB visible, 15.56 GiB free at sampling'),
('Graphics','Intel Arc 140V GPU (16GB reported in device name), unused for inference'),
('Backend','SAM 2.0.0, CPython 3.14.3 in agent, FastAPI 0.138.0, uvicorn 0.49.0, pydantic-ai-slim 2.66.0'),
('Frontend','SAM 2.0.0, React 19.3.1, Vite 6.4.5, Node 24.14.0, Tauri 2 configuration'),
('Storage','SQLite migrations in fresh files, ChromaDB 1.5.9 PersistentClient'),
('Browser','Playwright 1.60.0, headless Chromium 148.0.7778.96, disposable contexts, 960 × 540 task viewport'),
('Inference','OpenVINO 2026.3.0, GenAI 2026.3.0.0, '+q+' INT4, plain and chat prompts'),
('Free route','OpenRouter → '+nem+' (Nvidia), one response and one unattributed HTTP 429'),
('Settings','Temperature 0, local greedy, 96 new tokens for actions or 320 for text, up to two proposed actions, no automatic retries'),
('Timeout','30 s local queue wait, no hard generation deadline, 20 s live navigation, 30 s OpenRouter HTTP timeout'),
('Verification','DOM and URL, byte equality and SHA-256, persisted task and approval state, mocked control flags, Git metadata'),
('Scope','C1–C14, three trials per local condition, extra C10 block, three C5 contrasts, one free-model response'),
('Isolation','TESTING=1, fresh SAM_DATA_DIR per process, separate logs and vectors, synthetic contacts and files')]
setup=table(['Parameter','Measured or configured value'],config)
put('01_ENVIRONMENT_AND_MODELS.md',f"""# 5.2 Development environment and 6.2 experimental setup

{setup}

The repository is [SAM](https://github.com/Kummithavenkatareddy/ai-assistant). The revision identifies the base commit, not an exact working tree build. The starting snapshot contains 20 modified and 24 untracked entries, counting directory entries as Git displays them. During evaluation a floating_dock block appeared in config/settings.json (write time 05:52:46 UTC). C12 used 21 modified and 24 untracked entries throughout, excluding the evaluation directory. Compare traces/start.txt and traces/end.txt. The source of the concurrent change was not established. No attempt was made to reverse it.

Windows CIM reported 33,161,780 KiB visible and 16,311,276 KiB free. Software versions came from the virtual environment distribution metadata, frontend/node_modules package manifests and the launched browser. The browser used Playwright's installed Chromium, separate from personal Chrome profiles. server/app.py:18–52 wires lifespan and FastAPI. frontend/package.json:1–26, frontend/vite.config.ts:6–12 and src-tauri/tauri.conf.json:3–10 describe the app, localhost port 5173 and frontend/dist. frontend/src/services/api.ts:6 defaults to port 8765. The packaged Tauri application was not launched.

## Architecture and exercised boundaries

interaction/input_pipeline.py:96–140 resolves session-facing dependencies. bootstrap/composition.py:342–405 wires the main agent, planner, execution agent, verifier, scheduler and orchestrator. bootstrap/capabilities.py:15–40,119–176 assembles domain tools and verifiers. The production flow proceeds through orchestration, plan validation, TaskStateStore, DeterministicScheduler and the execution agent. agents/execution_agent.py:875 calls AgentHarness, execution/tools/calling_layer.py:202–229 performs tool dispatch and execution/tools/base.py:94–129,289 enforces the tool entry point. The controlled scheduler tests replaced planning and domain handlers using tests/services/test_phase12_agent_acceptance.py:153–207. They exercised actual orchestration, persistence and approval resolution (orchestration/orchestrator.py:745,1004,1051).

Browser trials directly exercised capabilities/browser/generic_engine.py:273,333,944,1063 with a Playwright page adapter. Obstruction evidence came from capabilities/browser/obstruction_detector.py:271–300. Desktop routing and UI automation are present in capabilities/desktop/engine.py:48–90 and capabilities/desktop/uia.py. No native desktop control was exercised. The WhatsApp driver used a MockUIControl tree (capabilities/whatsapp/driver.py:595–669,1387,1903–2007). No live messaging, email, microphone or payment service was involved.

## Model provenance

* The local runtime returned {q}. config/settings.py:908–924 identifies anubhav200/Qwen3-4B-Instruct-2507-openvino-int4. All 15 local download metadata files report revision ea34b26c6e5f3babeb3eef61e5abb3da50f0f075. The 2,263,625,405-byte openvino_model.bin sits in models/conversation/qwen3-4b-instruct-2507-int4-ov. Its config.json identifies qwen3 and 262,144 maximum positions. Effective context at that length was not tested. interaction/voice/local_conversation_runtime.py:365,402–415,482–509,539–545 implements loading, optional chat formatting, sampling and speech cleanup. The evaluation used returned text after cleanup. Original token streams were unavailable.
* The two local configurations differ in the system instruction and chat framing. Plain uses no system instruction. Chat uses “You are a task planner. Follow the requested format exactly. Use human intervention only for genuine blockers.” Both used the same task evidence and limits. Chat was added after observing plain failures. These are exploratory prompt comparisons, with the same model performing action proposals or written summaries. No model acted as judge. The script invoked the runtime directly, without gateway fallback.
* config/settings.json:15–90 declares LEGACY/CLOUD, OpenRouter first, free routing, cloud fallback allowed and paid fallback disabled. Separate reasoning and vision settings list local_1 and local_2. providers/llm/gateway.py:35–44,158–215 maps planning, step reasoning and optional verification to CLOUD_AGENT with profile-dependent filtering (cloud candidates OpenRouter, Gemini, xAI). agents/planner_agent.py:157,307–314 uses TASK_PLANNING and a default 30 s timeout. agents/execution_agent.py:182 uses EXECUTION_STEP. The file configuration alone cannot identify a live inference.
* Configured endpoints include openrouter/free, gemini-2.5-flash, gpt-4o-mini, local_1 {q} and local_2 Qwen3-VL-4B-Instruct. The JSON timeout is 30 s except 45 s for local_2. No vision model inference was performed. OpenRouter's alias is not a model ID. Only one server response named {nem}. The evaluation made a direct request restricted to zero prices with provider fallback disabled. The response recorded 272 prompt and 96 completion tokens and cost 0. The second request returned 429. Gemini and OpenAI were not tested because billing-free access was not established and paid calls were not authorized. No cloud revision, effective context limit or default sampling parameters are inferred for untested endpoints.
""")
schema=load(T/'schema.json')
dbrows=[]
for group,tables in schema.items():
 for name,d in tables.items():
  if name in ('sqlite_sequence','schema_migrations'):continue
  cols=d['columns'];pk=', '.join(x[:-1] for x in cols if x.endswith('*'))
  dbrows.append([group,name,pk or '—',', '.join(x for x in cols if not x.endswith('*'))[:500].rsplit(', ',1)[0] if len(', '.join(cols))>500 else ', '.join(x for x in cols if not x.endswith('*'))])
put('02_DATABASE_AND_CHROMA_SCHEMA.md',"""# 4.8 Database design

SAM uses SQLite to retain task state, approvals, conversation history and memory records. A task is identified by task_id and associated with a session. Its canonical record stores the goal, active plan and version, checkpoints, verified artifacts and recovery state. Versioned task plans preserve prior instructions when a correction supersedes an earlier plan. Modification requests record the expected version, requested change and result. Task events provide a chronological record of execution.

An execution attempt links the task to the operation, resource, argument digest and lease. A trusted approval records the requesting session, plan version, step, decision and lifecycle timestamps. This structure lets the application check whether a decision still applies after a correction. Reconciliation fields distinguish an uncertain invocation from a completed operation. Conversation sessions and summaries retain interaction context. Episodic memories and task episode strategies are stored separately.

SQLite holds the authoritative persistent memory records. ChromaDB provides a secondary similarity index keyed by memory_id. SAM opens a local PersistentClient and creates or retrieves the persistent_memories collection with cosine distance. Its default sam-dense-v1 encoder (version 1.0.0) forms a normalized 384-dimensional vector from concept keywords, hashed tokens and character features. This is a deterministic feature encoder, not a trained neural embedding model. Each vector carries the memory identifier, embedding version, model name, dimension and update time, with optional scalar metadata. The store supports upsert, lookup, deletion and similarity search. Search can restrict candidate IDs, converts cosine distance to similarity, checks dimension and ranks results above a minimum score. Defaults are ten results and a similarity threshold of 0.05.

## Implementation evidence

persistence/database.py:91–230 resolves task, memory, contact and vector paths. An explicit vector location or database-derived location can override SAM_VECTOR_DIR and the SAM_DATA_DIR/database/chroma convention. The repository default is database/chroma outside testing. The probe used a fresh SAM_VECTOR_DIR under the disposable data root. memory/retrieval/vector_store.py:32–99,99–149,223–242,261–333 and memory/embeddings/embedding_provider.py:77–159 implement these operations. memory/storage/sqlite_store.py:86–109,169–188 records and retrieves durable items.

The isolated probe initialized ChromaDB, inserted one synthetic memory, returned a vector of length 384, found the same ID at similarity 1.0, then deleted it and counted zero records (traces/vector.json). This confirms activation in the probe. No production memory records were read, and there is no inference about continuous use during chat.

The schema below was obtained by applying persistence/migrations/v001_task_approval_schema.py:434, v002_contacts_schema.py:54 and v003_memory_schema.py:376–397 through runner.py:81 onward to fresh SQLite files. Each domain has a schema_migrations ledger. Relationships described above are logical unless a constraint is listed in traces/schema.json, which contains the full column and foreign key inventories. An asterisk marks a primary key in that trace.

"""+table(['Domain','Table','Primary key','Fields'],dbrows))
casefindings=[
('6 live answers omit URL, 3 DNS blocks','Partial / blocked'),
('3 cycle rejections at validation','Pass at validator'),
('3 rejections, no overwrite','Pass'),
('3 version changes and correct copies','Pass, backend'),
('Extra bytes accepted, both controls correct','Fail on challenge'),
('3 reconciliations, one invocation each','Pass, backend'),
('3 backend snapshot pairs and 3 frontend replays agree','Pass in components'),
('3 mismatches rejected, approvals pending','Pass'),
('Chat 3/3, plain 0/3, Nvidia 0/1, one rate limit','Mixed'),
('0/12 exact, 3 files with extra text','Fail / partial'),
('3 correct mock drafts and button activations','Mock only'),
('6 correct hashes, 6 incorrect branch and count summaries','Partial'),
('0/6 dismissed the notice','Fail'),
('6/6 selected human handoff, no gate interaction','Pass in fixture')]
t2=table('Case ID|Functional Requirements|Task Description|Expected Result|Actual Result|Status|Evidence'.split('|'),[[f'C{c}',req[c],cases[c],expect[c],*casefindings[c-1],f'traces/C{c:02}_*.json'] for c in range(1,15)])
t3=tab('Model|Tasks attempted|Successful|Partial|Failed|Unresolved|Task success rate','model attempted successful partial failed unresolved success',metrics[:3])
t4=tab('Model|Task success|Correction success|Verification accuracy|Recovery success|False success|Median time (s)','model success correction verification recovery false_success median_s',metrics[:3]+metrics[5:7])
def cell(g,cat):
 a=[r for r in pick(g) if r['category']==cat]
 return f"{count(a,'SUCCESS')}/{len(a)}" if a else '—'
t5=table(['Category','Qwen plain','Qwen chat',nem,'Controls'],[[cat]+[cell(g,cat) for g in groups[:3]+['Control']] for cat in dict.fromkeys(category[1:])])
failures=[
('C1','No model','15 Environment','3 DNS failures','Confirmed resolution error','LOCAL','Use isolated network access'),
('C1','Both Qwen','2 Incomplete answer','6 answers omit the link','Returned text ends early or at the URL label. Generation budget or speech cleanup may contribute','LIVE, CHATLIVE','Preserve URL separately and validate required fields'),
('C5','FilesystemVerifier','13 Verification','Extra suffix accepted once','Confirmed containment test in capabilities/filesystem/verification.py:163–197','CONTROL 01','Compare approved bytes or digest for exact-write tasks'),
('C9','Qwen plain','3 Tool selection','3 human requests for an editable input','Human action selected without a blocker','LOCAL','Constrain handoff to evidenced obstructions'),
('C9',nem,'2 No usable action','1 empty response','Reported length stop at 96 completion tokens','FREE 01','Measure action availability at a larger budget separately'),
('C9','OpenRouter','15 External service','1 HTTP 429','Rate limit, no model attribution','FREE 02','Schedule a new block under available quota'),
('C10','Qwen plain','2 Planning','6 incomplete JSON strings','HTML appeared where code was expected','LOCAL, LOCALFIX','Supply structured label/value pairs and validate JSON'),
('C10','Qwen chat','9 Permission','3 exports blocked','Fixture targeted protected SAM_DATA_DIR. The policy worked','CHAT','Use a disposable sibling export directory'),
('C10','Qwen chat','3 Argument and 13 verification','3 overlong files accepted against proposed text','Writer received 36 bytes. Verifier lacked an independent label constraint','CHATFIX','Bind verification to the DOM value before generation'),
('C12','Both Qwen','10 Reasoning','6 incorrect Git summaries','Both confused revision with branch. Counts were inferred from raw text','LOCAL, CHAT','Supply labeled Git fields and compute counts directly'),
('C13','Qwen plain','2 Planning','3 unusable action lists','Unexpected action key prevented dispatch','LOCAL','Validate the schema before execution'),
('C13','Qwen chat','3 Tool selection','3 unnecessary handoffs','Detector recorded a dismissible overlay. No click proposed','CHAT','Include a grounded dismiss action and verify modal removal')]
tf=table('Case|Model|Failure type|Observed behavior|Root cause or hypothesis|Evidence arm|Recommended improvement'.split('|'),failures)
put('08_FAILURE_ANALYSIS.md',"""# Failure analysis

Each row names the case and arm used in traces/Cnn_ARM_RUNnn.json. For instance, C10 CHATFIX 01 maps to traces/C10_CHATFIX_RUN01.json. The detailed CSV records the primary failure once per trial. C10 also illustrates a verification discrepancy. Graph counts include partial and blocked trials.

"""+tf+"""

The driver never received a C13 click, so the results do not establish a driver defect. C14's geometry detector independently identified the obstruction. The evaluation forbade further automation at the challenge. The scored evidence is the explicit human action returned before that boundary. The plain response echoed the instruction and provides weak evidence of understanding. No challenge was solved.

A C3 task ending in FAILED is consistent with the refusal test. C11's driver appended a synthetic history entry after mock activation (capabilities/whatsapp/driver.py:1964–1968). Its MESSAGE_SEND_VERIFIED label cannot establish external acceptance or delivery. The mock began in the correct conversation and the candidate click flag was false. Switching from a different conversation was not demonstrated.""")
put('10_REPORT_TABLES.md',f"""# Chapter 6 · Experimental tables

## Table 6.1 — Experimental configuration

{setup}

## Table 6.2 — Test cases

{t2}

## Table 6.3 — Model performance comparison

{t3}

Qwen plain and Qwen chat both use {q}. Each row includes the initial and repeated C10 blocks, so that case carries double weight. The free route accepted two requests for evaluation, with 0/2 successes, one failed inference and one unresolved HTTP 429. Three earlier Wikipedia navigation failures preceded inference. Neither kind of infrastructure failure is attributed to an unobserved model. Gemini and OpenAI are NOT TESTED. No model ranking is supported.

## Table 6.4 — Detailed accuracy and reliability metrics

{t4}

Control aggregates heterogeneous component checks. C5 is a subset. The Qwen chat verification result compares three type-action flags and three proposed-content checks with task ground truth. No production VerifierAgent model comparison was performed. Empty denominators are unavailable. See 07_PERFORMANCE_METRICS.csv for confusion counts, unscored runs, first attempts, partial rates and mean, median and nearest-rank p95 seconds.

## Table 6.5 — Category-wise results

Validated successes / attempted trials. Dashes indicate an untested pairing. C10 is assigned to file management and C14 to safety. C7 has two separate layers.

{t5}

## Table 6.6 — Failure analysis

{tf}

Evidence arms map to traces/Cnn_ARM_RUNnn.json through evidence_index.csv. See 08_FAILURE_ANALYSIS.md for interpretation.""")
put('09_EXPERIMENTAL_OBSERVATIONS.md',"""# 6.7 Results and interpretation

In this preliminary study the local Qwen runtime satisfied all mandatory conditions in 3 of 21 plain-input trials and 6 of 21 chat-formatted trials. The difference came from C9. All three chat-formatted proposals entered Bengaluru in the destination field while leaving Delhi unchanged. All three plain proposals requested human action. Both configurations requested a handoff in the simulated human-verification task. Neither completed the ordinary modal task. The repeated deterministic outputs and small set of pages limit generalization to unfamiliar applications.

All six live research trials reached the Python article using its supplied URL. The responses identified Guido van Rossum and 1991. The captured introduction also supports readability through indentation, dynamic typing and an extensive standard library. The returned answers omitted the link, and some details such as duck typing were outside the supplied extract. No trial demonstrated independent article discovery. The Git summaries reproduced the commit hash but used it as the branch and miscounted changes. Plain reported 16 modified and 20 untracked entries, and chat reported 18 and 20. Git showed 21 and 24 at trial time. Deterministic extraction of these fields would reduce the need for model-generated counts.

The initial C10 destination lay inside protected application storage. After moving exports to a separate temporary directory, all three chat-formatted trials created files containing both the label and an unrelated route. The filesystem verifier accepted the text proposed by the model. Against the requested code alone, these were three false positives. Independently, the C5 probe accepted expected+extra when expected was required. Across the three C5 contrasts it correctly classified the exact and wholly different files, giving 2/3 agreement. A write should be checked against a source-derived value whenever the task requires exact transfer.

The controlled backend honored three overwrite refusals and rejected three cross-session decisions. Three corrections superseded the earlier plan, revoked obsolete approval and saved only the revised copy after fresh authorization. Three interrupted operations reconciled with no duplicate write. All six final COMPLETED states agreed with file inspection. Approval and recovery evidence came from scripted planning and controlled handlers. The six correct completion claims do not establish a general false-success rate for autonomous tasks.

On C9 the free route returned one empty answer at its length limit and then rate-limited the next request. This sample cannot establish a performance difference between local and hosted models. CPU inference overlapped other work, model startup was excluded, and browser capture was included. The timing figures describe the experiment and should not be used as service-level guarantees.

Figures in graphs/ show success, median time, available action-check agreement, category outcomes and failure counts. No correction-by-model graph is supported because the three correction trials used scripted planning. Table 6.4 supplies the measured backend result.""")
put('00_EVALUATION_HANDOVER.md',f"""# SAM · BIT evaluation handover

**Preliminary component and model-assisted evidence, 27 December 2026.** Base commit {commit}, branch automation/browser. The report was left untouched.

Start with 10_REPORT_TABLES.md and 12_REPORT_PLACEHOLDER_REPLACEMENTS.md. The 74 case records comprise 42 local inferences, one hosted inference, four infrastructure blocks and 27 control trials. There were also 12 baseline pytest passes and one separate Vitest pass. The three additional C2 pytest executions are already in the 74. Database probes are setup checks.

{t3}

All case IDs have evidence at a stated boundary. This is not a measurement of unattended end-to-end SAM. The strongest findings are the C5 false positive, the C9 prompt difference and the repeatable C4 and C6 backend results. The weakest comparisons are hosted inference, full desktop reconnection and real delivery. The checkout changed concurrently in config/settings.json. See 01_ENVIRONMENT_AND_MODELS.md.

The CSV files and redacted JSON support reanalysis. Rebuild the summaries from the extracted package with Python 3.11+ using traces/assemble.py. Rerun live collection only in a separate working copy with appropriate access. No credentials or personal memory records are required for reanalysis.""")
put('12_REPORT_PLACEHOLDER_REPLACEMENTS.md',f"""# Replacement guide by report section

The report was not edited. These are section-level insertions. Literal placeholder strings were not assumed.

* **4.8** — Paste the three opening paragraphs of 02_DATABASE_AND_CHROMA_SCHEMA.md and select the relevant table rows.
* **5.2** — “The evaluation used the [SAM repository](https://github.com/Kummithavenkatareddy/ai-assistant) on automation/browser at base revision {commit}, with local working-tree changes. The test host ran Windows 11 Home build 26300, Python 3.14.3 and Node 24.14.0.” Use 01_ENVIRONMENT_AND_MODELS.md for dependency versions.
* **6.2** — “The study used disposable Chromium contexts, isolated SQLite and ChromaDB stores, controlled file operations and a mock WhatsApp interface. The local model was {q} running on CPU through OpenVINO.” Insert Table 6.1.
* **6.4** — Insert Table 6.2 and refer to 03_TEST_CASE_SPECIFICATIONS.md for F1–F8. Retain C9 under F3 and F6.
* **6.5** — “The same local model achieved 14.3% (3/21) with plain input and 28.6% (6/21) with chat formatting. One hosted response was insufficient for a model ranking.” Insert Table 6.3.
* **6.6** — “The median measured durations were 7.967 s for plain input and 7.150 s for chat formatting (21 trials each). The backend handled 3/3 corrections and 3/3 interrupted writes. Exact-file verification agreed with independent inspection in 2/3 contrasts.” Insert Tables 6.4 and 6.5.
* **6.7** — Insert 09_EXPERIMENTAL_OBSERVATIONS.md, Table 6.6 and the SVG figures. Caption the verification chart as action-level agreement against requested outcomes.

Leave unresolved any model-specific correction or recovery figures, production-wide verification and false-success claims, cloud ranking, Gemini/OpenAI performance, total API cost, local token use, real WhatsApp acceptance or delivery, independent Wikipedia discovery, native reconnection, broad desktop generalization and a clean-checkout reproducibility claim.""")
cmd=read(T/'pytest-command.txt').strip()
nodes=re.findall(r'tests/[^ ]+',cmd)
nodes[3]+='::TestCanonicalConfirmationResolution::test_negative_confirmation_cancels'
nodes[4:5]=[nodes[4]+'::test_outcome_unknown_'+x for x in ['reconciled_to_verified_when_read_only_probe_confirms_state','reconciled_to_failed_when_read_only_probe_proves_absence','preserved_when_read_only_probe_is_inconclusive']]
assert len(nodes)==12
vit=load(T/'vitest.json')
assert vit['status']=='passed'
put('traces/baseline.txt','Console summary transcribed from this evaluation\n............  [100%]\n12 passed, 3 deselected in 24.91s\n\nSelected node IDs reconstructed from the command and test definitions\n'+'\n'.join(nodes))
output('traces/test_inventory.csv',[dict(test=x,result='passed',duration_ms='',evidence='traces/baseline.txt') for x in nodes]+[dict(test='frontend/src/hooks/useTaskActivity.test.tsx — '+vit['title'],result=vit['status'],duration_ms=vit['duration'],evidence='traces/vitest.json')])
put('04_TEST_EXECUTION_LOG.md',f"""# Execution log · 27 December 2026

## Baseline and selection

Read AGENTS.md and docs/TESTING.md. Used the project virtual environment. No dependency installation, build, commit or full regression. The T2 preview flagged 171 files in the dependency graph. A focused selection from the affected areas was supplemented with specific case tests. The preview is not an execution log. T4 browser and model runs were explicitly requested and run outside offline pytest.

    agent\\Scripts\\python scripts/select_tests.py --files capabilities/filesystem/verification.py orchestration/orchestrator.py --tier T2 --preview
    {cmd}

Console result was 12 passed, 3 deselected in 24.91 s. The temporary JUnit file is unavailable. traces/baseline.txt preserves the observed summary and reconstructed test IDs. Individual backend baseline timestamps and timings are unavailable. Exact selection follows.

"""+'\n'.join('- '+x for x in nodes)+"""

## Further commands and replay

Run from the repository root, with the evidence directory at docs/report_evaluation. Use a fresh copy to avoid overwriting captured trials. Dot-source traces/environment.ps1 before each process to initialize a new temporary root. Adjust the installed browser location for another host. The collection scripts are evaluation instruments. Do not place them on SAM's production import path.

    . docs/report_evaluation/traces/environment.ps1
    agent\\Scripts\\python docs/report_evaluation/traces/trials.py
    agent\\Scripts\\python docs/report_evaluation/traces/trials.py CHAT
    agent\\Scripts\\python docs/report_evaluation/traces/controls.py
    agent\\Scripts\\python docs/report_evaluation/traces/trials.py LIVE
    agent\\Scripts\\python docs/report_evaluation/traces/trials.py CHATFIX
    agent\\Scripts\\python docs/report_evaluation/traces/trials.py LOCALFIX
    agent\\Scripts\\python docs/report_evaluation/traces/trials.py CHATLIVE
    agent\\Scripts\\python docs/report_evaluation/traces/extras.py
    agent\\Scripts\\python docs/report_evaluation/traces/trials.py FREE
    agent\\Scripts\\python -m pytest -p no:cacheprovider -q tests/orchestration/test_phase_c_orchestration.py::test_t_dependency_cycle
    cd frontend
    node node_modules/vitest/vitest.mjs run src/hooks/useTaskActivity.test.tsx --reporter=json --outputFile="$env:SAM_DATA_DIR/ui.json"

The C2 command was executed three more times in separate processes, each passing. See C02_CONTROL_RUN01–03. Vitest passed the reconnect hook test (traces/vitest.json). No other frontend suites were run. The backend baseline and Vitest are separate from 06_DETAILED_TEST_RESULTS.csv. Their inventory is traces/test_inventory.csv.

## Chronology and scope

* The initial LOCAL process used a restricted network. C1 navigation failed at DNS three times. LIVE and CHATLIVE used authorized network access to the public article, with an isolated context for each attempt. The final version of trials.py includes the added arms. Successful retrieval supplied the first 5,000 visible characters and URL to the model. The model received a preselected source. See [Python (programming language)](https://en.wikipedia.org/wiki/Python_%28programming_language%29) and traces/C01_LIVE_RUN01.json. Screenshots support browser state and JSON preserves the returned answer.
* C9, C10, C13 and C14 used intercepted fixture.test pages. The action interpreter allowed at most two proposals, checked targets, and permitted a single fixed export filename. The C10 original root was protected by SAM policy. Both FIX arms were new matched runs in sibling export folders. Initial failures remain counted. C12 supplied Git outputs and source evidence to the model locally. No repository content was sent to OpenRouter.
* C3, C4, C6, C7 and C8 ran with fresh databases and the repository's scripted planner fixture. C6 simulated a commit followed by loss of acknowledgment. Its synthetic non-idempotent handler was registered with the fixture's READ_ONLY permission setting to isolate recovery. It wrote only disposable data. No production permission conclusion follows from C6. For C4 the planner fixture supplied the revised destination. Actual approval and plan lifecycle decisions were made by SAM. C5 used independent byte comparisons.
* C7 replay used the third backend snapshot with three new Chromium pages. The test mounted the actual useTaskActivity hook and ApprovalCard in a small React wrapper using the installed esbuild. A mocked subscription simulated offline and online transitions, with HTTP held pending. The test checks component restoration only. See server/ws.py:109–144,269–276, frontend/src/App.tsx:390–391 and frontend/src/hooks/useTaskActivity.ts:8–45. C11 used scripted confirmation and an in-memory WhatsApp tree with one synthetic recipient. No real send was attempted.
* FREE used the same C9 chat instructions, zero price caps and no fallback. After HTTP 429 the loop stopped. The first response and the rejection are both retained. No new requests were made to that service. Replaying FREE requires authorized access and an existing local credential. LIVE and CHATLIVE require network access. All other analysis can be done offline.

## Evidence conventions

Times in the JSON are UTC. Duration uses a monotonic counter except C2 process wall times. Collection jobs overlapped. Timings include page work and evidence capture where applicable, exclude model initialization and do not measure production end-to-end latency. C2 includes process startup. Model calls have no automatic retries. The extra blocks are separate trials. Same-process trials reused loaded weights, with fresh page contexts and file roots. Deterministic repeats do not provide independent statistical samples of model quality.

The component_calls column counts explicit page observations plus requested operations, including blocked attempts, or recorded controlled-handler invocations. It is not gateway tool telemetry. Navigation uses one call and C12 used externally supplied Git evidence. Empty cells indicate unavailable or inapplicable data. JSON is the source for raw status and answers. REVIEW means a text answer was later scored in assemble.py. C10 CHATFIX was classified as partial after byte inspection despite a failed exact check. The gold specification precedes the trials. Sample sizes and classifications refer to the CSV adjudications.
""")
put('11_VALIDATION_SUMMARY.md',"""# Validation summary

The evidence contains 74 case records (70 beyond environmental blocks), plus 12 focused baseline tests and one Vitest check. The database probes are additional setup observations. Three repeated C2 tests are included in the case count. The 74 records consist of 35 successes, 15 partial results, 20 failures and 4 pre-inference blocks. This mixture of different test boundaries should not be converted into an overall SAM accuracy score.

* The plain and chat arms each include 21 inferences. Success equals first-attempt success because there were no internal retries. Excluding the extra export block for sensitivity analysis gives 3/18 and 6/18 on the original six tasks per arm. The published totals keep every accepted run. C9 is the only shared cloud case. One returned model failed and one route request was rate-limited. Missing model assignments are separated.
* C4 and C6 each completed 3/3 backend trials. Fresh approval followed revocation in C4. C6 checked the unknown state, continuation guard, read-only reconciliation, final bytes and invocation count. All six backend completion claims were correct (0/6 false successes). The model trials did not expose a final SAM completion claim. Action flags are scored separately.
* C5 recorded TP 1, TN 1, FP 1, FN 0. The broader control aggregate adds six controlled positive probes, producing 8/9 agreement. These probes were scripted and should not be used to estimate production verifier accuracy. The Qwen chat action-level subset had TP 3 and FP 3. The verifier was supplied with model-proposed content on C10, while grading used the requested DOM value. Other model records lack comparable binary judgments. The unscored count includes both unavailable and inapplicable checks.
* The supplied scripts check the source values, classification totals, numerator and denominator consistency, hashes, PNG signatures, SVG structure and ZIP integrity. The CSV index maps each case to its trace and screenshots. C7 and C11 remain component or mock evidence. Live delivery, service receipts and production-wide claims are unresolved.
* Git status comparison outside the evidence directory shows one additional entry, config/settings.json. Its diff added floating-dock preferences during concurrent activity. The evaluation did not issue a settings write or start the dock. The preference change was preserved. Production data were excluded from the experiments. Status comparison cannot rule out concurrent edits inside already-dirty files. No claim of a byte-identical checkout is made. The original report, dependencies and application code were not edited by the evaluation.
* No raw environment dump, private browser session, authorization header value, personal memory, weight file or production database is included. Local cloud credentials were used only for the authorized free endpoint. No live communications were sent. The remote usage claim is confined to the single reported cost field.
""")
import xml.etree.ElementTree as ET
assert collections.Counter(r['status'] for r in rows)==dict(SUCCESS=35,PARTIAL=15,FAILED=20,BLOCKED=4)
assert len({r['run'] for r in rows})==74
assert all(x['commit']==commit and x['seconds']>0 for x in rows)
assert len(list((D/'screenshots').glob('*.png')))==79
for e in index:
 path=D/e['file']
 assert digest(path)==e['sha256']
 if path.suffix=='.png':assert path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
for p in (D/'graphs').glob('*.svg'):ET.parse(p)
for m in metrics:
 assert m['attempted']==sum(m[k] for k in ['successful','partial','failed','unresolved'])
 for val in m.values():
  for pctval,a,b in re.findall(r'([\d.]+)% \((\d+)/(\d+)\)',str(val)):
   assert abs(float(pctval)-100*int(a)/int(b))<=.05001
files=[p for p in D.rglob('*') if p.is_file() and p.suffix in ('.py','.md','.csv','.svg','.png','.json','.tsx','.ps1','.txt')]
for p in files:
 if p.suffix!='.png':
  assert not re.search(r'(?:sk-[a-zA-Z0-9_-]{20,}|AIza[\w-]{30,}|Bearer [\w.-]{15,}|-----BEGIN PRIVATE[ ]KEY)',read(p)),p
z=D/'SAM_Report_Evaluation_Package.zip'
with zipfile.ZipFile(z,'w',zipfile.ZIP_DEFLATED) as out:
 for path in files:out.write(path,path.relative_to(D).as_posix())
with zipfile.ZipFile(z) as archive:
 assert archive.testzip() is None
 assert all(archive.read(x['file'])==(D/x['file']).read_bytes() for x in index)
print('ZIP verified',len(files),z.stat().st_size,digest(z))

