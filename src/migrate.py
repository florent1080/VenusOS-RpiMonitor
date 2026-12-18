"""Taking over from the packages RpiMonitor replaces, once, at the first start of the service.

  VenusOS-PiPower (florent1080)       counters in /data/conf/pi-power.json, renamed *.migrated
                                      afterwards; its settings /Settings/Devices/pi_power removed
  VenusOS-TemperatureService          CPU temperature: /Settings/Temperature/1/{TemperatureType,
  (Rikkert-RS)                        CustomName}; 1-Wire sensor 28-xxxxxxxxxxxx:
                                      /Settings/Temperature/xxxxxxxxxxxx/{...}; taken over, removed
Their device instances need nothing: the old services used 100 (CPU) and 101 (first 1-Wire
sensor) without reserving them, and RpiMonitor asks localsettings for the same ones.

PackageManager installs RpiMonitor only once both are uninstalled (packageDependencies), which
leaves their files and settings behind: they are read here.
"""

import json
import logging
import os

log = logging.getLogger('rpimonitor.migrate')

PIPOWER_STATE = '/data/conf/pi-power.json'
PIPOWER_SETTINGS = '/Settings/Devices/pi_power'
OLD_CPU_SETTINGS = '/Settings/Temperature/1'
SETTINGS_SERVICE = 'com.victronenergy.settings'


def old_onewire_settings(sensor_id):
    """'28-00000036c9eb' -> '/Settings/Temperature/00000036c9eb' (VenusOS-TemperatureService)."""
    return '/Settings/Temperature/' + sensor_id.split('-', 1)[-1]


class LocalSettingsStore(object):
    """Reads and removes whole groups of localsettings (settings RpiMonitor does not own)."""

    def __init__(self, bus):
        self.bus = bus

    def get(self, group):
        """{relative path: value} of a group, None when it does not exist."""
        import dbus
        try:
            obj = self.bus.get_object(SETTINGS_SERVICE, group)
            value = obj.GetValue(dbus_interface='com.victronenergy.BusItem')
        except dbus.exceptions.DBusException:
            return None
        if not isinstance(value, dict):
            return None
        out = {}
        for key, v in value.items():
            if isinstance(v, (dbus.Int16, dbus.Int32, dbus.Int64, dbus.UInt16, dbus.UInt32, dbus.Byte)):
                v = int(v)
            elif isinstance(v, dbus.Double):
                v = float(v)
            elif isinstance(v, dbus.String):
                v = str(v)
            out[str(key)] = v
        return out

    def remove(self, group, keys):
        if not keys:
            return
        obj = self.bus.get_object(SETTINGS_SERVICE, group)
        obj.RemoveSettings(sorted(keys), dbus_interface='com.victronenergy.Settings')


def pipower_counts(path, boot_id):
    """What VenusOS-PiPower counted, minus what RpiMonitor counts again itself: the boot running
    now (PiPower counted it too) and its under-voltages (RpiMonitor finds them in the kernel log).
    None when there is no (readable) file."""
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    def count(key):
        value = data.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    same_boot = data.get('boot_id') == boot_id
    last = data.get('last_abrupt_seen')
    return {
        'uv_total': max(0, count('uv_events') - (count('uv_events_boot') if same_boot else 0)),
        'abrupt': count('abrupt_shutdowns'),
        'boots': max(0, count('boots') - (1 if same_boot else 0)),
        'last_abrupt_seen': last if isinstance(last, (int, float)) and not isinstance(last, bool) else None,
    }


def retire_pipower_state(path):
    try:
        os.replace(path, path + '.migrated')
    except OSError as e:
        log.warning('cannot rename %s: %s', path, e)


def valid_type(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 6


def old_temperature_settings(store, group):
    """(TemperatureType or None, CustomName or None) of a VenusOS-TemperatureService sensor, and
    removes them. (None, None) when there is nothing to take over."""
    old = store.get(group)
    if not old:
        return None, None
    ttype = old.get('TemperatureType')
    name = old.get('CustomName')
    store.remove(group, list(old))
    log.info('settings of VenusOS-TemperatureService taken over from %s', group)
    return (ttype if valid_type(ttype) else None), (name if isinstance(name, str) and name else None)
