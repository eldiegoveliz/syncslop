"""Disposable installed desktop, paired server and private deletion plans."""
import json
from tests import test_device_deletions as plans
from tests.test_peer_app import AppFixture


class InAppReviewTests(AppFixture):
    def test_pair_review_and_approval_on_installed_peer(self):
        fixture = plans.DeviceDeletionsTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        app = self.device('Review')
        app.sign_in()
        def call(path, args, expected=200):
            status, value, _ = app.request('POST', '/api/coordinator/' + path, args)
            self.assertEqual(status, expected, value)
            return value
        server = 'http://' + fixture.host
        code = fixture.monitor.devices.issue('laptop')['code']
        self.assertEqual(call('pair', {'server':server,'code':code}), {'server':server,'paired':True})
        self.assertNotIn(code,json.dumps(app.status()))
        self.assertEqual(call('deletions/list',{}),{'collections':['documents']})
        self.assertEqual(call('conflicts/list', {'collection':'documents'})['items'], [])
        self.assertEqual(app.request('POST','/api/coordinator/conflicts/list',{},cookie=False)[0],401)
        call('conflicts/resolve', {'collection':'documents','id':'a'*32,'expected':{},
                                   'original':'phone','keep':'both'},400)
        call('deletions/approve',fixture.approval,400)
        plan = call('deletions/review',{'collection':'documents','offset':0})
        self.assertEqual(plan['deletions'][0]['path'],'old ü.txt')
        call('deletions/approve',{**fixture.approval,'plan_sha256':'0'*64},400)
        self.assertFalse(fixture.coordinator.approval_path.exists())
        sync = call('status', {})
        self.assertTrue(sync['devices']['laptop']['app_recent'])
        self.assertNotIn('token', json.dumps(sync))
        self.assertEqual(app.request('POST','/api/coordinator/status',{},cookie=False)[0],401)
        self.assertTrue(call('deletions/approve',fixture.approval)['approved'])
        self.assertTrue(fixture.coordinator.approval_path.exists())
        call('deletions/approve',fixture.approval,400)
        self.assertTrue(call('deletions/review',{'collection':'documents','offset':0})['approved'])
        self.assertEqual(app.request('POST','/api/coordinator/deletions/list',{},cookie=False)[0],401)
