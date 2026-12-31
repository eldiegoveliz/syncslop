import hashlib,json,os,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from tests.released_worker import bridge_client, device_agent
from automation import AutomationError,PathsChanged,snapshot_from_inspection
CloudError, file_digest = device_agent.CloudError, device_agent.file_digest
Client, ClientError, MultiAgent = bridge_client.Client, bridge_client.ClientError, device_agent.MultiAgent
from scheduler import Scheduler
from tests import test_automation

class IncomingWriteWatchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        network = test_automation.MemoryNetwork()
        self.agents = {}
        self.config = {}
        for device, peer in (("laptop", "phone"), ("phone", "laptop")):
            root = base / device / "documents"
            root.mkdir(parents=True)
            self.config[device] = {"device": device, "peer": peer, "collections": {
                "documents": {"root": root, "quarantine": None, "mode": "direct", "exclude": []},
            }}
            agent = MultiAgent(
                self.config[device],
                base / device / "work", test_automation.MemoryClient(network),
                allow_apply=True,
            )
            self.addCleanup(agent.close)
            self.agents[device] = agent
        transport = test_automation.PumpingTransport(network, self.agents.values())
        self.coordinator = test_automation.Coordinator(
            transport, base / "coordinator", "documents", timeout=5,
        )
        self.coordinator.baseline()
        self.scheduler = Scheduler(
            transport, self.coordinator.work, ["documents"], timeout=5,
            auto_approve_deletions=["documents"],
        )
        self.addCleanup(self.scheduler.close)
        self.laptop = self.agents["laptop"].handlers["documents"].root
        self.phone = self.agents["phone"]
        self.phone_root = self.phone.handlers["documents"].root

    def test_synced_put_mkdir_and_delete_do_not_echo(self):
        for agent in self.agents.values():
            scan = patch.object(
                agent.handlers["documents"], "scan",
                side_effect=AssertionError("incremental sync attempted a full scan"),
            )
            self.addCleanup(scan.stop)
            scan.start()
        (self.laptop / "folder").mkdir()
        self.agents["laptop"].publish_changes()
        self.assertEqual(self.scheduler.receive_events(), {"documents"})
        paths = self.scheduler.next_paths("documents")
        self.assertEqual(paths, ["folder"])
        self.assertEqual(self.scheduler.cycle("documents", paths)["status"], "converged")
        self.scheduler.complete_paths("documents", paths)

        (self.laptop / "folder/incoming.txt").write_text("synced")
        (self.phone_root / "local.txt").write_text("independent edit")

        self.agents["laptop"].publish_changes()
        self.assertEqual(self.scheduler.receive_events(), {"documents"})
        paths = self.scheduler.next_paths("documents")
        self.assertEqual(paths, ["folder/incoming.txt"])
        report = self.scheduler.cycle("documents", paths)
        self.assertEqual(report["status"], "converged")
        self.scheduler.complete_paths("documents", paths)
        self.assertEqual((self.phone_root / "folder/incoming.txt").read_text(), "synced")

        self.phone.recover_changes()
        [notice] = self.phone.publish_changes()
        self.assertEqual(notice["changes"], [{"path": "local.txt", "action": "upsert"}])
        self.assertEqual(self.scheduler.receive_events(), {"documents"})
        self.assertEqual(self.scheduler.next_paths("documents"), ["local.txt"])

        (self.laptop / "folder/incoming.txt").unlink()
        (self.laptop / "folder").rmdir()
        for paths in (["folder/incoming.txt"], ["folder"]):
            self.assertEqual(self.scheduler.cycle("documents", paths)["status"], "converged")
        self.assertFalse((self.phone_root / "folder").exists())
        self.phone.recover_changes()
        self.assertEqual(self.phone.publish_changes(), [])

    def test_edit_on_same_path_after_apply_is_still_published(self):
        (self.laptop / "incoming.txt").write_text("synced")
        collect = self.phone.collect_changes

        def edit_before_collect(*args, **kwargs):
            if kwargs.get("applied_changes"):
                (self.phone_root / "incoming.txt").write_text("edited")
            return collect(*args, **kwargs)

        with patch.object(self.phone, "collect_changes", side_effect=edit_before_collect):
            with self.assertRaisesRegex(AutomationError, "post-apply device snapshots"):
                self.coordinator.cycle(True, "documents", ["incoming.txt"])
        [notice] = self.phone.publish_changes()
        self.assertEqual(notice["changes"], [{"path": "incoming.txt", "action": "upsert"}])
        self.assertEqual((self.phone_root / "incoming.txt").read_text(), "edited")

    def test_same_path_recreated_after_synced_delete_is_reported(self):
        source = self.laptop / "restored.txt"
        destination = self.phone_root / "restored.txt"
        source.write_text("original")
        self.assertEqual(self.scheduler.cycle("documents", ["restored.txt"])["status"], "converged")
        source.unlink()
        collect = self.phone.collect_changes

        def recreate_before_collect(*args, **kwargs):
            if kwargs.get("applied_changes"):
                destination.write_text("recreated locally")
            return collect(*args, **kwargs)

        with patch.object(self.phone, "collect_changes", side_effect=recreate_before_collect):
            with self.assertRaisesRegex(AutomationError, "post-apply device snapshots"):
                self.scheduler.cycle("documents", ["restored.txt"])
        [notice] = self.phone.publish_changes()
        self.assertEqual(notice["changes"], [{"path": "restored.txt", "action": "upsert"}])
        self.assertEqual(destination.read_text(), "recreated locally")

    def test_database_write_failure_retries_already_read_watcher_events(self):
        self.phone.agent_db.execute(
            """CREATE TEMP TRIGGER reject_notice BEFORE INSERT ON pending_path_changes
               BEGIN SELECT RAISE(ABORT, 'temporary write failure'); END"""
        )
        (self.phone_root / "new.txt").write_text("new")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "temporary write failure"):
            self.phone.publish_changes()
        self.assertEqual(self.phone.index_count("documents"), 0)
        self.phone.agent_db.execute("DROP TRIGGER reject_notice")
        [notice] = self.phone.publish_changes()
        self.assertEqual(notice["changes"], [{"path": "new.txt", "action": "upsert"}])

    def test_restart_recovers_changes_after_crash_during_watch_recording(self):
        (self.phone_root / "edited.txt").write_text("old")
        (self.phone_root / "removed.txt").write_text("remove")
        (self.phone_root / "unchanged.txt").write_text("keep")
        self.phone.publish_changes()

        pid = os.fork()
        if pid == 0:
            child = MultiAgent(self.config["phone"], self.phone.work, self.phone.client)
            (self.phone_root / "new.txt").write_text("new")
            (self.phone_root / "edited.txt").write_text("updated")
            (self.phone_root / "removed.txt").unlink()

            def interrupt_notice(sql):
                if sql.lstrip().startswith("INSERT INTO pending_path_changes"):
                    os._exit(17)

            child.agent_db.set_trace_callback(interrupt_notice)
            child.publish_changes()
            os._exit(99)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 17)
        restarted = MultiAgent(self.config["phone"], self.phone.work, self.phone.client)
        self.addCleanup(restarted.close)
        restarted.recover_changes()
        [notice] = restarted.publish_changes()
        self.assertEqual({item["path"]: item["action"] for item in notice["changes"]},
                         {"new.txt": "upsert", "edited.txt": "upsert", "removed.txt": "delete"})

class TransferStagingTest(unittest.TestCase):
 def test_stalled_sftp_leaves_no_local_batch_and_reconnects_for_retry(self):
  with tempfile.TemporaryDirectory() as temporary:
   root = Path(temporary)
   key = root / "key"
   key.write_text("test identity")
   executable = root / "sftp"
   executable.write_text(
    "#!/usr/bin/python3\n"
    "import pathlib, sys, time\n"
    "assert 'ConnectTimeout=10' in sys.argv and 'ServerAliveCountMax=3' in sys.argv\n"
    "command = pathlib.Path(sys.argv[sys.argv.index('-b')+1]).read_text().strip()\n"
    "if command == 'stall':\n"
    "    time.sleep(30)\n"
    "if command == 'disconnect':\n"
    "    sys.stderr.write('Broken pipe\\n')\n"
    "    sys.exit(255)\n"
   )
   executable.chmod(0o700)
   with patch("pathlib.Path.home", return_value=root), patch.dict(
    os.environ, {"PATH": str(root) + ":" + os.environ["PATH"]},
   ):
    client = Client("example.invalid", "test", key)
    original = client.control_path
    with self.assertRaisesRegex(ClientError, "SFTP connection timed out"):
     client.sftp(["stall"], timeout=0.2)
    self.assertNotEqual(client.control_path, original)
    self.assertEqual(list(client.temporary_root.iterdir()), [])
    replacement = client.control_path
    with self.assertRaisesRegex(ClientError, "SFTP connection failed: Broken pipe"):
     client.sftp(["disconnect"], timeout=3)
    self.assertNotEqual(client.control_path, replacement)
    client.sftp(["retry"], timeout=3)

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
 def setUp(self):
  with patch.object(test_automation,'Agent',device_agent.Agent):
   test_automation.DirectCycleTest.setUp(self)
 tearDown=test_automation.DirectCycleTest.tearDown
 def test_changed_file_retries_latest_contents(self):
  phone=self.agents[1];target=phone.root/'existing.txt';target.write_text('first');calls=[]
  def changing(path,before):
   calls.append(path)
   if len(calls)==1:target.write_text('latest complete version')
   return file_digest(path,before)
  with patch.object(device_agent,'file_digest',side_effect=changing):result=phone.inspect_paths(['existing.txt'])
  self.assertEqual(len(calls),2);self.assertNotIn('unstable_paths',result)
  self.assertEqual(result['entries'][0]['sha256'],hashlib.sha256(target.read_bytes()).hexdigest())
 def test_busy_file_is_not_a_deletion_and_other_paths_run(self):
  self.coordinator.baseline()
  laptop, phone = self.agents
  (phone.root/'busy.txt').write_text('changing')
  with patch.object(device_agent,'file_digest',
             side_effect=CloudError('source changed while hashing: busy.txt')):
   result = phone.inspect_paths(['busy.txt'])
  self.assertEqual(result['unstable_paths'],['busy.txt'])
  baseline = json.loads(self.coordinator.baseline_path.read_bytes())
  with self.assertRaises(PathsChanged) as failure:
   snapshot_from_inspection(baseline, 'phone', result, ['busy.txt'])
  scheduler=Scheduler(self.coordinator.transport,self.base/'coordinator',['downloads'])
  try:
   scheduler.schedule_paths('downloads',['busy.txt','existing.txt'],0)
   with patch('scheduler.time.time', return_value=1000):
    scheduler.recover_failure('downloads',['busy.txt','existing.txt'],failure.exception)
   self.assertEqual(scheduler.next_paths('downloads',now=1004),['existing.txt'])
   self.assertEqual(scheduler.cycle('downloads',['existing.txt'])['status'],'converged')
   scheduler.complete_paths('downloads',['existing.txt'])
   self.assertEqual(scheduler.next_paths('downloads',now=1004),[])
   paths = scheduler.next_paths('downloads', now=1005)
   self.assertEqual(paths, ['busy.txt'])
   self.assertEqual(scheduler.cycle('downloads', paths)['status'], 'converged')
   self.assertEqual((laptop.root/'busy.txt').read_text(), 'changing')
   self.assertEqual((phone.root/'busy.txt').read_text(), 'changing')
  finally:scheduler.close()
 def test_disappearance_is_reinspected_as_missing(self):
  phone=self.agents[1];target=phone.root/'existing.txt'
  def vanished(path,before):
   target.unlink();return file_digest(path,before)
  with patch.object(device_agent,'file_digest',side_effect=vanished):result=phone.inspect_paths(['existing.txt'])
  self.assertEqual(result['entries'],[]);self.assertNotIn('unstable_paths',result)
 def test_permission_error_is_not_a_deletion(self):
  phone=self.agents[1];error=CloudError('cannot hash path: permission denied');error.__cause__=PermissionError('denied')
  with patch.object(device_agent,'file_digest',side_effect=error),self.assertRaises(CloudError):phone.inspect_paths(['existing.txt'])
  self.assertTrue((phone.root/'existing.txt').exists())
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
