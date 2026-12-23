import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from ipaddress import ip_network

from cam_bridge.server import make_server
from cam_bridge.settings import Settings, SettingsStore
from tests.fake_dahua import FakeDahua


def call(url, method='GET', body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


class SettingsHttpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'settings.json')
        self.cam = FakeDahua().start()
        self.addCleanup(self.cam.stop)
        self.start(Settings(port=0, cam_nets=[ip_network('127.0.0.0/8')],
                            creds={'dahua': ('admin', 'wrong'), 'uniview': ('admin', '')}, settings_file=self.path))

    def start(self, base):
        self.store = SettingsStore.load(base)
        self.srv = make_server(self.store)
        self.url = f'http://127.0.0.1:{self.srv.server_address[1]}'
        threading.Thread(target=self.srv.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post_settings(self, obj, ctype='application/json'):
        return call(self.url + '/api/settings', 'POST', json.dumps(obj).encode(), {'Content-Type': ctype})

    def light(self):
        code, _, body = call(self.url + '/light', 'POST', json.dumps({'cam': self.cam.base}).encode(),
                             {'Content-Type': 'application/json'})
        return code, json.loads(body)

    def test_get_settings_shape_no_passwords(self):
        code, _, body = call(self.url + '/api/settings')
        doc = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(doc['cam_nets'], ['127.0.0.0/8'])
        self.assertEqual(doc['vendors']['dahua'], {'user': 'admin', 'password_set': True})
        self.assertTrue(doc['persisted'])
        self.assertNotIn(b'wrong', body)

    def test_reveal_returns_password_no_store(self):
        code, headers, body = call(self.url + '/api/settings/password?vendor=dahua')
        self.assertEqual((code, json.loads(body)['password']), (200, 'wrong'))
        self.assertEqual(headers['Cache-Control'], 'no-store')

    def test_reveal_unknown_vendor_404(self):
        for q in ('?vendor=acme', '', '?vendor='):
            with self.subTest(q=q):
                self.assertEqual(call(self.url + '/api/settings/password' + q)[0], 404)

    def test_post_saves_and_applies_to_light(self):
        code, _, body = self.post_settings({'vendors': {'dahua': {'user': 'admin', 'password': 'secret'}}})
        self.assertEqual(code, 200, body)
        self.assertTrue(json.loads(body)['ok'])
        self.assertEqual(json.load(open(self.path))['creds']['dahua']['password'], 'secret')
        self.assertEqual(self.light()[0], 200)

    def test_post_new_password_lifts_login_guard(self):
        self.assertEqual(self.light()[0], 502)   # wrong password on the Pi
        code, body = self.light()
        self.assertIn('retry in', body['error'])  # guard holds
        self.post_settings({'vendors': {'dahua': {'user': 'admin', 'password': 'secret'}}})
        self.assertEqual(self.light()[0], 200)

    def test_post_requires_json_content_type(self):
        for ctype in ('text/plain', 'application/x-www-form-urlencoded', ''):
            with self.subTest(ctype=ctype):
                code, _, _ = self.post_settings({'cam_nets': '10.0.0.0/8'}, ctype)
                self.assertEqual(code, 415)
        self.assertFalse(os.path.exists(self.path))

    def test_post_bad_input_400(self):
        code, _, body = self.post_settings({'cam_nets': '300.0.0.0/8'})
        self.assertEqual(code, 400)
        self.assertIn('300.0.0.0/8', json.loads(body)['error'])
        code, _, _ = call(self.url + '/api/settings', 'POST', b'{nope', {'Content-Type': 'application/json'})
        self.assertEqual(code, 400)
        self.assertFalse(os.path.exists(self.path))

    def test_post_unwritable_500_keeps_old(self):
        os.chmod(self.tmp.name, 0o500)
        self.addCleanup(os.chmod, self.tmp.name, 0o700)
        code, _, body = self.post_settings({'vendors': {'dahua': {'user': 'admin', 'password': 'secret'}}})
        self.assertEqual(code, 500)
        self.assertIn('could not save settings', json.loads(body)['error'])
        self.assertEqual(self.store.password('dahua'), 'wrong')

    def test_settings_api_has_no_cors(self):
        origin = {'Origin': 'http://evil.example'}
        answers = [call(self.url + '/api/settings', headers=origin),
                   call(self.url + '/api/settings/password?vendor=dahua', headers=origin),
                   call(self.url + '/api/settings', 'OPTIONS', headers=dict(origin, **{
                       'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Private-Network': 'true'})),
                   call(self.url + '/api/settings/password?vendor=dahua', 'OPTIONS', headers=origin),
                   self.post_settings({'cam_nets': '127.0.0.0/8'})]
        for code, headers, _ in answers:
            with self.subTest(code=code):
                self.assertFalse([h for h in headers.keys() if h.lower().startswith('access-control-')], dict(headers))

    def test_light_still_has_cors(self):
        code, headers, _ = call(self.url + '/light', 'OPTIONS')
        self.assertEqual(headers['Access-Control-Allow-Origin'], '*')

    def test_health_reflects_saved_settings(self):
        self.post_settings({'vendors': {'uniview': {'user': 'admin', 'password': 'u'}}})
        h = json.loads(call(self.url + '/health')[2])
        self.assertEqual(h['creds_on_bridge'], {'dahua': True, 'uniview': True})

    def test_settings_survive_restart(self):
        self.post_settings({'cam_nets': '10.0.0.0/8, 127.0.0.0/8',
                            'vendors': {'dahua': {'user': 'op', 'password': 'secret'}}})
        self.srv.shutdown()
        self.srv.server_close()
        self.start(Settings(port=0, creds={'dahua': ('admin', ''), 'uniview': ('admin', '')}, settings_file=self.path))
        doc = json.loads(call(self.url + '/api/settings')[2])
        self.assertEqual(doc['cam_nets'], ['10.0.0.0/8', '127.0.0.0/8'])
        self.assertEqual(doc['vendors']['dahua'], {'user': 'op', 'password_set': True})


if __name__ == '__main__':
    unittest.main()
