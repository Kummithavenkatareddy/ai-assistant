from trials import *
from playwright.sync_api import sync_playwright
subprocess.run(['node','-e',"""require('./frontend/node_modules/esbuild').buildSync({stdin:{resolveDir:process.cwd()+'/frontend',loader:'tsx',contents:require('fs').readFileSync('docs/report_evaluation/traces/view.tsx','utf8')},define:{'import.meta.env':'{}'},bundle:true,outfile:process.env.SAM_DATA_DIR+'/probe.js'})"""],check=True)
msg=dict(type='INITIAL_STATE',**json.loads((T/'frontend-input.json').read_text()))
with sync_playwright() as pw:
 b=pw.chromium.launch()
 for n in range(1,4):
  p=b.new_page(viewport={'width':900,'height':560})
  p.on('pageerror',lambda e:print(str(e)))
  p.route('**/*',lambda route:route.abort())
  p.set_content('<style>body{background:#edf3fa;color:#173259;font:18px Segoe UI;margin:50px}article{background:white;padding:22px}button{padding:8px;margin:10px}svg{width:18px;height:18px}</style><div id="root"></div>')
  p.add_script_tag(path=tmp/'probe.js')
  p.wait_for_function("!!window.connect",timeout=3000)
  t=time.perf_counter()
  key=f'C07_UI_RUN0{n}'
  r=dict(case=7,n=n,commit=head,start=now(),shots=[],states=[])
  for stage in ['BEFORE','OFFLINE','AFTER']:
   online=stage!='OFFLINE'
   p.evaluate('x=>window.connect(x)',online)
   p.wait_for_timeout(100)
   if online:
    p.evaluate('x=>window.receive(x)',msg)
    p.wait_for_selector('article',timeout=3000)
   r['states'].append(dict(text=p.locator('body').inner_text(),same=p.evaluate("x=>document.querySelector('article')?.dataset.id===x",msg['pending_approvals'][0]['approval_id']),task=p.evaluate("document.querySelector('section')?.dataset.task")))
   path=key+'_'+stage+'.png'
   p.screenshot(path=D/'screenshots'/path,full_page=True)
   r['shots'].append(path)
  r.update(end=now(),seconds=time.perf_counter()-t)
  save(key,r)
  p.close()
 b.close()
from tests.whatsapp.test_whatsapp_desktop_fixes import TestSendVerification,WhatsAppAutomation
from interaction.pending.confirmation_manager import ConfirmationManager
for n in range(1,4):
 t=time.perf_counter()
 target='Test Recipient'
 message='Route ready 4821'
 tree=TestSendVerification()._build_mock_tree(target,message)
 search,results,header,composer,history,button=tree.children
 history.children.clear()
 r=dict(case=11,n=n,start=now(),commit=head,target=target,message=message)
 cm=ConfirmationManager()
 conf=cm.register_confirmation(goal_id='test',action_name='whatsapp.send_message',parameters={'recipient':target,'message':message},prompt_text='Confirm mock send')
 r['approval']=cm.resolve_with_answer('yes')
 if r['approval']=='CONFIRMED':
  success,reason,data=WhatsAppAutomation(root_control=tree).send_message(contact_name=target,message=message,recipient_type='CONTACT')
  r.update(reported=success,verification=data.get('verification_status'),verified=data.get('verified'),stage=data.get('failure_stage'))
 r.update(query=search.typed_text,selected=results.children[0].clicked or results.children[0].invoked,header=header.Name,typed=composer.typed_text,activated=button.clicked or button.invoked,end=now(),seconds=time.perf_counter()-t)
 save(f'C11_MOCK_RUN0{n}',r)
 print(r)
