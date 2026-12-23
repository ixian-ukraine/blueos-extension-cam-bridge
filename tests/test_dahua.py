import unittest

from cam_bridge.drivers.base import CamError, LoginError, Unreachable
from cam_bridge.drivers.dahua import Dahua
from tests.fake_dahua import FakeDahua, HtmlServer, closed_port_base


class DahuaProbeTest(unittest.TestCase):
    def test_probe_true_for_dahua(self):
        with FakeDahua() as cam:
            self.assertTrue(Dahua.probe(cam.base, 3))

    def test_probe_false_for_html_server(self):
        with HtmlServer() as srv:
            self.assertFalse(Dahua.probe(srv.base, 3))

    def test_probe_raises_unreachable_for_closed_port(self):
        with self.assertRaisesRegex(Unreachable, 'not reachable'):
            Dahua.probe(closed_port_base(), 3)


class DahuaDriverTest(unittest.TestCase):
    def setUp(self):
        self.cam = FakeDahua().start()
        self.addCleanup(self.cam.stop)

    def drv(self, password='secret'):
        return Dahua(self.cam.base, 'admin', password)

    def test_read_ir_returns_mode_and_profiles(self):
        with self.drv() as d:
            r = d.read('ir')
        self.assertEqual(r['mode'], 'off')  # captured camera: IR Off in every profile
        self.assertEqual(r['profiles'], self.cam.modes('InfraredLight'))
        self.assertEqual(r['table'], 'Lighting_V2')

    def test_set_ir_on_turns_white_off(self):
        self.cam.tables['Lighting_V2'][0][0][1]['Mode'] = 'Manual'  # white on in profile 0
        with self.drv() as d:
            r = d.set('ir', 'on')
        self.assertEqual(r['mode'], 'on')
        self.assertEqual(set(self.cam.modes('InfraredLight')), {'Manual'})
        self.assertEqual(set(self.cam.modes('WhiteLight')), {'Off'})
        self.assertEqual(set(self.cam.modes('AIMixLight')), {'Off'})

    def test_set_white_off_leaves_ir_alone(self):
        for prof in self.cam.tables['Lighting_V2'][0]:
            prof[0]['Mode'] = 'Auto'
        with self.drv() as d:
            r = d.set('white', 'off')
        self.assertEqual(r['mode'], 'off')
        self.assertEqual(set(self.cam.modes('InfraredLight')), {'Auto'})

    def test_set_on_lifts_zero_brightness_to_50(self):
        for prof in self.cam.tables['Lighting_V2'][0]:
            prof[0]['MiddleLight'][0]['Light'] = 0
        with self.drv() as d:
            d.set('ir', 'on')
        for prof in self.cam.tables['Lighting_V2'][0]:
            self.assertEqual(prof[0]['MiddleLight'][0]['Light'], 50)

    def test_set_auto_reads_back(self):
        with self.drv() as d:
            self.assertEqual(d.set('ir', 'auto')['mode'], 'auto')
        self.assertEqual(set(self.cam.modes('InfraredLight')), {'Auto'})

    def test_lights_lists_ir_and_white(self):
        with self.drv() as d:
            self.assertEqual(d.lights(), ['ir', 'white'])

    def test_wrong_password_raises_login_error(self):
        with self.assertRaisesRegex(LoginError, 'login failed.*not valid.*4'):
            with self.drv('wrong'):
                pass

    def test_daynight_reads_active_profile(self):
        with self.drv() as d:
            self.assertEqual(d.daynight(), 'auto')  # VideoInMode Config [2] -> NormalOptions -> 1

    def test_lighting_fetched_once_per_session(self):
        with self.drv() as d:
            d.lights()
            d.read('ir')
            d.daynight()
        self.assertEqual(self.cam.calls.count(('configManager.getConfig', 'Lighting_V2')), 1)
        self.assertIn(('global.logout', None), self.cam.calls)


class DahuaDayNightTest(unittest.TestCase):
    """IR only helps in black & white, so IR on forces B&W, like Uniview."""

    def setUp(self):
        self.cam = FakeDahua().start()
        self.addCleanup(self.cam.stop)

    def dn(self, value=None):
        vio = self.cam.tables['VideoInOptions'][0]
        subs = [vio, vio['NormalOptions'], vio['NightOptions']]
        if value is not None:
            for s in subs:
                s['DayNightColor'] = value
        return [s['DayNightColor'] for s in subs]

    def drv(self):
        return Dahua(self.cam.base, 'admin', 'secret')

    def test_ir_on_forces_bw_in_every_profile(self):
        self.dn(1)
        with self.drv() as d:
            d.set('ir', 'on')
            self.assertEqual(d.daynight(), 'bw')
        self.assertEqual(self.dn(), [2, 2, 2])

    def test_ir_auto_sets_daynight_auto(self):
        self.dn(2)
        with self.drv() as d:
            d.set('ir', 'auto')
        self.assertEqual(self.dn(), [1, 1, 1])

    def test_ir_off_releases_forced_bw(self):
        self.dn(2)
        with self.drv() as d:
            d.set('ir', 'off')
        self.assertEqual(self.dn(), [1, 1, 1])

    def test_ir_off_keeps_forced_colour(self):
        self.dn(0)
        with self.drv() as d:
            d.set('ir', 'off')
        self.assertEqual(self.dn(), [0, 0, 0])

    def test_white_light_leaves_daynight(self):
        self.dn(1)
        with self.drv() as d:
            d.set('white', 'on')
        self.assertEqual(self.dn(), [1, 1, 1])

    def test_unchanged_daynight_is_not_written(self):
        self.dn(2)
        with self.drv() as d:
            d.set('ir', 'on')
        self.assertNotIn(('configManager.setConfig', 'VideoInOptions'), self.cam.calls)


class DahuaVariantsTest(unittest.TestCase):
    def test_lights_ir_only(self):
        with FakeDahua(ir_only_v2=True) as cam, Dahua(cam.base, 'admin', 'secret') as d:
            self.assertEqual(d.lights(), ['ir'])

    def test_legacy_lighting_only_ir(self):
        with FakeDahua(lighting_v2=False) as cam, Dahua(cam.base, 'admin', 'secret') as d:
            self.assertEqual(d.lights(), ['ir'])
            r = d.read('ir')
        self.assertEqual((r['table'], r['mode']), ('Lighting', 'auto'))

    def test_no_lighting_config_is_an_error(self):
        with FakeDahua(lighting_v2=False, lighting_v1=False) as cam, Dahua(cam.base, 'admin', 'secret') as d:
            with self.assertRaisesRegex(CamError, 'no Lighting_V2 / Lighting config'):
                d.lights()

    def test_lighting_permission_error_is_reported(self):
        with FakeDahua() as cam, Dahua(cam.base, 'admin', 'secret') as d:
            cam.denied = {'Lighting_V2', 'Lighting'}
            with self.assertRaisesRegex(CamError, 'No permission'):
                d.lights()


if __name__ == '__main__':
    unittest.main()
