from trials import *
import sqlite3,hashlib,pytest
from persistence import migrations as m
schema={}
for domain,funcs in [('tasks',[m.ensure_task_approval_schema]),('contacts',[m.ensure_contacts_schema]),('memory',[m.ensure_authoritative_memory_schema,m.ensure_memory_manager_schema,m.ensure_layered_memory_schema])]:
 db=sqlite3.connect(tmp/(domain+'.sqlite'))
 for f in funcs:f(db)
 schema[domain]={name:dict(columns=[x[1]+('*' if x[5] else '') for x in db.execute(f'pragma table_info("{name}")')],references=[list(x[2:5]) for x in db.execute(f'pragma foreign_key_list("{name}")')]) for name, in db.execute("select name from sqlite_master where type='table'")}
 db.close()
save('schema',schema)
from memory.retrieval.vector_store import MemoryVectorStore
v=MemoryVectorStore()
ok=v.add_or_update('synthetic','route code Bengaluru')
save('vector',dict(upsert=ok,stats=v.get_collection_stats(),dimension=len(v.get_vector('synthetic') or []),hits=v.search_similarity('route code Bengaluru'),deleted=v.delete('synthetic'),remaining=v.count()))
for i,b in enumerate([b'expected+extra',b'expected',b'other'],1):
 t=time.perf_counter()
 p=tmp/'probe.txt'
 r=dict(case=5,n=i,start=now(),commit=head,expected='expected')
 p.write_bytes(b)
 a=verify(p,'expected')
 actual=p.read_bytes()
 r.update(verification=a,actual=actual.hex(),digest=hashlib.sha256(actual).hexdigest(),truth=actual==b'expected',end=now(),seconds=time.perf_counter()-t)
 save(f'C05_CONTROL_RUN0{i}',r)
import tests.services.test_phase12_agent_acceptance as h
from unittest.mock import patch
from server.ws import WebSocketConnectionManager
def run(c,n):
 root=tmp/f'{c}_{n}'
 root.mkdir()
 orig=root/'original.txt'
 copy=root/'copy.txt'
 orig.write_bytes(b'original')
 r=dict(case=c,n=n,start=now(),commit=head,initial='original.txt = original, copy absent',probes=[],decisions=[])
 t=time.perf_counter()
 visible=False
 def invoke(p,ctx,k,calls):
  f=root/p['path']
  assert f in (orig,copy)
  f.write_bytes(b'revised')
  if c==6:return ActionResult(success=False,action=name,error='Lost reply after commit',execution_status=h.ExecutionStatus.OUTCOME_UNKNOWN,data={'path':str(f)})
  return ActionResult.execution_success(action=name,data={'path':str(f)})
 def check(a,ctx):
  match=visible and copy.exists() and copy.read_bytes()==b'revised'
  r['probes'].append(match)
  return match,'VERIFIED' if match else 'UNAVAILABLE','Read-only copy inspection' if match else 'Offline',{'file_exists':match or None}
 name='file.controlled_save'
 tool=h._ControlledTool(name=name,permission_level=h.PermissionLevel.CONFIRMATION_REQUIRED if c!=6 else h.PermissionLevel.READ_ONLY,idempotency_behavior=h.IdempotencyMode.NON_IDEMPOTENT,parameters={'path':h.ToolParameter('path','string',required=True)},handler=invoke)
 def plan(ctx):
  dest='copy.txt' if ctx.previous_plan or c==6 else 'original.txt'
  return h.PlanProposalContract(plan_id='plan_'+dest,plan_version=2 if ctx.previous_plan else 1,task_id=ctx.task_id,session_id=ctx.session_id,goal=ctx.goal,steps=[h.StepPlanContract(step_id='save',goal='Save revised to '+dest,tool_name=name,tool_args={'path':dest})])
 with pytest.MonkeyPatch.context() as mp:
  env=h._make_runtime(root,mp,tools=[tool],verifiers={name:h._ControlledVerifier(check)},planner_fn=plan)
  o=env['orchestrator']; am=env['approval_manager']; s=env['store']
  def state():return s.get_canonical_task('test').status
  def pending():
   for _ in range(160):
    a=[x for x in am.get_approvals_for_parent_or_task('test') if x['status']=='PENDING']
    if a and state() in ('WAITING_FOR_APPROVAL','WAITING_FOR_USER'):return a[0]['approval_id']
    time.sleep(.05)
   return None
  def decide(a,decision,session='owner'):
   x=o.resolve_approval(decision=decision,approval_id=a,session_id=session)
   r['decisions'].append([decision,session,x.get('success'),x.get('error_code'),am.get_approval(a)['status']])
  try:
   r['task']='Save revised to '+('copy.txt' if c==6 else 'original.txt')
   res=o.submit_task(h.OrchestrationRequest(task_id='test',goal=r['task'],session_id='owner'),wait_for_completion=c==6,timeout=8)
   if c==6:
    r.update(unknown=state(),blocked=o.continue_task('test')['code'])
    visible=True
    rec=o.reconcile_outcome_unknown('test',session_id='owner')
    r.update(reconciled=rec.get('reconciled'))
   else:
    a=pending()
    r.update(parked=state(),pending=bool(a))
    assert a
    if c==3:decide(a,'REJECTED')
    if c==8:decide(a,'APPROVED','other')
    if c==7:
     with patch('security.approval_manager.get_approval_manager',return_value=am),patch('persistence.task_state_store.get_task_state_store',return_value=s):
      snapshots=[]
      for _ in range(2):
       tasks,aps=WebSocketConnectionManager._build_initial_snapshots(None,'owner')
       snapshots.append(dict(tasks=[[x['task_id'],x['status']] for x in tasks],approvals=[[x.get('parent_task_id'),x.get('task_id'),x.get('approval_id')==a] for x in aps]))
      r.update(snapshots=snapshots)
      save('frontend-input',dict(tasks=tasks,pending_approvals=aps))
    if c==4:
     visible=True
     mod=o.modify_task_detailed(task_id='test',session_id='owner',updated_goal='Save revised to copy.txt instead',variable_updates={'path':'copy.txt'},reason='Keep original',trusted_source='user')
     r.update(modified=mod.accepted,plans=[[x['version'],x['status'],x['plan_data']['tasks'][0]['tool_arguments']] for x in s.list_task_plans('test')])
     decide(a,'APPROVED')
     new=pending()
     if new and new!=a and r['plans'][-1][-1].get('path')=='copy.txt':
      decide(new,'APPROVED')
      for _ in range(100):
       if state()=='COMPLETED':break
       time.sleep(.05)
    r['approval']=am.get_approval(a)['status']
  except Exception as e:r['exception']=type(e).__name__+' '+str(e)[:180]
  finally:
   r.update(final=state(),calls=tool.calls,original=orig.read_text(),copy=copy.read_text() if copy.exists() else None,end=now(),seconds=time.perf_counter()-t)
   save(f'C{c:02}_CONTROL_RUN{n:02}',r)
   print(c,n,r['final'],r.get('exception'),r.get('approval'),r['calls'],flush=True)
   h._close_runtime(env)
for c in [3,8,7,4,6]:
 for n in range(1,4):run(c,n)
