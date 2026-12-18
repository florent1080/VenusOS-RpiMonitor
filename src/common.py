"""What the D-Bus devices of RpiMonitor share: velib, the Generic Input API, value texts."""

import logging
import sys
import time

log = logging.getLogger('rpimonitor')

VERSION = '1.0'
PROCESS_NAME = 'dbus-rpi-monitor'
PRODUCT_ID = 0xFFFF            # 1-Wire sensors: no product id (0xFFFF = none); the Pi has its own
VELIB = '/opt/victronenergy/dbus-systemcalc-py/ext/velib_python'

# /TemperatureType of a temperature service (gui-v2 VenusOS.Temperature_DeviceType_*)
TEMPERATURE_TYPES = {0: 'Battery', 1: 'Fridge', 2: 'Generic', 3: 'Room', 4: 'Outdoor', 5: 'Water heater',
                     6: 'Freezer'}
TEMPERATURE_GENERIC = 2
# /Status of a temperature service
STATUS_OK, STATUS_DISCONNECTED, STATUS_UNKNOWN = 0, 1, 4

# Generic Input API (gui-v2 1.3.22, Venus OS v3.85): indicator types and "show controls" values
DISCRETE, VALUE, RANGED, TEMPERATURE = 0, 1, 2, 3
TYPE_TEXT = {DISCRETE: 'Discrete', VALUE: 'Value', RANGED: 'Value with range', TEMPERATURE: 'Temperature'}
SHOW_UI_TEXT = {0: 'Hidden', 1: 'All UIs', 2: 'GX device', 4: 'VRM'}
NAME_MAX_BYTES = 32            # Settings/CustomName and Settings/Group: 32 bytes of UTF-8


def velib():
    """VeDbusService and SettingsDevice from the copy of velib_python shipped with Venus OS."""
    if VELIB not in sys.path:
        sys.path.insert(1, VELIB)
    from settingsdevice import SettingsDevice
    from vedbus import VeDbusService
    return VeDbusService, SettingsDevice


def new_connection(bus_factory=None):
    """A private system bus connection: velib exports '/' on it, so each service needs its own,
    and a retry after a failure starts clean."""
    if bus_factory is not None:
        return bus_factory()
    import dbus
    return dbus.SystemBus(private=True)


def close_connection(conn):
    try:
        conn.close()
    except Exception as e:
        log.debug('closing a D-Bus connection: %s', e)


def parse_instance(value):
    return int(str(value).split(':')[1])


class FreshSettings(object):
    """velib's SettingsDevice (Venus OS v3.85) keeps returning the old value of a setting until
    localsettings signals the change back. This wrapper returns what was written meanwhile;
    signalled(key) is called from the change callback."""

    def __init__(self, settings):
        self.settings = settings
        self.written = {}

    def __getitem__(self, key):
        if key in self.written:
            return self.written[key]
        return self.settings[key]

    def __setitem__(self, key, value):
        self.settings[key] = value
        self.written[key] = value

    def signalled(self, key):
        self.written.pop(key, None)

    def __getattr__(self, name):
        return getattr(self.settings, name)


def plain(value):
    """D-Bus friendly value: bool -> int; None stays None (velib publishes it as invalid)."""
    if isinstance(value, bool):
        return int(value)
    return value


# ------------------------------------------------------------ GetText callbacks ----

def fmt(pattern):
    def text(path, value):
        if value is None or value == []:
            return '---'
        try:
            return pattern % value
        except (TypeError, ValueError):
            return str(value)
    return text


def utc(path, value):
    if value is None or value == []:
        return '---'
    return time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(value))


def choice(table):
    def text(path, value):
        if value is None or value == []:
            return '---'
        return table.get(value, str(value))
    return text


def show_ui(path, value):
    if value in SHOW_UI_TEXT:
        return SHOW_UI_TEXT[value]
    return ', '.join(SHOW_UI_TEXT[b] for b in (2, 4) if value & b) or str(value)


# ---------------------------------------------------------- GUI write validation ----

def valid_text(value):
    return isinstance(value, str) and len(value.encode('utf-8')) <= NAME_MAX_BYTES


def valid_show(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= int(value) <= 15


def valid_temperature_type(value):
    return isinstance(value, int) and not isinstance(value, bool) and value in TEMPERATURE_TYPES


def valid_offset(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and -100 <= value <= 100
