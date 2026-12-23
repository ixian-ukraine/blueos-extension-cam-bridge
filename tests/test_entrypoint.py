"""entrypoint.sh, run with stub chown / chmod / su-exec so it can be tested as a
normal user: it must never stop the bridge, and must only touch a real folder."""
import os
import shutil
import subprocess
import tempfile
import unittest

ENTRY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'entrypoint.sh')


@unittest.skipUnless(shutil.which('sh'), 'needs /bin/sh')
class EntrypointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = os.path.join(self.tmp, 'bin')
        os.mkdir(self.bin)
        self.log = os.path.join(self.tmp, 'calls.log')
        self.stub('su-exec', 'echo "su-exec $* EPHEMERAL=${CAM_BRIDGE_SETTINGS_EPHEMERAL-}" >> "$LOG"')
        self.stub('chown', 'echo "chown $*" >> "$LOG"; exit ${CHOWN_EXIT:-0}')
        self.stub('chmod', 'echo "chmod $*" >> "$LOG"; exit ${CHOWN_EXIT:-0}')
        self.mountinfo = os.path.join(self.tmp, 'mountinfo')
        open(self.mountinfo, 'w').close()

    def stub(self, name, body):
        p = os.path.join(self.bin, name)
        with open(p, 'w') as f:
            f.write('#!/bin/sh\n' + body + '\n')
        os.chmod(p, 0o755)

    def run_entry(self, settings_file, **env):
        e = dict(os.environ, PATH=self.bin + os.pathsep + os.environ['PATH'], LOG=self.log,
                 MOUNTINFO=self.mountinfo, **env)
        if settings_file is None:
            e.pop('SETTINGS_FILE', None)
        else:
            e['SETTINGS_FILE'] = settings_file
        r = subprocess.run(['sh', ENTRY], env=e, capture_output=True, text=True, timeout=10)
        calls = open(self.log).read().splitlines() if os.path.exists(self.log) else []
        return r, calls

    def test_mounted_folder_is_taken_over_and_bridge_runs(self):
        d = os.path.join(self.tmp, 'cam-bridge')
        with open(self.mountinfo, 'w') as f:
            f.write(f'1234 30 179:2 /usr/blueos/extensions/cam-bridge {d} rw,relatime - ext4 /dev/root rw\n')
        r, calls = self.run_entry(os.path.join(d, 'settings.json'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f'chown -R nobody {d}', calls)
        self.assertEqual(calls[-1], 'su-exec nobody python3 -m cam_bridge EPHEMERAL=')
        self.assertTrue(os.path.isdir(d))

    def test_chown_failure_does_not_stop_the_bridge(self):
        d = os.path.join(self.tmp, 'cam-bridge')
        r, calls = self.run_entry(os.path.join(d, 'settings.json'), CHOWN_EXIT='1')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('cannot', r.stderr)
        self.assertTrue(calls[-1].startswith('su-exec nobody python3 -m cam_bridge'))

    def test_unmounted_folder_flags_ephemeral(self):
        d = os.path.join(self.tmp, 'cam-bridge')
        r, calls = self.run_entry(os.path.join(d, 'settings.json'))
        self.assertEqual(calls[-1], 'su-exec nobody python3 -m cam_bridge EPHEMERAL=1')
        self.assertIn('not a mounted folder', r.stderr)

    def test_odd_paths_touch_nothing(self):
        for path in ('settings.json', '/settings.json', ''):
            with self.subTest(path=path):
                if os.path.exists(self.log):
                    os.unlink(self.log)
                r, calls = self.run_entry(path)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual([c for c in calls if c.startswith(('chown', 'chmod'))], [])
                self.assertTrue(calls[-1].startswith('su-exec nobody python3 -m cam_bridge'))


if __name__ == '__main__':
    unittest.main()
