"""1-Wire temperature sensors (DS18B20...): one com.victronenergy.temperature.w1_<id> device each.

They replace the 1-Wire part of VenusOS-TemperatureService (Rikkert-RS): same class, and the
first sensor asks for device instance 101, the one it had, so its VRM history goes on.
Kept in localsettings under /Settings/Devices/w1_<id>: name, temperature type and offset
(calibration), editable from the GUI (Setup page) like on a native temperature sensor.

Reading a sensor makes it convert (~800 ms at 12 bits): OneWireReader does it in its own thread
and hands the results to the GLib main loop, which alone touches D-Bus.
"""

import logging
import re
import threading
import time

import common
import migrate

log = logging.getLogger('rpimonitor.onewire')

DEFAULT_INSTANCE = 'temperature:101'      # the instance of the former 1-Wire service
READ_INTERVAL_S = 10                      # like the former service
FAMILIES = {'10': 'DS18S20', '22': 'DS1822', '28': 'DS18B20', '3b': 'DS1825', '42': 'DS28EA00'}


def ident(sensor_id):
    """'28-00000036c9eb' -> 'w1_28_00000036c9eb' (D-Bus paths and names allow no '-')."""
    return 'w1_' + re.sub(r'[^A-Za-z0-9_]', '_', sensor_id)


class OneWireDevice(object):
    def __init__(self, sensor_id, bus=None, vedbus_cls=None, settings_cls=None, bus_factory=None, store=None):
        self.sensor_id = sensor_id
        self.ident = ident(sensor_id)
        self.service_name = 'com.victronenergy.temperature.' + self.ident
        self.root = '/Settings/Devices/' + self.ident
        self.bus = bus
        self._classes = (vedbus_cls, settings_cls) if vedbus_cls else None
        self.bus_factory = bus_factory
        self.store = store                  # other packages' settings (migrate.LocalSettingsStore)
        self.svc = None
        self.svc_bus = None
        self.settings = None
        self.instance = None
        self.raw = None             # last temperature read (C, before the offset)
        self.present = False        # listed on the 1-Wire bus

    @property
    def product_name(self):
        return '%s 1-Wire sensor' % FAMILIES.get(self.sensor_id[:2], '1-Wire')

    def settings_spec(self):
        return {
            'instance': [self.root + '/ClassAndVrmInstance', DEFAULT_INSTANCE, 0, 0],
            'name': [self.root + '/CustomName', '', 0, 0],
            'temperature_type': [self.root + '/TemperatureType', common.TEMPERATURE_GENERIC, 0, 6],
            'offset': [self.root + '/Offset', 0.0, -100.0, 100.0],
        }

    def connect(self):
        if self.svc is not None:
            return
        VeDbusService, SettingsDevice = self._classes or common.velib()
        if self.settings is None:
            self.settings = common.FreshSettings(
                SettingsDevice(self.bus, self.settings_spec(), self._setting_changed, timeout=0))
            self._take_over()
        self.instance = common.parse_instance(self.settings['instance'])
        conn = common.new_connection(self.bus_factory)
        try:
            svc = VeDbusService(self.service_name, bus=conn, register=False)
            add = svc.add_path
            add('/Mgmt/ProcessName', common.PROCESS_NAME)
            add('/Mgmt/ProcessVersion', common.VERSION)
            add('/Mgmt/Connection', '1-Wire')
            add('/DeviceInstance', self.instance)
            add('/ProductId', common.PRODUCT_ID, gettextcallback=common.fmt('0x%X'))
            add('/ProductName', self.product_name)
            add('/Serial', self.sensor_id)
            add('/CustomName', str(self.settings['name']), writeable=True,
                onchangecallback=self._writer('name', common.valid_text, str))
            add('/TemperatureType', int(self.settings['temperature_type']), writeable=True,
                onchangecallback=self._writer('temperature_type', common.valid_temperature_type, int),
                gettextcallback=common.choice(common.TEMPERATURE_TYPES))
            add('/Offset', float(self.settings['offset']), writeable=True,
                onchangecallback=self._writer('offset', common.valid_offset, float),
                gettextcallback=common.fmt('%.1fC'))
            for path, value in sorted(self.values().items()):
                add(path, value, gettextcallback=common.fmt('%.1fC') if path == '/Temperature' else None)
            svc.register()
        except Exception:
            common.close_connection(conn)
            raise
        self.svc, self.svc_bus = svc, conn
        log.info('%s published as %s, device instance %d', self.sensor_id, self.service_name, self.instance)

    def _take_over(self):
        """The type and name the sensor had in VenusOS-TemperatureService, if any (once: they are
        removed there)."""
        try:
            store = self.store or migrate.LocalSettingsStore(self.bus)
            ttype, name = migrate.old_temperature_settings(store, migrate.old_onewire_settings(self.sensor_id))
        except Exception:
            log.exception('%s: former settings not taken over', self.sensor_id)
            return
        if ttype is not None:
            self.settings['temperature_type'] = ttype
        if name:
            self.settings['name'] = name

    def values(self):
        ok = self.present and self.raw is not None
        offset = float(self.settings['offset']) if self.settings is not None else 0.0
        return {
            '/Temperature': round(self.raw + offset, 1) if ok else None,
            '/Status': common.STATUS_OK if ok else common.STATUS_DISCONNECTED,
            '/Connected': 1 if self.present else 0,
        }

    def update(self, temperature, present):
        if present != self.present:
            log.info('%s %s', self.sensor_id, 'connected' if present else 'disconnected')
        self.raw, self.present = temperature, present
        self.apply()

    def apply(self):
        if self.svc is None:
            return
        with self.svc as s:
            for path, value in self.values().items():
                if s[path] != value:
                    s[path] = value

    def _writer(self, key, valid, cast):
        def write(path, value):
            if not valid(value):
                log.info('%s: value %r refused', path, value)
                return False
            try:
                self.settings[key] = cast(value)
            except Exception:
                log.exception('%s: cannot save %r', path, value)
                return False
            return True
        return write

    def _setting_changed(self, setting, old, new):
        if self.settings is not None:
            self.settings.signalled(setting)
        if self.svc is None or new is None:
            return
        if setting == 'instance':
            try:
                instance = common.parse_instance(new)
            except (ValueError, IndexError):
                return
            if instance != self.instance:
                self.instance = instance
                self.svc['/DeviceInstance'] = instance
            return
        path = {'name': '/CustomName', 'temperature_type': '/TemperatureType', 'offset': '/Offset'}.get(setting)
        if path is None:
            return
        value = {'name': str, 'temperature_type': int, 'offset': float}[setting](new)
        if self.svc[path] != value:
            self.svc[path] = value
        if setting == 'offset':
            self.apply()


class OneWireManager(object):
    """One device per sensor seen; a sensor that leaves the bus stays, disconnected (like a
    native sensor, and like the former service)."""

    def __init__(self, bus=None, device_factory=None, store=None):
        self.bus = bus
        self.factory = device_factory or (lambda sensor_id: OneWireDevice(sensor_id, bus=bus, store=store))
        self.devices = {}

    def update(self, sensors):
        seen = set()
        for sensor in sensors:
            sid = sensor['id']
            seen.add(sid)
            dev = self.devices.get(sid)
            if dev is None:
                dev = self.devices[sid] = self.factory(sid)
                log.info('1-Wire sensor %s found', sid)
            dev.update(sensor['temperature'], True)
        for sid, dev in self.devices.items():
            if sid not in seen and dev.present:
                dev.update(None, False)
        self.connect_all()

    def connect_all(self):
        for dev in self.devices.values():
            if dev.svc is None:
                try:
                    dev.connect()
                    dev.apply()
                except Exception as e:
                    log.warning('%s not published yet (%s), retrying at the next reading', dev.sensor_id, e)


class OneWireReader(threading.Thread):
    """Reads the sensors every `interval` seconds in its own thread; deliver(result) is called
    from this thread (the caller passes it on with GLib.idle_add)."""

    def __init__(self, read, deliver, interval=READ_INTERVAL_S, monotonic=time.monotonic):
        threading.Thread.__init__(self, name='onewire', daemon=True)
        self.read = read
        self.deliver = deliver
        self.interval = interval
        self.monotonic = monotonic
        self._stop_event = threading.Event()

    def run(self):
        while not self._stop_event.is_set():
            start = self.monotonic()
            try:
                result = self.read()
            except Exception:
                log.exception('1-Wire reading failed')
                result = None
            if result is not None and not self._stop_event.is_set():
                self.deliver(result)
            self._stop_event.wait(max(0.5, self.interval - (self.monotonic() - start)))

    def stop(self):
        self._stop_event.set()
