import json
import threading
import unittest
import urllib.error
import urllib.request
from ipaddress import ip_network

from cam_bridge.server import make_server
from cam_bridge.settings import Settings, SettingsStore
from tests.fake_dahua import FakeDahua


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = make_server(SettingsStore(Settings(port=0, cam_nets=[ip_network('127.0.0.0/8')], creds={'dahua': ('admin', '')})))
        cls.url = f'http://127.0.0.1:{cls.srv.server_address[1]}'
        threading.Thread(target=cls.srv.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def call(self, path, method='GET', body=None, headers=None):
        req = urllib.request.Request(self.url + path, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def post_json(self, path, obj):
        return self.call(path, 'POST', json.dumps(obj).encode(), {'Content-Type': 'application/json'})

    def test_health(self):
        code, _, body = self.call('/health')
        h = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual((h['ok'], h['version'], h['vendors']), (True, 4, ['dahua', 'uniview']))
        self.assertEqual(h['creds_on_bridge'], {'dahua': False})
        self.assertEqual(h['cam_nets'], ['127.0.0.0/8'])

    def test_register_service_name(self):
        code, _, body = self.call('/register_service')
        self.assertEqual((code, json.loads(body)['name']), (200, 'Camera Bridge'))

    def test_status_page_html(self):
        code, headers, body = self.call('/')
        self.assertEqual(code, 200)
        self.assertIn('text/html', headers['Content-Type'])
        page = body.decode()
        self.assertIn('CAMERA BRIDGE v4', page)
        self.assertIn('<select', page)
        self.assertIn('value="dahua"', page)
        self.assertIn('value="uniview"', page)
        self.assertIn('id="settings"', page)
        for v in ('dahua', 'uniview'):
            for el in ('user', 'pass', 'reveal', 'clear'):
                self.assertIn(f'id="{el}-{v}"', page)
        self.assertIn("fetch('api/settings", page)  # relative: works behind BlueOS paths

    def test_options_preflight_cors(self):
        code, headers, _ = self.call('/light', 'OPTIONS')
        self.assertEqual(code, 204)
        self.assertEqual(headers['Access-Control-Allow-Private-Network'], 'true')
        self.assertEqual(headers['Access-Control-Allow-Origin'], '*')

    def test_light_end_to_end(self):
        with FakeDahua() as cam:
            code, headers, body = self.post_json('/light', {'cam': cam.base, 'pass': 'secret'})
        r = json.loads(body)
        self.assertEqual(code, 200, r)
        self.assertEqual(headers['Access-Control-Allow-Origin'], '*')
        self.assertEqual((r['vendor'], r['light']), ('dahua', 'ir'))

    def test_errors_carry_cors(self):
        code, headers, body = self.post_json('/light', {'cam': 'ftp://x'})
        self.assertEqual(code, 400)
        self.assertEqual(headers['Access-Control-Allow-Origin'], '*')
        self.assertFalse(json.loads(body)['ok'])

    def test_non_json_body_400(self):
        code, _, body = self.call('/light', 'POST', b'not json', {'Content-Type': 'application/json'})
        self.assertEqual(code, 400)
        self.assertIn('JSON', json.loads(body)['error'])

    def test_oversized_body_400(self):
        code, _, body = self.call('/light', 'POST', b'{' + b' ' * 70000 + b'}', {'Content-Type': 'application/json'})
        self.assertEqual(code, 400)
        self.assertIn('too large', json.loads(body)['error'])

    def test_ir_route_gone(self):
        code, _, body = self.post_json('/ir', {'cam': 'http://127.0.0.1'})
        self.assertEqual(code, 404)
        self.assertFalse(json.loads(body)['ok'])


if __name__ == '__main__':
    unittest.main()
