import json
import os
import shutil
import tempfile
import unittest

import _path  # noqa: F401
import runstate


class RunStateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='rpimon-state-')
        self.path = os.path.join(self.dir, 'conf', 'rpi-monitor.json')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def load(self):
        return runstate.RunState(self.path)

    def on_disk(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def test_first_start(self):
        st = self.load()
        self.assertTrue(st.start('b1', 1000.0))
        d = self.on_disk()
        self.assertEqual((d['boot_id'], d['previous_shutdown'], d['counted'], d['clean_stop']), ('b1', None, False, False))
        self.assertFalse(os.path.exists(self.path + '.tmp'))

    def test_clean_reboot(self):
        st = self.load()
        st.start('b1', 1000.0)
        st.mark_counted()
        st.stop(2000.0)
        st = self.load()
        self.assertTrue(st.start('b2', 3000.0))
        self.assertEqual((st['previous_shutdown'], st['counted']), ('clean', False))
        self.assertIsNone(st['last_abrupt_seen'])

    def test_power_cut(self):
        st = self.load()
        st.start('b1', 1000.0)
        st.set_uv_boot(2)
        st.heartbeat(1300.0)
        st = self.load()                          # no stop(): the power went away
        self.assertTrue(st.start('b2', 5000.0))
        self.assertEqual((st['previous_shutdown'], st['last_abrupt_seen'], st['uv_boot']), ('abrupt', 1300.0, 0))

    def test_restart_same_boot(self):
        st = self.load()
        st.start('b1', 1000.0)
        st.mark_counted()
        st.set_uv_boot(3)
        st.stop(1500.0)                           # svc -t (package update)
        st = self.load()
        self.assertFalse(st.start('b1', 1600.0))
        self.assertEqual((st['uv_boot'], st['counted'], st['clean_stop']), (3, True, False))

    def test_restart_before_counted(self):
        st = self.load()
        st.start('b1', 1000.0)                    # localsettings never answered
        st = self.load()
        self.assertFalse(st.start('b1', 1100.0))
        self.assertFalse(st['counted'])           # still to be counted

    def test_corrupt_file(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, 'w') as f:
            f.write('{"boot_id": "b1", ')
        with self.assertLogs('rpimonitor.runstate', 'WARNING'):
            st = self.load()
        self.assertIsNone(st['boot_id'])
        self.assertTrue(os.path.exists(self.path + '.bad'))

    def test_wrong_types_ignored(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, 'w') as f:
            json.dump({'boot_id': 5, 'uv_boot': -1, 'clean_stop': 'yes', 'previous_shutdown': 'maybe',
                       'last_seen': True}, f)
        st = self.load()
        self.assertEqual(st.data, runstate._defaults())


if __name__ == '__main__':
    unittest.main()
