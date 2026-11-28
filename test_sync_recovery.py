import hashlib,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from bridge_client import Client
from cloud import CloudError,file_digest
from automation import PathsChanged,snapshot_from_inspection
from scheduler import Scheduler
import test_automation

class TransferStagingTest(unittest.TestCase):
 def test_shared_tmp_cleanup_cannot_remove_inflight_upload_metadata(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);shared=root/'shared';shared.mkdir();home=root/'home';home.mkdir()
   key=root/'key';key.write_text('test identity');source=root/'source';source.write_text('keep this content')
   binary=root/'sftp';binary.write_text('''#!/usr/bin/python3
import os,sys,shlex,shutil
from pathlib import Path
commands=Path(sys.argv[sys.argv.index('-b')+1]).read_text().splitlines()
for child in Path(os.environ['CLEAN_TEMP']).iterdir():
 if child.is_dir():shutil.rmtree(child)
for command in commands:
 parts=shlex.split(command)
 if parts[0]=='put':Path(parts[1]).read_bytes()
''');binary.chmod(0o700)
   with patch('pathlib.Path.home',return_value=home),patch('tempfile.tempdir',str(shared)),patch.dict(os.environ,{'PATH':str(root)+':'+os.environ['PATH'],'CLEAN_TEMP':str(shared)}):
    client=Client('example.invalid','test',key);manifest=client.send('laptop','phone',source)
    self.assertEqual(manifest['sha256'],hashlib.sha256(source.read_bytes()).hexdigest())
    self.assertEqual(list(client.temporary_root.iterdir()),[])

class SyncRecoveryTest(unittest.TestCase):
 setUp=test_automation.DirectCycleTest.setUp
 tearDown=test_automation.DirectCycleTest.tearDown
 def test_changed_file_retries_latest_contents(self):
  phone=self.agents[1];target=phone.root/'existing.txt';target.write_text('first');calls=[]
  def changing(path,before):
   calls.append(path)
   if len(calls)==1:target.write_text('latest complete version')
   return file_digest(path,before)
  with patch('device_agent.file_digest',side_effect=changing):result=phone.inspect_paths(['existing.txt'])
  self.assertEqual(len(calls),2);self.assertNotIn('unstable_paths',result)
  self.assertEqual(result['entries'][0]['sha256'],hashlib.sha256(target.read_bytes()).hexdigest())
 def test_busy_file_is_not_a_deletion_and_other_paths_run(self):
  self.coordinator.baseline();phone=self.agents[1];(phone.root/'busy.txt').write_text('changing')
  with patch('device_agent.file_digest',side_effect=CloudError('source changed while hashing: busy.txt')):result=phone.inspect_paths(['busy.txt'])
  self.assertEqual(result['unstable_paths'],['busy.txt'])
  with self.assertRaises(PathsChanged):snapshot_from_inspection(json.loads(self.coordinator.baseline_path.read_bytes()),'phone',result,['busy.txt'])
  scheduler=Scheduler(self.coordinator.transport,self.base/'coordinator',['downloads'])
  try:
   scheduler.schedule_paths('downloads',['busy.txt','existing.txt'],0);scheduler.delay_paths('downloads',['busy.txt'],5)
   self.assertEqual(scheduler.next_paths('downloads'),['existing.txt'])
   self.assertEqual(scheduler.cycle('downloads',['existing.txt'])['status'],'converged')
   self.assertTrue((phone.root/'busy.txt').exists())
  finally:scheduler.close()
 def test_disappearance_is_reinspected_as_missing(self):
  phone=self.agents[1];target=phone.root/'existing.txt'
  def vanished(path,before):
   target.unlink();return file_digest(path,before)
  with patch('device_agent.file_digest',side_effect=vanished):result=phone.inspect_paths(['existing.txt'])
  self.assertEqual(result['entries'],[]);self.assertNotIn('unstable_paths',result)
 def test_permission_error_is_not_a_deletion(self):
  phone=self.agents[1];error=CloudError('cannot hash path: permission denied');error.__cause__=PermissionError('denied')
  with patch('device_agent.file_digest',side_effect=error),self.assertRaises(CloudError):phone.inspect_paths(['existing.txt'])
  self.assertTrue((phone.root/'existing.txt').exists())
 def test_authorized_deletion_preserves_both_trash_copies(self):
  self.coordinator.baseline();(self.agents[0].root/'existing.txt').unlink()
  scheduler=Scheduler(self.coordinator.transport,self.base/'coordinator',['downloads'],auto_approve_deletions=['downloads'])
  try:
   self.assertEqual(scheduler.cycle('downloads',['existing.txt'])['deletion_policy'],'user-authorized')
   self.assertEqual(scheduler.cycle('downloads',['existing.txt'])['status'],'converged')
   for agent in self.agents:
    self.assertFalse((agent.root/'existing.txt').exists())
    payloads=[p for p in (agent.root.parent/'trash').rglob('existing.txt') if p.is_file()]
    self.assertTrue(payloads);self.assertTrue(any(p.read_text()=='same' for p in payloads))
  finally:scheduler.close()

class DirectorySchedulingTest(unittest.TestCase):
 def test_parent_waits_for_descendants_despite_event_type_or_delay(self):
  with tempfile.TemporaryDirectory() as tmp:
   scheduler=Scheduler(None,Path(tmp),['documents'])
   try:
    scheduler.schedule_paths('documents',[{'path':'tree','action':'delete'}, {'path':'tree/cache','action':'upsert'}, {'path':'tree/cache/item','action':'upsert'}, {'path':'other','action':'upsert'}],0)
    scheduler.delay_paths('documents',['tree/cache/item'],60)
    self.assertEqual(scheduler.next_paths('documents'),['other'])
    scheduler.complete_paths('documents',['other'])
    self.assertEqual(scheduler.next_paths('documents',now=10**12),['tree/cache/item'])
    scheduler.complete_paths('documents',['tree/cache/item'])
    self.assertEqual(scheduler.next_paths('documents'),['tree/cache'])
    scheduler.complete_paths('documents',['tree/cache'])
    self.assertEqual(scheduler.next_paths('documents'),['tree'])
   finally:scheduler.close()

class NestedDeletionTest(unittest.TestCase):
 setUp=test_automation.DirectCycleTest.setUp
 tearDown=test_automation.DirectCycleTest.tearDown
 def test_mixed_events_remove_children_before_parent_with_trash(self):
  import shutil
  for agent in self.agents:
   (agent.root/'tree/cache').mkdir(parents=True)
   (agent.root/'tree/cache/item').write_text('retain me')
  self.coordinator.baseline()
  shutil.rmtree(self.agents[0].root/'tree')
  scheduler=Scheduler(self.coordinator.transport,self.base/'coordinator',['downloads'],auto_approve_deletions=['downloads'])
  try:
   scheduler.schedule_paths('downloads',[{'path':'tree','action':'delete'}, {'path':'tree/cache','action':'upsert'}, {'path':'tree/cache/item','action':'upsert'}],0)
   for expected in ['tree/cache/item','tree/cache','tree']:
    paths=scheduler.next_paths('downloads');self.assertEqual(paths,[expected])
    result=scheduler.cycle('downloads',paths)
    if result['status']=='partial':result=scheduler.cycle('downloads',paths)
    self.assertEqual(result['status'],'converged')
    scheduler.complete_paths('downloads',paths)
   for agent in self.agents:
    self.assertFalse((agent.root/'tree').exists())
    self.assertTrue(any(p.read_text()=='retain me' for p in (agent.root.parent/'trash').rglob('item') if p.is_file()))
  finally:scheduler.close()
