import threading
import unittest

import _path  # noqa: F401
import fake_velib
import onewire


class OneWireTests(unittest.TestCase):
    def setUp(self):
        self.bus = fake_velib.FakeBus()
        self.manager = onewire.OneWireManager(bus=self.bus, device_factory=self.make)

    def make(self, sensor_id):
        return onewire.OneWireDevice(sensor_id, bus=self.bus, vedbus_cls=fake_velib.FakeVeDbusService,
                                     settings_cls=fake_velib.FakeSettingsDevice, bus_factory=self.bus.connection,
                                     store=fake_velib.FakeStore(self.bus))

    def svc(self, sensor_id='28-00000036c9eb'):
        return self.bus.names['com.victronenergy.temperature.' + onewire.ident(sensor_id)]

    def test_sensor_published_with_former_instance(self):
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 15.94}])
        svc = self.svc()
        self.assertEqual(svc['/DeviceInstance'], 101)
        self.assertEqual(svc['/ProductName'], 'DS18B20 1-Wire sensor')
        self.assertEqual(svc['/Serial'], '28-00000036c9eb')
        self.assertEqual(svc['/Temperature'], 15.9)
        self.assertEqual((svc['/Status'], svc['/Connected']), (0, 1))
        self.assertEqual(svc['/TemperatureType'], 2)
        self.assertEqual(self.bus.settings['/Settings/Devices/w1_28_00000036c9eb/ClassAndVrmInstance'],
                         'temperature:101')

    def test_second_sensor_gets_a_free_instance(self):
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 15.9},
                             {'id': '28-0000000aaaaa', 'family': '28', 'temperature': 20.0}])
        self.assertEqual({self.svc()['/DeviceInstance'], self.svc('28-0000000aaaaa')['/DeviceInstance']},
                         {101, 102})

    def test_disconnect_and_back(self):
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 15.9}])
        self.manager.update([])
        svc = self.svc()
        self.assertEqual((svc['/Temperature'], svc['/Status'], svc['/Connected']), (None, 1, 0))
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 16.1}])
        self.assertEqual((svc['/Temperature'], svc['/Status'], svc['/Connected']), (16.1, 0, 1))

    def test_unreadable_sensor(self):
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': None}])
        svc = self.svc()
        self.assertEqual((svc['/Temperature'], svc['/Status'], svc['/Connected']), (None, 1, 1))

    def test_gui_settings_and_offset(self):
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 15.94}])
        svc = self.svc()
        self.assertTrue(svc.set_from_gui('/CustomName', 'Electrical cabinet'))
        self.assertTrue(svc.set_from_gui('/TemperatureType', 3))
        self.assertTrue(svc.set_from_gui('/Offset', -0.5))
        self.assertFalse(svc.set_from_gui('/Offset', 500))
        root = '/Settings/Devices/w1_28_00000036c9eb/'
        self.assertEqual((self.bus.settings[root + 'CustomName'], self.bus.settings[root + 'TemperatureType'],
                          self.bus.settings[root + 'Offset']), ('Electrical cabinet', 3, -0.5))
        self.assertEqual(svc['/Temperature'], 15.4)                         # offset applied at once

    def test_localsettings_late(self):
        self.bus.fail_settings = True
        with self.assertLogs('rpimonitor.onewire', 'WARNING'):
            self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 15.9}])
        self.assertEqual(self.bus.names, {})
        self.bus.fail_settings = False
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 16.0}])
        self.assertEqual(self.svc()['/Temperature'], 16.0)

    def test_takes_over_the_former_settings(self):
        old = '/Settings/Temperature/00000036c9eb/'
        self.bus.settings[old + 'TemperatureType'] = 3
        self.bus.settings[old + 'CustomName'] = 'Coffret'
        self.bus.delay_signals = True                                       # like velib 3.85
        self.manager.update([{'id': '28-00000036c9eb', 'family': '28', 'temperature': 15.9}])
        svc = self.svc()
        self.assertEqual((svc['/TemperatureType'], svc['/CustomName']), (3, 'Coffret'))
        self.assertFalse(any(p.startswith(old) for p in self.bus.settings))  # removed there
        self.bus.deliver_signals()
        self.assertEqual(self.bus.settings['/Settings/Devices/w1_28_00000036c9eb/TemperatureType'], 3)

    def test_reader_thread(self):
        results = []
        done = threading.Event()

        def deliver(r):
            results.append(r)
            if len(results) >= 2:
                done.set()
        reader = onewire.OneWireReader(lambda: [{'id': 'x'}], deliver, interval=0.01)
        reader.start()
        self.assertTrue(done.wait(5))
        reader.stop()
        reader.join(5)
        self.assertFalse(reader.is_alive())

    def test_reader_survives_errors(self):
        calls = []
        done = threading.Event()

        def read():
            calls.append(1)
            if len(calls) == 1:
                raise OSError(5, 'EIO')
            done.set()
            return []
        reader = onewire.OneWireReader(read, lambda r: None, interval=0.01)
        with self.assertLogs('rpimonitor.onewire', 'ERROR'):
            reader.start()
            self.assertTrue(done.wait(5))
        reader.stop()
        reader.join(5)


if __name__ == '__main__':
    unittest.main()
