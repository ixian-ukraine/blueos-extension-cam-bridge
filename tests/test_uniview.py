import unittest

from cam_bridge.drivers import Detector
from cam_bridge.drivers.base import CamError, LoginError, Unreachable
from cam_bridge.drivers.dahua import Dahua
from cam_bridge.drivers.uniview import Uniview
from tests.fake_dahua import FakeDahua, HtmlServer, closed_port_base
from tests.fake_uniview import FakeUniview


class UniviewProbeTest(unittest.TestCase):
    def test_probe_true_for_lapi_401(self):
        with FakeUniview() as cam:
            self.assertTrue(Uniview.probe(cam.base, 3))

    def test_probe_false_for_dahua(self):
        with FakeDahua() as cam:
            self.assertFalse(Uniview.probe(cam.base, 3))

    def test_dahua_probe_false_for_uniview(self):
        with FakeUniview() as cam:
            self.assertFalse(Dahua.probe(cam.base, 3))

    def test_probe_false_for_html_server(self):
        with HtmlServer() as srv:
            self.assertFalse(Uniview.probe(srv.base, 3))

    def test_probe_raises_unreachable_for_closed_port(self):
        with self.assertRaisesRegex(Unreachable, 'not reachable'):
            Uniview.probe(closed_port_base(), 3)

    def test_detector_picks_each_vendor(self):
        d = Detector([Dahua, Uniview])
        with FakeDahua() as dh, FakeUniview() as uv:
            self.assertIs(d.detect(dh.base), Dahua)
            self.assertIs(d.detect(uv.base), Uniview)


class UniviewDriverTest(unittest.TestCase):
    def setUp(self):
        self.cam = FakeUniview().start()
        self.addCleanup(self.cam.stop)

    def drv(self, password='secret'):
        return Uniview(self.cam.base, 'admin', password)

    def test_lights_ir_only(self):
        with self.drv() as d:
            self.assertEqual(d.lights(), ['ir'])

    def test_no_irctrl_has_no_lights(self):
        with FakeUniview(ir=False) as cam, Uniview(cam.base, 'admin', 'secret') as d:
            self.assertEqual(d.lights(), [])

    def test_read_ir_captured_state_is_off(self):
        with self.drv() as d:  # captured camera: Smart Illumination off, Day/Night auto
            self.assertEqual(d.read('ir')['mode'], 'off')

    def test_read_mapping(self):
        cases = [(0, 0, 'off'), (0, 2, 'off'), (1, 0, 'auto'), (1, 3, 'auto'), (1, 2, 'on'), (1, 1, 'off')]
        for enable, dn, mode in cases:
            with self.subTest(enable=enable, daynight=dn):
                self.cam.data['Image/IRCtrl']['Enable'] = enable
                self.cam.data['Image/Exposure']['DayNight']['Mode'] = dn
                with self.drv() as d:
                    self.assertEqual(d.read('ir')['mode'], mode)

    def test_set_on_forces_bw(self):
        with self.drv() as d:
            self.assertEqual(d.set('ir', 'on')['mode'], 'on')
        self.assertEqual((self.cam.enable, self.cam.daynight), (1, 2))

    def test_set_auto(self):
        self.cam.data['Image/Exposure']['DayNight']['Mode'] = 2
        with self.drv() as d:
            self.assertEqual(d.set('ir', 'auto')['mode'], 'auto')
        self.assertEqual((self.cam.enable, self.cam.daynight), (1, 0))

    def test_set_off_releases_forced_bw(self):
        self.cam.data['Image/IRCtrl']['Enable'] = 1
        self.cam.data['Image/Exposure']['DayNight']['Mode'] = 2
        with self.drv() as d:
            self.assertEqual(d.set('ir', 'off')['mode'], 'off')
        self.assertEqual((self.cam.enable, self.cam.daynight), (0, 0))

    def test_set_off_keeps_forced_colour(self):
        self.cam.data['Image/IRCtrl']['Enable'] = 1
        self.cam.data['Image/Exposure']['DayNight']['Mode'] = 1
        with self.drv() as d:
            d.set('ir', 'off')
        self.assertEqual((self.cam.enable, self.cam.daynight), (0, 1))

    def test_set_keeps_other_fields(self):
        with self.drv() as d:
            d.set('ir', 'on')
        exp = self.cam.data['Image/Exposure']
        self.assertEqual(exp['CustomExposure']['FastShutter'], 100000)  # rest of the captured object survives
        self.assertEqual(self.cam.data['Image/IRCtrl']['Mode'], 0)

    def test_set_white_raises(self):
        with self.drv() as d, self.assertRaisesRegex(CamError, 'no white'):
            d.set('white', 'on')

    def test_daynight(self):
        for dn, want in ((0, 'auto'), (1, 'color'), (2, 'bw'), (3, 'auto')):
            with self.subTest(dn=dn):
                self.cam.data['Image/Exposure']['DayNight']['Mode'] = dn
                with self.drv() as d:
                    self.assertEqual(d.daynight(), want)

    def test_wrong_password_raises_login_error(self):
        with self.assertRaisesRegex(LoginError, 'login failed'):
            with self.drv('wrong'):
                pass

    def test_wrong_password_tries_once(self):
        with self.assertRaises(LoginError):
            with self.drv('wrong'):
                pass
        self.assertLessEqual(self.cam.auth_failures, 2)  # one challenge + one rejected attempt

    def test_lapi_error_code_raises(self):
        with self.drv() as d:
            with self.assertRaisesRegex(CamError, 'Not Supported'):
                d._get('Image/Nothing')

    def test_configs_fetched_once_per_session(self):
        with self.drv() as d:
            d.lights()
            d.read('ir')
            d.daynight()
        gets = [c for c in self.cam.calls if c == ('GET', '/LAPI/V1.0/Channels/0/Image/IRCtrl')]
        self.assertEqual(len(gets), 1)


if __name__ == '__main__':
    unittest.main()
