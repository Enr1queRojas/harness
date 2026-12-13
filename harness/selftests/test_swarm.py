"""Offline integration tests using disposable git repositories and fake CLI."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('swarm', ROOT/'swarm.py')
sw = importlib.util.module_from_spec(spec); spec.loader.exec_module(sw)
FAKE = r'''
import json, os, re, sys
from pathlib import Path
p=sys.stdin.read(); role=re.search(r'^- ROL: (.+)$',p,re.M)[1]
def field(k): return Path(re.search(r'^(?:- )?'+k+r'(?: \([^\n]*\))?: (.+)$',p,re.M)[1])
def write(path, text): path.parent.mkdir(parents=True,exist_ok=True); path.write_text(text)
mode=os.environ.get('FAKE_MODE','ok')
provider=sys.argv[1] if len(sys.argv)>1 else ''
if mode=='quota' and provider=='claude':
    print('usage limit reached',file=sys.stderr); sys.exit(9)
once_q=Path(sys.argv[0]).with_suffix('.quota')
if mode=='quota_once' and not once_q.exists():
    once_q.touch(); print('Error: usage limit reached, resets at 5pm',file=sys.stderr); sys.exit(9)
if role=='arquitecto':
    write(field('CONTRACT_DIR')/'CONTRACT.md','contract')
    for mid in re.findall(r'\[(m\d+)\][^\n]*question[^\n]*SIN RESPONDER', p):
        with open(field('OUTBOX'),'a') as f: f.write(json.dumps({'type':'answer','re':mid,'to':'datos','text':'respuesta-backend (arquitecto)'})+'\n')
    if 'FASE: PLAN' in p:
        deps=[] if mode=='conflict' else ['t1']
        write(field('PLAN_PATH'),json.dumps({'summary':'test','tasks':[{'id':'t1','role':'datos','depends_on':[]},{'id':'t2','role':'backend','depends_on':deps}],'done_criteria':['files exist']}))
    if mode=='human' and 'Respuesta:' not in p: write(field('HUMAN_PATH'),'Which option?')
elif role=='datos':
    write(Path('db/schema.txt'),'schema')
    if mode=='conflict': write(Path('shared/x.txt'),'version datos')
    if mode in ('ask_dependent','ask_all') and 'respuesta-backend' not in p:
        to = 'backend' if mode=='ask_dependent' else 'all'
        with open(field('OUTBOX'),'a') as f: f.write(json.dumps({'to':to,'type':'question','text':'nombre de tabla?'})+'\n')
        write(field('STATUS'),json.dumps({'state':'blocked','summary':'esperando','waiting_on':[]})); sys.exit(0)
    if mode=='ownership': write(Path('backend/illegal.txt'),'wrong owner')
    once=Path(sys.argv[0]).with_suffix('.once')
    if mode=='ownership_once' and not once.exists(): once.touch(); write(Path('backend/illegal.txt'),'wrong owner')
elif role=='integrador' and 'CONFLICTO DE MERGE' in p:
    write(Path('shared/x.txt'),'resuelto')
elif role=='backend':
    if mode=='conflict': write(Path('shared/x.txt'),'version backend')
    for mid in re.findall(r'\[(m\d+)\][^\n]*question[^\n]*SIN RESPONDER', p):
        with open(field('OUTBOX'),'a') as f: f.write(json.dumps({'type':'answer','re':mid,'to':'datos','text':'respuesta-backend'})+'\n')
    if not Path('db/schema.txt').exists() and mode!='conflict':
        write(field('STATUS'),json.dumps({'state':'working','summary':'solo conteste','waiting_on':[]})); sys.exit(0)
    assert mode=='conflict' or Path('db/schema.txt').exists(), 'DAG did not merge dependency'
    assert 'Contrato vigente' in p and 'contract' in p, 'el contrato no llegó en el prompt'
    write(Path('backend/result.txt'),'ok')
    if mode=='never_done':
        write(field('STATUS'),json.dumps({'state':'working','summary':'sigo puliendo','waiting_on':[]})); sys.exit(0)
elif role=='revisor':
    if mode=='review_fail': sys.exit(7)
    if mode=='changes': write(field('REVIEW_PATH'),'VERDICT: CHANGES\nfix please')
    else: write(field('REVIEW_PATH'),'VERDICT: APPROVE\nreviewed')
if os.environ.get('OPENAI_API_KEY'): sys.exit(8)
write(field('STATUS'),json.dumps({'state':'done','summary':'done '+role,'waiting_on':[]}))
'''

class SwarmTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); base=Path(self.tmp.name)
        self.root=base/'proyecto'; self.ws=base/'workspace'; self.root.mkdir(); self.ws.mkdir()
        shutil.copy(ROOT/'defaults/swarm.yaml', self.ws/'swarm.yaml'); shutil.copy(ROOT/'defaults/memory.md', self.ws/'memory.md')
        self.fake=base.parent / ('fake-'+base.name+'.py'); self.fake.write_text(FAKE)
        def setup(c):
            for name, cli in c['cli'].items():
                cli['cmd']=[sys.executable,str(self.fake)]; cli['subscription_confirmed']=True
            c['limits'].update(min_free_disk_mb=0, min_available_ram_mb=0)
            c['project']['test_command']='test -f db/schema.txt && test -f backend/result.txt'
        self.cfg(setup)
        self.git('init','-b','main'); self.git('config','user.name','test'); self.git('config','user.email','test@example.com')
        (self.root/'README.md').write_text('proyecto de prueba\n'); self.git('add','.'); self.git('commit','-m','initial')
    def tearDown(self):
        self.tmp.cleanup(); self.fake.unlink(missing_ok=True)
        for suf in ('.once','.quota'): self.fake.with_suffix(suf).unlink(missing_ok=True)
    def cfg(self, fn):
        f=self.ws/'swarm.yaml'; c=yaml.safe_load(f.read_text()); fn(c); f.write_text(yaml.safe_dump(c, allow_unicode=True, sort_keys=False))
    def normal(self): self.cfg(lambda c: c['project'].update(autonomia='normal'))
    def git(self,*args):
        return subprocess.run(['git',*args],cwd=self.root,text=True,capture_output=True,check=True).stdout.strip()
    def call(self,*args,mode='ok'):
        env={**os.environ,'FAKE_MODE':mode,'OPENAI_API_KEY':'fake-test-key','SWARM_WAIT_STEP_SEC':'0.2','SWARM_COOLDOWN_SEC':'1'}
        return subprocess.run([sys.executable,str(ROOT/'swarm.py'),'--project',str(self.root),'--workspace',str(self.ws),*args],cwd=self.root,env=env,text=True,capture_output=True)
    def state(self):
        obj=sw.Swarm(self.root, self.ws); obj.load(None); return obj
    def test_end_to_end_and_cleanup(self):
        p=self.call('run','test'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        obj=self.state(); self.assertEqual(obj.state['phase'],'done'); self.assertEqual(obj.state['tested_sha'],obj.state['reviewed_sha']); self.assertTrue((obj.rdir/'MEMORY-CANDIDATE.md').exists())
        self.assertEqual(self.call('cleanup').returncode,0); self.assertFalse(obj.wt('backend').exists()); self.assertTrue((obj.rdir/'REPORT.md').exists())
        self.assertEqual(self.git('branch','--list','swarm/*').split(), ['swarm/'+obj.state['id']+'/integrador'])
    def red(self): self.cfg(lambda c: c['project'].update(test_command='false', push=True))
    def test_red_tests_fail_report_alta(self):
        self.red(); p=self.call('run','test'); self.assertEqual(p.returncode,3,p.stdout+p.stderr); o=self.state()
        self.assertEqual(o.state['phase'],'failed'); self.assertTrue(o.state['final_push_tests']); self.assertIn('empujón final',p.stdout)
        self.assertTrue((o.rdir/'FALLO.md').exists()); self.assertFalse((o.rdir/'REPORT.md').exists())
        self.assertEqual(self.call('resume').returncode,1)  # un fallo no se retoma sin --retry-integration
    def test_red_tests_no_push_normal(self):
        self.normal(); self.red(); p=self.call('run','test'); self.assertEqual(p.returncode,2,p.stdout+p.stderr); o=self.state(); self.assertFalse(o.state['tests_ok']); self.assertEqual(o.state['phase'],'integrate'); self.assertFalse((o.rdir/'REPORT.md').exists())
    def test_review_failure_cannot_reuse(self):
        p=self.call('run','test',mode='review_fail'); self.assertEqual(p.returncode,2,p.stdout+p.stderr); o=self.state(); (o.rdir/'REVIEW.md').write_text('VERDICT: APPROVE'); o.board('revisor','REVIEW.md').write_text('VERDICT: APPROVE')
        p=self.call('resume',mode='review_fail'); self.assertEqual(p.returncode,2,p.stdout+p.stderr); self.assertIsNone(self.state().state['verdict']); self.assertFalse((o.rdir/'REPORT.md').exists())
    def test_ownership_rollback(self):
        p=self.call('run','test',mode='ownership'); self.assertEqual(p.returncode,2,p.stdout+p.stderr); o=self.state(); self.assertFalse((o.wt('datos')/'backend/illegal.txt').exists()); self.assertEqual(o.state['phase'],'work')
    def test_human_requires_new_answer(self):
        p=self.call('run','test',mode='human'); self.assertEqual(p.returncode,2,p.stdout+p.stderr); o=self.state(); self.assertTrue((o.rdir/'HUMAN.md').exists()); self.assertNotEqual(self.call('resume',mode='human').returncode,0); (o.rdir/'HUMAN-ANSWER.md').write_text('A'); p=self.call('resume',mode='human'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
    def test_provider_quota_fallback(self):
        self.cfg(lambda c: [cli['cmd'].append(name) for name, cli in c['cli'].items()])
        p=self.call('run','test',mode='quota'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        o=self.state(); self.assertIn('claude',o.quota()); self.assertEqual(o.state['calls_log'][0]['rc'],9)
        self.assertEqual(o.state['calls_log'][1]['cli'],'codex')
    def test_budget_not_implicitly_extended(self):
        self.cfg(lambda c: c['limits'].update(max_agent_calls=1))
        p=self.call('run','test'); self.assertEqual(p.returncode,2,p.stdout+p.stderr)
        p=self.call('resume'); self.assertEqual(p.returncode,2,p.stdout+p.stderr); self.assertEqual(self.state().state['calls'],1)
        p=self.call('resume','--extra-calls','10'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
    def test_dag_validation(self):
        p={'done_criteria':['ok'],'tasks':[{'id':'a','role':'datos','depends_on':['b']},{'id':'b','role':'backend','depends_on':['a']}]}
        with self.assertRaises(ValueError): sw.validate_plan(p,['datos','backend'])
    def test_project_lock(self):
        with sw.project_lock(self.ws):
            p=self.call('run','test'); self.assertNotEqual(p.returncode,0); self.assertIn('operación activa',p.stderr)
    def test_review_changes_no_delivery(self):
        p=self.call('run','test',mode='changes'); self.assertEqual(p.returncode,3,p.stdout+p.stderr); o=self.state()
        self.assertTrue(o.state['final_push_review']); self.assertFalse((o.rdir/'REPORT.md').exists()); self.assertTrue((o.rdir/'FALLO.md').exists())
    def test_review_changes_normal_pauses(self):
        self.normal(); p=self.call('run','test',mode='changes'); self.assertEqual(p.returncode,2,p.stdout+p.stderr); self.assertFalse((self.state().rdir/'REPORT.md').exists())
    def test_quota_wait_instead_of_pause(self):
        self.cfg(lambda c: c['roles']['arquitecto'].update(ladder=['claude:opus']))
        p=self.call('run','test',mode='quota_once'); self.assertEqual(p.returncode,0,p.stdout+p.stderr); self.assertIn('esperando',p.stdout)
    def test_quota_normal_pauses(self):
        self.normal(); self.cfg(lambda c: c['roles']['arquitecto'].update(ladder=['claude:opus']))
        p=self.call('run','test',mode='quota_once'); self.assertEqual(p.returncode,2,p.stdout+p.stderr)
    def test_rounds_exhausted_architect_decides(self):
        self.cfg(lambda c: c['limits'].update(max_work_rounds=2))
        p=self.call('run','test',mode='never_done'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        o=self.state(); self.assertIn('backend',o.state['forced']); self.assertGreaterEqual(o.state['forced_closures'],1); self.assertTrue((o.rdir/'REPORT.md').exists())
    def test_rounds_exhausted_normal_pauses(self):
        self.normal(); self.cfg(lambda c: c['limits'].update(max_work_rounds=2))
        p=self.call('run','test',mode='never_done'); self.assertEqual(p.returncode,2,p.stdout+p.stderr)
    def test_conflict_resolved_by_integrator(self):
        self.cfg(lambda c: [c['roles'][r]['owns'].append('shared/**') for r in ('datos','backend')])
        p=self.call('run','test',mode='conflict'); self.assertEqual(p.returncode,0,p.stdout+p.stderr); self.assertIn('conflicto',p.stdout)
        o=self.state(); self.assertEqual(self.git('show',o.state['reviewed_sha']+':shared/x.txt'),'resuelto')
    def test_if_interrupted_only_recoverable(self):
        p=self.call('run','test',mode='human'); self.assertEqual(p.returncode,2)
        p=self.call('resume','--if-interrupted',mode='human'); self.assertEqual(p.returncode,0); self.assertIn('nada que retomar',p.stdout)
        o=self.state(); (o.rdir/'HUMAN.md').unlink(); o.state.pop('paused_reason'); o.state.pop('pause_kind'); o.save()  # simula un reinicio a media corrida
        p=self.call('resume','--if-interrupted'); self.assertEqual(p.returncode,0,p.stdout+p.stderr); self.assertEqual(self.state().state['phase'],'done')

    def test_dependent_can_answer_dependency(self):
        p=self.call('run','test',mode='ask_dependent'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
    def test_question_to_all_does_not_hang(self):
        p=self.call('run','test',mode='ask_all'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)

    def test_strike_recovers(self):
        p=self.call('run','test',mode='ownership_once'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        o=self.state(); self.assertTrue(any('se revirtió' in m['text'] for m in o.state['messages']))
        self.assertFalse((o.wt('integrador')/'backend/illegal.txt').exists())
    def test_heal_interrupted_turn(self):
        p=self.call('run','test',mode='ownership'); self.assertEqual(p.returncode,2,p.stdout+p.stderr)
        o=self.state(); (o.wt('datos')/'leftover.tmp').write_text('turno interrumpido')
        p=self.call('resume'); self.assertEqual(p.returncode,0,p.stdout+p.stderr); self.assertIn('descartados',p.stdout)
    def test_quota_cooldown_expires(self):
        o=sw.Swarm(self.root, self.ws)
        with o.connect() as db: db.execute("INSERT OR REPLACE INTO quota VALUES ('claude','2000-01-01T00:00:00')")
        self.assertNotIn('claude',o.quota()); o.mark_quota('codex'); self.assertIn('codex',o.quota())

    def test_project_stays_clean(self):
        head=self.git('rev-parse','HEAD')
        p=self.call('run','test'); self.assertEqual(p.returncode,0,p.stdout+p.stderr); o=self.state()
        self.assertEqual(self.git('status','--porcelain','--ignored'),'')          # nada nuevo en la carpeta del proyecto
        self.assertEqual(self.git('rev-parse','HEAD'),head); self.assertFalse((self.root/'.swarm').exists())
        delivered=self.git('ls-tree','-r','--name-only',o.state['reviewed_sha']).splitlines()
        self.assertEqual(sorted(delivered),['README.md','backend/result.txt','db/schema.txt'])   # solo código
        self.assertTrue((o.contract_dir/'CONTRACT.md').is_file()); self.assertTrue(o.contract_dir.is_relative_to(self.ws))
        self.assertTrue(o.wt('backend').is_relative_to(self.ws))
    def test_separation_rejected(self):
        p=subprocess.run([sys.executable,str(ROOT/'swarm.py'),'--project',str(self.root),'--workspace',str(self.root/'ws'),'init'],text=True,capture_output=True)
        self.assertNotEqual(p.returncode,0); self.assertIn('Separación inválida',p.stderr+p.stdout)
    def test_init_creates_workspace_only(self):
        ws2=self.ws.parent/'otro-ws'; head=self.git('rev-parse','HEAD')
        p=subprocess.run([sys.executable,str(ROOT/'swarm.py'),'--project',str(self.root),'--workspace',str(ws2),'init','--allow-api-keys'],text=True,capture_output=True)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr); self.assertTrue((ws2/'swarm.yaml').is_file())
        self.assertEqual(self.git('status','--porcelain','--ignored'),''); self.assertEqual(self.git('rev-parse','HEAD'),head)

    def test_partial_yaml_merges_defaults(self):
        (self.ws/'swarm.yaml').write_text(yaml.safe_dump({'project':{'test_command':'true'},'cli':yaml.safe_load((self.ws/'swarm.yaml').read_text())['cli'],
            'roles':{k:v for k,v in yaml.safe_load((self.ws/'swarm.yaml').read_text())['roles'].items() if k in ('arquitecto','integrador','revisor','datos')},
            'limits':{'min_free_disk_mb':0,'min_available_ram_mb':0}}))
        o=sw.Swarm(self.root, self.ws)
        self.assertEqual(o.project['base_branch'],'main'); self.assertEqual(o.num('quota','cooldown_min',0),300)  # de la plantilla
        self.assertEqual(o.specialists(),['datos'])                                                          # roles reemplazados completos
        self.assertEqual(o.limits['max_agent_calls'],60)
    def test_config_values_used(self):
        def c(cfg):
            cfg['ports']={'base':5000,'step':10}; cfg['security']['protected_names']=['.env','secreto.txt']
            cfg['quota']['patterns']=['cuota agotada']
        self.cfg(c); o=sw.Swarm(self.root, self.ws)
        self.assertTrue(o.protected('db/secreto.txt')); self.assertFalse(o.protected('db/schema.txt'))
        self.assertTrue(o.rate_re.search('Error: CUOTA AGOTADA')); self.assertFalse(o.rate_re.search('rate limit'))
        o.state={'task':'t','phase':'work','plan':{},'messages':[],'msg_seq':0,'active':[]}; o.rdir=self.ws/'runs'/'x'
        for r in o.roles: (o.rdir/'board'/r).mkdir(parents=True, exist_ok=True)
        self.assertIn('PUERTO asignado: 5050', o.prompt('datos'))   # datos es el 6º rol → 5000 + 5*10
    def test_cli_merges_per_provider(self):
        full=yaml.safe_load((self.ws/'swarm.yaml').read_text())
        (self.ws/'swarm.yaml').write_text(yaml.safe_dump({'cli':{'agy':{'subscription_confirmed':False}},'roles':full['roles'],'project':full['project'],'limits':full['limits']}))
        o=sw.Swarm(self.root, self.ws)
        self.assertEqual(o.cfg['cli']['agy']['cmd'][0],'agy'); self.assertFalse(o.cfg['cli']['agy']['subscription_confirmed'])
        self.assertIn('claude',o.cfg['cli'])
    def test_custom_prompt_dir(self):
        (self.ws/'mis-prompts').mkdir(); (self.ws/'mis-prompts'/'specialist.md').write_text('PROMPT PROPIO {ROLE}')
        self.cfg(lambda c: c['prompts'].update(dir='mis-prompts')); o=sw.Swarm(self.root, self.ws)
        self.assertEqual(o.prompt_path('specialist.md'), self.ws/'mis-prompts'/'specialist.md'); self.assertEqual(o.prompt_path('protocol.md').parent, ROOT/'prompts')
    @unittest.skipIf(sys.version_info < (3, 11), 'migrar desde TOML requiere tomllib (3.11+)')
    def test_config_get_and_migrate(self):
        p=subprocess.run([sys.executable,str(ROOT/'swarm.py'),'--workspace',str(self.ws),'config-get','sandbox.cpus'],text=True,capture_output=True)
        self.assertEqual(p.stdout.strip(),'2',p.stderr)
        old=self.ws.parent/'ws-toml'; old.mkdir()
        (old/'swarm.toml').write_text('[project]\ntest_command = "pytest"\n[limits]\nmax_agent_calls = 9\nquota_cooldown_min = 60\n[cli.claude]\ncmd=["claude"]\n[roles.arquitecto]\nkind="architect"\nladder=["claude:opus"]\nowns=[]\n')
        sw.migrate_toml(old); c=yaml.safe_load((old/'swarm.yaml').read_text())
        self.assertEqual(c['quota']['cooldown_min'],60); self.assertEqual(c['limits']['max_agent_calls'],9); self.assertTrue((old/'swarm.toml.migrado').exists())

if __name__=='__main__': unittest.main()
