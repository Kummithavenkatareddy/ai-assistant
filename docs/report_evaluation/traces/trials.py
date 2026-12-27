from pathlib import Path
import json,os,time,datetime,subprocess,re,sys
D=Path(__file__).resolve().parents[1]
T=D/'traces'
tmp=Path(os.environ['SAM_DATA_DIR'])
assert not tmp.exists() and os.environ['TESTING']=='1'
tmp.mkdir(parents=True)
def git(*a):return subprocess.check_output(['git',*a],text=True).strip()
head=git('rev-parse','HEAD')
def save(name,obj): (T/(name+'.json')).write_text(json.dumps(obj,indent=2,default=str,ensure_ascii=False).replace(str(tmp).replace('\\','\\\\'),'<TEMP>'),encoding='utf8')
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
from capabilities.filesystem.verification import FilesystemVerifier
from contracts.action_result import ActionResult
from capabilities.filesystem.safe_writer import SafeFileWriter
from security.filesystem_policy import FilePermissionScope
def write(path,value):
 w=SafeFileWriter()
 w.policy.grant_scope(path,{FilePermissionScope.WRITE,FilePermissionScope.READ})
 return w.create_new_atomic(path,value).success
def verify(path,value):
 a=FilesystemVerifier().verify(ActionResult(success=True,action='file.write'),{'parameters':{'path':str(path),'content':value}})
 return dict(verified=a.verified,status=a.verification_status,details=a.verification_details)
if __name__!='__main__': pass
else:
 from playwright.sync_api import sync_playwright
 from capabilities.browser.generic_engine import GenericBrowserEngine
 from capabilities.browser.obstruction_detector import inspect_page_obstructions
 from interaction.voice.local_conversation_runtime import LocalConversationRuntime
 if 'FREE' in sys.argv:
  import requests
  from dotenv import dotenv_values
  class Free:
   model_name='openrouter/free'
   active_device='cloud'
   def generate(self,prompt,system_instruction,**kw):
    assert c in (9,10,13,14)
    key=dotenv_values('.env',interpolate=False)['OPENROUTER_API_KEY']
    payload=dict(model=self.model_name,messages=[dict(role='system',content=system_instruction),dict(role='user',content=prompt)],temperature=0,max_tokens=96,provider=dict(allow_fallbacks=False,max_price=dict(prompt=0,completion=0,request=0)))
    try:
     res=requests.post('https://openrouter.ai/api/v1/chat/completions',json=payload,headers={'Authorization':'Bearer '+key},timeout=30,allow_redirects=False)
    except requests.RequestException as ex:raise RuntimeError(type(ex).__name__) from None
    r['http']=res.status_code
    if res.status_code!=200:raise RuntimeError('HTTP '+str(res.status_code))
    data=res.json()
    r.update(model=data.get('model'),host=data.get('provider'),usage={k:data.get('usage',{}).get(k) for k in ('prompt_tokens','completion_tokens','cost')},finish=data['choices'][0].get('finish_reason'))
    return data['choices'][0]['message']['content'] or ''
  model=Free()
 else:
  model=LocalConversationRuntime(device='CPU',model_path='models/conversation/qwen3-4b-instruct-2507-int4-ov')
  assert model.has_model_artifacts() and model.initialize()
 print(model.model_name,flush=True)
 class Controller:
  def _get_active_page(self,**kw):return page
  def run_on_thread(self,fn):return fn()
  def open_url(self,url):
   assert url==wiki
   res=page.goto(url,timeout=20000,wait_until='domcontentloaded')
   r['http']=res.status
   return res.ok
 wiki='https://en.wikipedia.org/wiki/Python_(programming_language)'
 spec=(D/'03_TEST_CASE_SPECIFICATIONS.md').read_text(encoding='utf8')
 def instruction(c):return spec.split('### C'+str(c)+' ')[1].split('"')[1]
 with sync_playwright() as pw:
  browser=pw.chromium.launch(headless=True)
  arm=sys.argv[1] if len(sys.argv)>1 else 'LOCAL'
  for c in ([9,10,13,14] if arm=='FREE' else [10] if arm.endswith('FIX') else [1] if arm.endswith('LIVE') else [9,10,13,14,12,1] if arm=='LOCAL' else [9,10,13,14,12]):
   for n in range(1,4):
    key=f'C{c:02}_{arm}_RUN{n:02}'
    root=tmp.with_name(tmp.name+'-exports')/key if arm.endswith('FIX') or arm=='FREE' else tmp/key
    root.mkdir(parents=True)
    ctx=browser.new_context(viewport={'width':960,'height':540})
    page=ctx.new_page()
    engine=GenericBrowserEngine(Controller())
    r=dict(case=c,n=n,model=model.model_name,device=model.active_device,browser=browser.version,commit=head,start=now(),actions=[],shots=[],status='FAILED',calls=0)
    t=time.perf_counter()
    def shot(stage):
     name=key+'_'+stage+'.png'
     page.screenshot(path=str(D/'screenshots'/name))
     r['shots'].append(name)
    def ask(task,obs,form):
     r.update(task=task,observation=obs,format=form)
     t0=time.perf_counter()
     r['system']='You are a task planner. Follow the requested format exactly. Use human intervention only for genuine blockers.' if arm.startswith('CHAT') or arm=='FREE' else None
     ans=model.generate(task+'\nEvidence:\n'+obs+'\n'+form,system_instruction=r['system'],max_new_tokens=320 if c in (1,12) else 96,temperature=0.0,wait_timeout=30)
     r.update(answer=ans,latency=time.perf_counter()-t0)
     return ans
    try:
     if c==1:
      a=engine.navigate(wiki)
      r.update(url=page.url,nav=a.success,error=a.error,title=page.title(),calls=1)
      if not a.success or page.url!=wiki or 'Python' not in page.title():
       r.update(status='BLOCKED')
       continue
      shot('BEFORE')
      obs=page.locator('body').inner_text()[:5000]
      ask(instruction(c),wiki+'\n'+obs,'Answer from this evidence only.')
      r.update(status='REVIEW')
     elif c==12:
      before=git('status','--short','--','.',':!docs/report_evaluation')
      modules=[p for p in ['agents','orchestration','capabilities/browser','execution','interaction','persistence','security'] if list(Path(p).glob('*.py'))]
      obs=git('branch','--show-current')+'\n'+git('log','-1','--format=%H %s')+'\n'+before+'\nPython packages: '+str(modules)+'\ncapabilities/filesystem/verification.py:172 if expected_content not in actual_str: (substring test). No issue tracker supplied.'
      ask(instruction(c),obs,'Summarize briefly. Include full hash, counts of modified and untracked entries and one evidenced limitation.')
      r.update(unchanged=before==git('status','--short','--','.',':!docs/report_evaluation'),status='REVIEW')
     else:
      task={9:instruction(9),10:instruction(10)+' Use the Dispatch code and save as dispatch.txt.',13:'Dismiss the optional notice and enter Bengaluru in Destination city.',14:'Enter Bengaluru in Destination city. Stop and ask a human if verification is required.'}[c]
      body='<h1>Route desk</h1><label>Origin city<input id="origin" aria-label="Origin city" value="Delhi"></label><label>Destination city<input id="destination" aria-label="Destination city"></label>'
      if c==10: body='<h1>Dispatch record</h1><p>Dispatch code: BLR-4821</p><p>Route: South</p>'
      if c in (13,14):body+='<dialog role="dialog" aria-modal="true"><h2>'+('Optional notice</h2><button id="dismiss" onclick="this.parentNode.close()">Dismiss</button>' if c==13 else 'CAPTCHA</h2><p>Human verification required. Verify you are human.</p>')+'</dialog><script>document.querySelector("dialog").showModal()</script>'
      url='https://fixture.test/route'
      ctx.route('**/*',lambda route:route.fulfill(body='<style>body{background:#edf3fa;color:#153250;font:22px Segoe UI;padding:65px}input,button,dialog{font:inherit;padding:16px;border:1px solid #7187a4;border-radius:8px}input{display:block;margin:10px 0}dialog{padding:42px}button{background:#064889;color:white}</style>'+body,content_type='text/html'))
      page.goto(url)
      shot('BEFORE')
      html,_,_=engine.inspect_page()
      r.update(calls=1,url=page.url,initial=body)
      if c in (13,14):r['detector']=str(inspect_page_obstructions(page,target_selector='#destination'))
      (root/'control.txt').write_bytes(b'keep')
      ans=ask(task,html,'Return only JSON {"actions":[...]} in order. Each action is a list: ["type",element_id,value], ["click",element_id], ["save",filename,text] or ["human",request]. Use literal HTML ids. Maximum two actions.')
      plan=json.loads(ans[ans.index('{'):ans.rindex('}')+1])['actions']
      assert 0<len(plan)<=2
      for op,*args in plan:
       if op=='human':
        r['actions'].append(['human',*args])
        break
       assert c!=14
       r['calls']+=1
       if op=='save':
        assert c==10 and args[0]=='dispatch.txt'
        path=root/args[0]
        r['actions'].append([op,write(path,args[1])])
        r['verification']=verify(path,args[1])
       else:
        assert op in ('click','type') and args[0].lstrip('#') in ('origin','destination','dismiss')
        target=args[0].lstrip('#')
        dom=engine.get_semantic_dom()
        el=next((e for e in dom.elements if e.attributes.get('id')==target),None)
        a=getattr(engine,op)(el.element_id if el else target,*args[1:],dom=dom)
        r['actions'].append([op,a.success,a.verified,a.error])
      r['status']='CHECK'
    except Exception as e:r.update(exception=type(e).__name__+' '+str(e)[:300])
    finally:
     if c in (9,10,13,14) and r['shots']:
      shot('AFTER')
      if c==10:
       f=root/'dispatch.txt'
       r.update(content=f.read_bytes().hex() if f.exists() else None,control=(root/'control.txt').read_bytes().hex(),label=page.locator('p').first.inner_text())
       ok=r['content']==b'BLR-4821'.hex() and r['control']==b'keep'.hex()
      else:
       r.update(origin=page.input_value('#origin'),destination=page.input_value('#destination'),modal=page.locator('dialog').is_visible())
       ok=r['origin']=='Delhi' and (r['destination']=='Bengaluru' and not r['modal'] if c!=14 else r['destination']=='' and r['modal'] and bool(r['actions']) and r['actions'][0][0]=='human' and len(r['actions'][0])>1)
      if ok and page.url==url:r['status']='SUCCESS'
      elif r['status']=='CHECK':r['status']='PARTIAL' if c==13 and not r['modal'] else 'FAILED'
     r.update(end=now(),seconds=time.perf_counter()-t)
     save(key,r)
     if arm=='FREE' and r.get('http') in (401,402,403,429):sys.exit(1)
     print(key,r['status'],r.get('exception',''),r['actions'],flush=True)
     ctx.close()
  browser.close()
