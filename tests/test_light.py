import socket
import threading
import time
import unittest
from ipaddress import ip_network
from unittest import mock

from cam_bridge.drivers import Detector
from cam_bridge.drivers.dahua import Dahua
from cam_bridge.server import LoginGuard, camera_key, handle_light
from cam_bridge.settings import Settings, load_settings
from tests.fake_dahua import FakeDahua, HtmlServer, closed_port_base
from tests.fake_uniview import FakeUniview

LOCAL = [ip_network('127.0.0.0/8')]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class LightTest(unittest.TestCase):
    def setUp(self):
        self.cam = FakeDahua().start()
        self.addCleanup(self.cam.stop)
        self.clock = Clock()
        self.settings = Settings(cam_nets=LOCAL)
        self.detector = Detector()
        self.guard = LoginGuard(clock=self.clock)

    def light(self, **req):
        req.setdefault('cam', self.cam.base)
        req.setdefault('pass', 'secret')
        return handle_light(req, self.settings, self.detector, self.guard)

    def logins(self):
        return self.cam.calls.count(('login', 'step2'))

    def test_read_ir_reports_vendor_and_lights(self):
        code, body = self.light(light='ir')
        self.assertEqual(code, 200, body)
        self.assertEqual((body['ok'], body['vendor'], body['light'], body['lights']), (True, 'dahua', 'ir', ['ir', 'white']))
        self.assertIn(body['mode'], ('on', 'off', 'auto', 'mixed'))
        self.assertEqual(body['daynight'], 'auto')
        self.assertEqual(body['table'], 'Lighting_V2')
        self.assertIn('profiles', body)

    def test_light_defaults_to_ir(self):
        self.assertEqual(self.light()[1]['light'], 'ir')

    def test_set_ir_reads_back(self):
        self.cam.tables['Lighting_V2'][0][0][0]['Mode'] = 'Manual'
        code, body = self.light(light='ir', mode='off')
        self.assertEqual((code, body['mode']), (200, 'off'))
        self.assertEqual(set(self.cam.modes('InfraredLight')), {'Off'})

    def test_missing_light_read_is_none_and_set_is_502(self):
        with FakeDahua(ir_only_v2=True) as cam:
            code, body = self.light(cam=cam.base, light='white')
            self.assertEqual((code, body['mode'], body['lights']), (200, 'none', ['ir']))
            code, body = self.light(cam=cam.base, light='white', mode='on')
            self.assertEqual(code, 502)
            self.assertIn('has no white', body['error'])

    def test_pi_credentials_win_over_page(self):
        self.settings.creds = {'dahua': ('admin', 'secret')}
        code, body = self.light(**{'pass': 'wrong'})
        self.assertEqual(code, 200, body)

    def test_page_credentials_used_without_pi_password(self):
        self.settings.creds = {'dahua': ('admin', '')}
        self.assertEqual(self.light()[0], 200)
        self.assertEqual(self.light(**{'pass': 'wrong'})[0], 502)

    def test_guard_blocks_after_failed_login(self):
        code, body = self.light(**{'pass': 'wrong'})
        self.assertEqual(code, 502)
        self.assertIn('login failed', body['error'])
        before = len(self.cam.calls)
        code, body = self.light(**{'pass': 'wrong'})
        self.assertEqual(code, 502)
        self.assertRegex(body['error'], r'retry in \d+ s')
        self.assertEqual(len(self.cam.calls), before)  # camera not contacted at all
        self.clock.t += 61
        self.light(**{'pass': 'wrong'})
        self.assertEqual(self.logins(), 2)

    def test_guard_cleared_by_different_credentials(self):
        self.light(**{'pass': 'wrong'})
        code, body = self.light()
        self.assertEqual(code, 200, body)
        self.assertEqual(self.light()[0], 200)

    def test_outside_cam_nets_is_403_without_contact(self):
        self.settings.cam_nets = [ip_network('192.168.2.0/24')]
        code, body = self.light()
        self.assertEqual(code, 403)
        self.assertIn('192.168.2.0/24', body['error'])
        self.assertEqual(self.cam.calls, [])

    def test_url_spellings_share_cache(self):
        with mock.patch.object(Dahua, 'probe', wraps=Dahua.probe) as probe:
            for cam in (self.cam.base, self.cam.base + '/', self.cam.base + '/x?y=1'):
                self.assertEqual(self.light(cam=cam)[0], 200)
        self.assertEqual(probe.call_count, 1)

    def test_non_camera_in_nets_is_502_unknown(self):
        with HtmlServer() as srv:
            for _ in range(2):
                code, body = self.light(cam=srv.base)
                self.assertEqual(code, 502)
                self.assertIn('unknown camera type', body['error'])
        self.assertNotIn(camera_key(srv.base), self.detector._cache)

    def test_unreachable_camera_fails_fast(self):
        t0 = time.monotonic()
        code, body = self.light(cam=closed_port_base())
        self.assertEqual(code, 502)
        self.assertIn('not reachable', body['error'])
        self.assertLess(time.monotonic() - t0, 3 * 1 + 1)

    def test_silent_camera_times_out_as_unreachable(self):
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        s.listen(8)  # connects, never answers
        self.addCleanup(s.close)
        self.detector = Detector(probe_timeout=0.3)
        t0 = time.monotonic()
        code, body = self.light(cam=f'http://127.0.0.1:{s.getsockname()[1]}')
        self.assertEqual(code, 502)
        self.assertIn('not reachable', body['error'])
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_lighting_permission_error_is_502(self):
        self.cam.denied = {'Lighting_V2', 'Lighting'}
        code, body = self.light()
        self.assertEqual(code, 502)
        self.assertIn('No permission', body['error'])

    def test_named_vendor_skips_probe(self):
        with mock.patch.object(Dahua, 'probe') as probe:
            self.assertEqual(self.light(vendor='dahua')[0], 200)
        probe.assert_not_called()
        code, body = self.light(vendor='acme')
        self.assertEqual(code, 400)
        self.assertIn('acme', body['error'])

    def test_camera_error_drops_cache(self):
        self.assertEqual(self.light()[0], 200)
        key = camera_key(self.cam.base)
        self.assertIn(key, self.detector._cache)
        del self.cam.tables['Lighting_V2'], self.cam.tables['Lighting']
        self.assertEqual(self.light(mode='on')[0], 502)
        self.assertNotIn(key, self.detector._cache)

    def test_bad_requests_are_400(self):
        cases = [[], 'x', None, {}, {'cam': 5}, {'cam': 'ftp://h'}, {'cam': 'http://'},
                 {'cam': self.cam.base, 'light': 'uv'}, {'cam': self.cam.base, 'mode': 'blink'}]
        for req in cases:
            with self.subTest(req=req):
                code, body = handle_light(req, self.settings, self.detector, self.guard)
                self.assertEqual(code, 400)
                self.assertFalse(body['ok'])
                self.assertTrue(body['error'])

    def test_mixed_fleet_detects_each_vendor(self):
        with FakeUniview(password='unv') as uv:
            self.settings.creds = {'dahua': ('admin', 'secret'), 'uniview': ('admin', 'unv')}
            code, body = self.light(cam=uv.base, mode='on')
            self.assertEqual((code, body['vendor'], body['lights'], body['mode'], body['daynight']),
                             (200, 'uniview', ['ir'], 'on', 'bw'), body)
            code, body = self.light(cam=uv.base, light='white')
            self.assertEqual((code, body['mode']), (200, 'none'))
        code, body = self.light()
        self.assertEqual((code, body['vendor']), (200, 'dahua'))

    def test_parallel_requests_same_camera(self):
        codes = []

        def run():
            codes.append(self.light()[0])
        threads = [threading.Thread(target=run) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(codes, [200] * 20)


class SettingsTest(unittest.TestCase):
    def test_load_settings_env(self):
        s = load_settings([], {'CAM_NETS': '192.168.2.0/24, 10.0.0.0/8', 'DAHUA_PASS': 'p', 'BRIDGE_PORT': '9000'})
        self.assertEqual(s.cam_nets, [ip_network('192.168.2.0/24'), ip_network('10.0.0.0/8')])
        self.assertEqual(s.creds['dahua'], ('admin', 'p'))
        self.assertEqual(s.creds['uniview'], ('admin', ''))
        self.assertEqual((s.listen, s.port), ('127.0.0.1', 9000))

    def test_load_settings_args_win_and_empty_nets(self):
        s = load_settings(['--listen', '0.0.0.0', '--cam-nets', ''], {'CAM_NETS': '192.168.2.0/24'})
        self.assertEqual((s.listen, s.cam_nets), ('0.0.0.0', []))

    def test_load_settings_bad_net_exits(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            load_settings(['--cam-nets', '300.1.1.0/24'], {})

    def test_camera_key(self):
        cases = {'http://192.168.2.103': 'http://192.168.2.103:80',
                 'http://192.168.2.103/': 'http://192.168.2.103:80',
                 'HTTP://Cam.Local:8080/x?y': 'http://cam.local:8080',
                 'https://h': 'https://h:443',
                 'http://[fe80::1]:81/': 'http://[fe80::1]:81'}
        for url, key in cases.items():
            with self.subTest(url=url):
                self.assertEqual(camera_key(url), key)
        for bad in ('ftp://h', 'http://', 'h', ''):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                camera_key(bad)


class GuardTest(unittest.TestCase):
    def test_guard_cycle(self):
        c = Clock()
        g = LoginGuard(clock=c)
        self.assertEqual(g.blocked('k', 'u', 'p'), 0)
        g.failed('k', 'u', 'p')
        self.assertEqual(g.blocked('k', 'u', 'p'), 60)
        c.t += 59.5
        self.assertEqual(g.blocked('k', 'u', 'p'), 1)
        c.t += 1
        self.assertEqual(g.blocked('k', 'u', 'p'), 0)
        g.failed('k', 'u', 'p')
        g.succeeded('k')
        self.assertEqual(g.blocked('k', 'u', 'p'), 0)


if __name__ == '__main__':
    unittest.main()
