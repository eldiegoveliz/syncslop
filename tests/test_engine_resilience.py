import datetime,json,shutil,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from automation import AutomationError,DirectoryRecovery
from scheduler import Scheduler
from sync_status import sync_status
from tests import test_automation
class RecoveryTest(unittest.TestCase):
 setUp=test_automation.DirectCycleTest.setUp
 tearDown=test_automation.DirectCycleTest.tearDown
 def test_directory_discovers_unqueued_children_and_recovers(self):
  for a in self.agents:
   (a.root/'tree/cache').mkdir(parents=True)
   (a.root/'tree/cache/item').write_text('keep in trash')
  self.coordinator.baseline();shutil.rmtree(self.agents[0].root/'tree')
  s=Scheduler(self.coordinator.transport,self.base/'coordinator',['downloads'],auto_approve_deletions=['downloads'])
  try:
   s.schedule_paths('downloads',['tree'],0);failures=0
   for _ in range(20):
    paths=s.next_paths('downloads',now=time.time()+10000)
    if not paths:break
    try:r=s.cycle('downloads',paths)
    except DirectoryRecovery as e:
     failures+=1;s.recover_failure('downloads',paths,e);continue
    if r['status']=='converged':s.complete_paths('downloads',paths)
   self.assertEqual(failures,2);self.assertEqual(s.next_paths('downloads',now=time.time()+10000),[])
   for a in self.agents:
    self.assertFalse((a.root/'tree').exists())
    self.assertTrue(any(p.read_text()=='keep in trash' for p in (a.root.parent/'trash').rglob('item') if p.is_file()))
  finally:s.close()
class RetryTest(unittest.TestCase):
 def test_failed_batch_isolated_and_survives_restart(self):
  with tempfile.TemporaryDirectory() as tmp:
   s=Scheduler(None,Path(tmp),['documents']);s.schedule_paths('documents',['bad','good','other'],0)
   s.recover_failure('documents',['bad','good'],AutomationError('Permission denied: private filename'))
   self.assertEqual(s.next_paths('documents'),['other']);s.complete_paths('documents',['other']);s.close()
   s=Scheduler(None,Path(tmp),['documents'])
   try:
    first=s.next_paths('documents',now=time.time()+10000);self.assertEqual(len(first),1);s.complete_paths('documents',first)
    self.assertEqual(len(s.next_paths('documents',now=time.time()+10000)),1)
    self.assertEqual(s.db.execute('select count(*) from path_failures').fetchone()[0],1)
   finally:s.close()
class StatusTest(unittest.TestCase):
 def test_honest_status_and_private_errors(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);s=Scheduler(None,root,['documents']);now=time.time()
   snapshot={'sampled_at':datetime.datetime.fromtimestamp(now,datetime.timezone.utc).isoformat(),'management':{'devices':{n:{'stale':False,'report':{'running':True,'error':''}} for n in ('phone','laptop')}},'collections':[{'name':'documents','pending':{},'hold':None}],'services':[{'name':n,'state':'active'} for n in ('bridge-scheduler','bridge-queue')]}
   try:
    self.assertEqual(sync_status(root,root,snapshot)['state'],'unknown');s.progress('documents','syncing',success=True)
    self.assertEqual(sync_status(root,root,snapshot)['state'],'up_to_date');s.schedule_paths('documents',['private filename'],0)
    self.assertEqual(sync_status(root,root,snapshot)['state'],'syncing');s.recover_failure('documents',['private filename'],AutomationError('Permission denied: private filename'))
    r=sync_status(root,root,snapshot);self.assertEqual(r['state'],'attention');self.assertNotIn('private filename',json.dumps(r))
    snapshot['management']['devices']['phone']['stale']=True
    self.assertEqual(sync_status(root,root,snapshot)['state'],'waiting');self.assertEqual(sync_status(root,root,snapshot,now=now+60)['state'],'unknown')
    snapshot['queue']={'worker_activity':{'agent-phone':now-20}}
    self.assertTrue(sync_status(root,root,snapshot,now=now)['devices']['phone']['online'])
    snapshot['queue']['worker_activity']['agent-phone']=now-181
    self.assertFalse(sync_status(root,root,snapshot,now=now)['devices']['phone']['online'])
    snapshot['sync_status_clients']={'phone':now-30}
    r=sync_status(root,root,snapshot,now=now)
    self.assertEqual(r['devices']['phone'],{'online':True,'app_recent':True,'worker_recent':False})
    self.assertEqual(r['state'],'attention')  # The permission failure, not the idle worker.
    s.complete_paths('documents',['private filename'])
    r=sync_status(root,root,snapshot,now=now)
    self.assertEqual((r['state'],r['title']),('up_to_date','Devices connected and in sync'))
    snapshot['queue']['worker_activity']['agent-phone']=now-86401
    r=sync_status(root,root,snapshot,now=now)
    self.assertEqual((r['state'],r['title']),('waiting','Devices connected'))
    snapshot['sync_status_clients']['phone']=now-121
    self.assertEqual(sync_status(root,root,snapshot,now=now)['state'],'waiting')
   finally:s.close()

class StatusHttpTest(unittest.TestCase):
 def test_status_requires_device_token_and_bound_address(self):
  import http.client,threading,os
  from http.server import ThreadingHTTPServer
  from monitor import Monitor,handler_for
  from queue_worker import Queue
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);q=Queue(root/'queue',shared_gid=os.getgid());q.init()
   s=Scheduler(None,root/'work',['documents']);s.close()
   m=Monitor(q.root,root/'work');m.devices.addresses['phone']='127.0.0.1'
   pairing=m.devices.issue('phone');token=m.devices.redeem(pairing['code'],'127.0.0.1')['token']
   server=ThreadingHTTPServer(('127.0.0.1',0),handler_for(m,b'page','monitor.test'))
   thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
   try:
    for auth,body,success in [(None,{},False),('Bearer bad',{},False),('Bearer '+token,{},True),('Bearer '+token,{'extra':True},False)]:
     c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
     h={'Host':'monitor.test','Content-Type':'application/json'}
     if auth:h['Authorization']=auth
     c.request('POST','/api/sync-status',json.dumps(body),h);r=c.getresponse();b=r.read()
     self.assertEqual(r.status==200,success)
     if success:self.assertEqual(json.loads(b)['state'],'unknown')
     c.close()
    m.devices.addresses['phone']='10.0.0.2'
    c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
    c.request('POST','/api/sync-status','{}',{'Host':'monitor.test','Content-Type':'application/json','Authorization':'Bearer '+token})
    r=c.getresponse();r.read();self.assertNotEqual(r.status,200);c.close()
   finally:server.shutdown();server.server_close();thread.join()

class BatchProgressTest(unittest.TestCase):
 setUp=test_automation.DirectCycleTest.setUp
 tearDown=test_automation.DirectCycleTest.tearDown
 def test_authorized_deletion_finishes_and_preserves_both_trash_copies(self):
  self.coordinator.baseline()
  (self.agents[0].root / 'existing.txt').unlink()
  scheduler = Scheduler(
   self.coordinator.transport, self.base / 'coordinator', ['downloads'],
   auto_approve_deletions=['downloads'],
  )
  try:
   scheduler.schedule_paths('downloads', ['existing.txt', 'unrelated'], 0)
   report = scheduler.cycle('downloads', ['existing.txt'])
   self.assertEqual(report['status'], 'converged')
   self.assertEqual(report['deletion_policy'], 'user-authorized')
   self.assertFalse(self.coordinator.pending_delete.exists())
   self.assertEqual(scheduler.cycle('downloads', ['existing.txt'])['status'], 'converged')
   for agent in self.agents:
    self.assertFalse((agent.root / 'existing.txt').exists())
    copies = (agent.root.parent / 'trash').rglob('existing.txt')
    self.assertTrue(any(path.is_file() and path.read_text() == 'same' for path in copies))
  finally:
   scheduler.close()
 def test_unchanged_batch_uses_inspection_without_transfer_or_apply(self):
  from unittest.mock import patch
  self.coordinator.baseline()
  with patch.object(self.coordinator,'request_both',wraps=self.coordinator.request_both) as request:
   report=self.coordinator.cycle(execute=True,confirm='downloads',paths=['existing.txt'])
  self.assertEqual(report['status'],'converged')
  self.assertEqual([x.args[0] for x in request.call_args_list],['inspect-paths'])
 def test_both_missing_advances_baseline_without_remote_apply(self):
  self.coordinator.baseline()
  for a in self.agents:(a.root/'existing.txt').unlink()
  report=self.coordinator.cycle(execute=True,confirm='downloads',paths=['existing.txt'])
  self.assertEqual(report['status'],'converged')
  self.assertEqual(json.loads(self.coordinator.baseline_path.read_bytes())['entries'],[])

class FailureClassificationTest(unittest.TestCase):
 def test_status_keeps_laptop_transfer_failure_visible_until_verification(self):
  with tempfile.TemporaryDirectory() as temporary:
   root = Path(temporary)
   scheduler = Scheduler(None, root, ['documents'])
   now = time.time()
   snapshot = {
    'sampled_at': datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat(),
    'management': {'devices': {
     device: {'stale': False, 'report': {'running': True}}
     for device in ('phone', 'laptop')
    }},
    'collections': [{'name': 'documents'}],
    'services': [{'name': name, 'state': 'active'}
                 for name in ('syncslop-scheduler', 'syncslop-queue')],
   }
   def assert_waiting_during_retry(*_):
    status = sync_status(root, root, snapshot, now=now)
    self.assertEqual(status['state'], 'attention')
    self.assertIn('laptop', status['detail'])
    self.assertEqual(status['retrying_paths'], 0)
    return {'status': 'converged'}
   try:
    with patch('scheduler.time.time', return_value=now - 1000):
     scheduler.progress('documents', 'syncing', success=True)
    scheduler.schedule_paths('documents', ['file'], 0)
    with patch('scheduler.time.time', return_value=now - 1000):
     scheduler.recover_failure('documents', ['file'],
                              AutomationError('timed out waiting for laptop send-plan'))
    with patch.object(scheduler, '_cycle', side_effect=assert_waiting_during_retry):
     scheduler.cycle('documents', ['file'])
    scheduler.complete_paths('documents', ['file'])
    self.assertEqual(sync_status(root, root, snapshot, now=now)['state'], 'up_to_date')
   finally:
    scheduler.close()

 def test_connection_failure_does_not_turn_a_batch_into_bad_files(self):
  with tempfile.TemporaryDirectory() as tmp:
   s=Scheduler(None,Path(tmp),['documents'])
   try:
    s.schedule_paths('documents',['a','b','c'],0)
    s.recover_failure('documents',['a','b'],AutomationError('timed out waiting for laptop inspect-paths'))
    self.assertEqual(s.next_paths('documents'),['c'])
    self.assertEqual(s.db.execute('select count(*) from path_failures').fetchone()[0],0)
    s.failed_paths('documents',['a','b'],'connection');s.connection_recovered('documents')
    self.assertEqual(s.db.execute('select count(*) from path_failures').fetchone()[0],0)
    self.assertEqual(set(s.next_paths('documents')),{'a','b','c'})
   finally:s.close()
 def test_changed_destination_isolates_only_the_named_path(self):
  with tempfile.TemporaryDirectory() as tmp:
   s=Scheduler(None,Path(tmp),['documents'])
   try:
    s.schedule_paths('documents',['a','b','c'],0)
    s.recover_failure('documents',['a','b'],AutomationError('phone apply-plan failed: destination changed since scan: a'))
    self.assertEqual(set(s.next_paths('documents')),{'b','c'})
    self.assertEqual(s.db.execute('select path,kind from path_failures').fetchall(),[('a','changing')])
   finally:s.close()

class ParentInspectionTest(unittest.TestCase):
 setUp=test_automation.DirectCycleTest.setUp
 tearDown=test_automation.DirectCycleTest.tearDown
 def test_new_child_without_directory_event_plans_and_verifies_parent(self):
  self.coordinator.baseline()
  (self.agents[0].root/'new/nested').mkdir(parents=True)
  (self.agents[0].root/'new/nested/file').write_text('copy with explicit parents')
  r=self.coordinator.cycle(execute=True,confirm='downloads',paths=['new/nested/file'])
  self.assertEqual(r['status'],'converged');self.assertEqual(r['summary']['mkdir'],2)
  self.assertEqual((self.agents[1].root/'new/nested/file').read_text(),'copy with explicit parents')
 def test_ancestor_inspection_stays_in_bounded_worker_requests(self):
  from unittest.mock import patch
  self.coordinator.baseline()
  paths=['new/file%03d'%n for n in range(200)]
  with patch.object(self.coordinator,'request_both',wraps=self.coordinator.request_both) as request:
   self.coordinator.scan_both(paths,json.loads(self.coordinator.baseline_path.read_bytes()))
  batches=[c.args[1]['paths'] for c in request.call_args_list]
  # Released workers refuse more than 200 paths in one request.
  self.assertLessEqual(max(map(len,batches)),200)
  self.assertCountEqual([path for batch in batches for path in batch],['new',*paths])
