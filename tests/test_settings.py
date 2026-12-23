import json
import os
import stat
import tempfile
import threading
import unittest
from ipaddress import ip_network

from cam_bridge.settings import Settings, SettingsStore, load_settings


def base(path=None, **kw):
    s = Settings(cam_nets=[ip_network('192.168.2.0/24')],
                 creds={'dahua': ('admin', 'envpass'), 'uniview': ('admin', '')}, settings_file=path)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'settings.json')

    def write(self, text):
        with open(self.path, 'w') as f:
            f.write(text)

    def read(self):
        with open(self.path) as f:
            return f.read()

    def test_no_file_uses_base_and_is_not_persisted_without_path(self):
        st = SettingsStore.load(base())
        self.assertEqual(st.current().creds['dahua'], ('admin', 'envpass'))
        self.assertFalse(st.public()['persisted'])
        self.assertIsNone(st.public()['load_error'])

    def test_missing_file_with_path_is_persisted_and_seeds_from_base(self):
        st = SettingsStore.load(base(self.path))
        self.assertTrue(st.public()['persisted'])
        self.assertEqual(st.current().creds['dahua'], ('admin', 'envpass'))
        self.assertFalse(os.path.exists(self.path))  # written on first save only

    def test_file_wins_over_base(self):
        self.write(json.dumps({'cam_nets': ['10.0.0.0/8'], 'creds': {'dahua': {'user': 'u', 'password': 'p'}}}))
        st = SettingsStore.load(base(self.path))
        self.assertEqual(st.current().cam_nets, [ip_network('10.0.0.0/8')])
        self.assertEqual(st.current().creds['dahua'], ('u', 'p'))
        self.assertEqual(st.current().creds['uniview'], ('admin', ''))  # missing vendor keeps base

    def test_corrupt_file_keeps_base_and_file(self):
        cases = {'json': '{nope',
                 'subnet': json.dumps({'cam_nets': ['300.1.1.0/24'], 'creds': {}}),
                 'creds': json.dumps({'cam_nets': [], 'creds': ['x']})}
        for name, text in cases.items():
            with self.subTest(name):
                self.write(text)
                st = SettingsStore.load(base(self.path))
                self.assertEqual(st.current().creds['dahua'], ('admin', 'envpass'))
                self.assertEqual(st.current().cam_nets, [ip_network('192.168.2.0/24')])
                self.assertIn('settings.json', st.public()['load_error'])
                self.assertEqual(self.read(), text)

    def test_file_without_cam_nets_keeps_base(self):
        self.write(json.dumps({'creds': {'dahua': {'user': 'u', 'password': 'p'}}}))
        st = SettingsStore.load(base(self.path))
        self.assertEqual(st.current().cam_nets, [ip_network('192.168.2.0/24')])  # not "any host"
        self.assertEqual(st.current().creds['dahua'], ('u', 'p'))

    def test_ephemeral_folder_is_not_reported_persisted(self):
        st = SettingsStore.load(base(self.path, settings_ephemeral=True))
        pub = st.public()
        self.assertFalse(pub['persisted'])
        self.assertIn('not a mounted folder', pub['persist_note'])
        self.assertIsNone(SettingsStore.load(base(self.path)).public()['persist_note'])

    def test_unknown_vendor_in_file_ignored(self):
        self.write(json.dumps({'cam_nets': [], 'creds': {'acme': {'user': 'a', 'password': 'b'}}}))
        st = SettingsStore.load(base(self.path))
        self.assertNotIn('acme', st.current().creds)
        self.assertIsNone(st.public()['load_error'])

    def test_update_saves_atomically_0600(self):
        st = SettingsStore.load(base(self.path))
        st.update({'cam_nets': '10.0.0.0/8, 192.168.2.0/24', 'vendors': {'uniview': {'user': 'admin', 'password': 'u1'}}})
        doc = json.loads(self.read())
        self.assertEqual(doc['cam_nets'], ['10.0.0.0/8', '192.168.2.0/24'])
        self.assertEqual(doc['creds']['uniview'], {'user': 'admin', 'password': 'u1'})
        self.assertEqual(doc['creds']['dahua'], {'user': 'admin', 'password': 'envpass'})
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(os.listdir(self.tmp.name), ['settings.json'])

    def test_update_empty_password_keeps_stored(self):
        st = SettingsStore.load(base(self.path))
        st.update({'cam_nets': '10.0.0.0/8', 'vendors': {'dahua': {'user': 'op', 'password': ''}}})
        st.update({'vendors': {'dahua': {'user': 'op2'}}})
        self.assertEqual(st.current().creds['dahua'], ('op2', 'envpass'))
        self.assertEqual(st.current().cam_nets, [ip_network('10.0.0.0/8')])  # not sent -> kept

    def test_update_clear_removes_password(self):
        st = SettingsStore.load(base(self.path))
        st.update({'vendors': {'dahua': {'user': 'admin', 'clear': True}}})
        self.assertEqual(st.current().creds['dahua'], ('admin', ''))
        self.assertFalse(st.public()['vendors']['dahua']['password_set'])

    def test_update_empty_nets_means_any(self):
        st = SettingsStore.load(base(self.path))
        st.update({'cam_nets': ''})
        self.assertEqual(st.current().cam_nets, [])

    def test_update_rejects_bad_input(self):
        st = SettingsStore.load(base(self.path))
        bad = [[], 'x', {'cam_nets': '300.0.0.0/8'}, {'cam_nets': 5}, {'vendors': {'acme': {'user': 'a'}}},
               {'vendors': {'dahua': {'user': ''}}}, {'vendors': {'dahua': {'user': 'a', 'password': 5}}},
               {'vendors': {'dahua': {'user': 'a', 'clear': 'yes'}}}, {'vendors': ['dahua']}]
        for patch in bad:
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError):
                    st.update(patch)
                self.assertEqual(st.current().creds['dahua'], ('admin', 'envpass'))
                self.assertFalse(os.path.exists(self.path))

    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root ignores directory permissions')
    def test_update_unwritable_dir_keeps_old(self):
        st = SettingsStore.load(base(self.path))
        os.chmod(self.tmp.name, 0o500)
        self.addCleanup(os.chmod, self.tmp.name, 0o700)
        with self.assertRaises(OSError):
            st.update({'vendors': {'dahua': {'user': 'admin', 'password': 'new'}}})
        self.assertEqual(st.current().creds['dahua'], ('admin', 'envpass'))

    def test_in_memory_update_applies_without_file(self):
        st = SettingsStore.load(base())
        st.update({'vendors': {'dahua': {'user': 'admin', 'password': 'new'}}})
        self.assertEqual(st.current().creds['dahua'], ('admin', 'new'))

    def test_public_never_contains_passwords(self):
        st = SettingsStore.load(base(self.path))
        st.update({'vendors': {'uniview': {'user': 'admin', 'password': 'pw-uniview-123'}}})
        text = json.dumps(st.public())
        self.assertNotIn('envpass', text)
        self.assertNotIn('pw-uniview-123', text)
        self.assertEqual(st.public()['vendors']['uniview'], {'user': 'admin', 'password_set': True})

    def test_password_lookup(self):
        st = SettingsStore.load(base())
        self.assertEqual(st.password('dahua'), 'envpass')
        with self.assertRaises(KeyError):
            st.password('acme')

    def test_concurrent_update_and_read(self):
        st = SettingsStore.load(base(self.path))
        a = {'cam_nets': '10.0.0.0/8', 'vendors': {'dahua': {'user': 'admin', 'password': 'a'}}}
        b = {'cam_nets': '172.16.0.0/12', 'vendors': {'dahua': {'user': 'admin', 'password': 'b'}}}
        ok = {((ip_network('10.0.0.0/8'),), 'a'), ((ip_network('172.16.0.0/12'),), 'b'),
              ((ip_network('192.168.2.0/24'),), 'envpass')}
        bad, stop = [], threading.Event()

        def writer():
            for i in range(50):
                st.update(a if i % 2 else b)
            stop.set()

        def reader():
            while not stop.is_set():
                s = st.current()
                pair = (tuple(s.cam_nets), s.creds['dahua'][1])
                if pair not in ok:
                    bad.append(pair)
                stop.wait(0.0005)  # yield so the writer is not starved of the GIL
        threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(bad, [])


class LoadSettingsTest(unittest.TestCase):
    def test_load_settings_reads_ephemeral_flag(self):
        self.assertTrue(load_settings([], {'CAM_BRIDGE_SETTINGS_EPHEMERAL': '1'}).settings_ephemeral)
        self.assertFalse(load_settings([], {}).settings_ephemeral)

    def test_load_settings_reads_settings_file_env(self):
        self.assertEqual(load_settings([], {'SETTINGS_FILE': '/x/s.json'}).settings_file, '/x/s.json')
        self.assertIsNone(load_settings([], {}).settings_file)
        self.assertEqual(load_settings(['--settings-file', '/y.json'], {}).settings_file, '/y.json')


if __name__ == '__main__':
    unittest.main()
