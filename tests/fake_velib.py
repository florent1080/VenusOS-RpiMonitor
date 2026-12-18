"""Stand-ins for velib's VeDbusService and SettingsDevice, close to the real API
(Venus OS 3.85: dbus-systemcalc-py/ext/velib_python), so the service runs without D-Bus."""


class FakeBus(object):
    """The system bus as one connection sees it, plus what all connections share."""

    def __init__(self, system=None):
        self.system = system or self
        if system is None:
            self.names = {}             # service name -> FakeVeDbusService (registered)
            self.settings = {}          # setting path -> value
            self.fail_settings = False
            self.connections = []
            self.delay_signals = False      # True: like velib 3.85, a write is seen once signalled
            self.pending = []               # (settings device, key, old, value) not signalled yet
        self.has_root = False           # velib exports '/' once per connection
        self.closed = False

    def connection(self):
        c = FakeBus(system=self.system)
        self.system.connections.append(c)
        return c

    def close(self):
        self.closed = True

    def deliver_signals(self):
        pending, self.system.pending[:] = list(self.system.pending), []
        for device, key, old, value in pending:
            device.cache[key] = value
            device.callback(key, old, value)

    def __getattr__(self, name):
        if name in ('names', 'settings', 'fail_settings', 'connections', 'delay_signals', 'pending'):
            return getattr(self.system, name)
        raise AttributeError(name)


class FakeStore(object):
    """migrate.LocalSettingsStore over the fake localsettings."""

    def __init__(self, bus):
        self.bus = bus

    def get(self, group):
        prefix = group + '/'
        out = dict((p[len(prefix):], v) for p, v in self.bus.settings.items() if p.startswith(prefix))
        return out or None

    def remove(self, group, keys):
        for key in keys:
            self.bus.settings.pop(group + '/' + key, None)


class FakeVeDbusService(object):
    def __init__(self, servicename, bus=None, register=None):
        assert register is False, 'use register=False then register()'
        if bus.has_root:
            raise KeyError("Can't register the object-path handler for '/': there is already a handler")
        bus.has_root = True
        self.name = servicename
        self.bus = bus
        self.paths = {}
        self.text = {}
        self.writeable = {}             # path -> onchangecallback
        self.registered = False
        self.flushes = []               # one entry per "with service as s" block

    def add_path(self, path, value, description='', writeable=False, onchangecallback=None,
                 gettextcallback=None, valuetype=None, itemtype=None):
        assert not self.registered, 'paths are added before register()'
        assert path not in self.paths, 'path added twice: %s' % path
        self.paths[path] = value
        self.text[path] = gettextcallback
        if writeable:
            self.writeable[path] = onchangecallback

    def set_from_gui(self, path, value):
        """What a SetValue does in velib: refused when not writeable; the value it already has is
        accepted without calling the onchangecallback; otherwise refused when the
        onchangecallback returns False, stored when not. Returns True when accepted."""
        if path not in self.writeable:
            return False
        if self.paths[path] == value and type(self.paths[path]) is type(value):
            return True
        cb = self.writeable[path]
        if cb is not None and not cb(path, value):
            return False
        self.paths[path] = value
        return True

    def register(self):
        assert '/DeviceInstance' in self.paths, '/DeviceInstance before register() (dbus-api)'
        assert self.name not in self.bus.names, 'name already taken'
        self.registered = True
        self.bus.names[self.name] = self

    def gettext(self, path):
        cb = self.text.get(path)
        value = self.paths[path]
        return cb(path, value) if cb else str(value)

    def __getitem__(self, path):
        return self.paths[path]

    def __setitem__(self, path, value):
        assert path in self.paths, 'unknown path %s' % path
        self.paths[path] = value

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.flushes.append(dict(self.paths))


class FakeSettingsDevice(object):
    """localsettings: AddSetting never changes an existing value; ClassAndVrmInstance takes the
    first free instance of the class at or above the requested one. A write goes to localsettings,
    which signals the change back (eventCallback), as with the real SettingsDevice."""

    def __init__(self, bus, supportedSettings, eventCallback, name='com.victronenergy.settings', timeout=0):
        if bus.fail_settings:
            raise Exception('The settings service com.victronenergy.settings does not exist!')
        self.bus = bus
        self.callback = eventCallback
        self.map = {}
        self.cache = {}                     # what get_value() returns
        self.spec = supportedSettings
        for key, (path, default, _min, _max) in supportedSettings.items():
            self.map[key] = path
            if path in bus.settings:
                continue
            if path.endswith('/ClassAndVrmInstance'):
                cls, inst = default.split(':')
                inst = int(inst)
                taken = set(v for p, v in bus.settings.items() if p.endswith('/ClassAndVrmInstance'))
                while '%s:%d' % (cls, inst) in taken:
                    inst += 1
                bus.settings[path] = '%s:%d' % (cls, inst)
            else:
                bus.settings[path] = default

    def __getitem__(self, key):
        if key in self.cache:
            return self.cache[key]
        return self.bus.settings[self.map[key]]

    def __setitem__(self, key, value):
        self.change(key, value)

    def change(self, key, value):
        """A write from us or from elsewhere (GUI settings page, dbus-spy...)."""
        old = self[key]
        self.bus.settings[self.map[key]] = value
        if self.bus.delay_signals:
            self.cache.setdefault(key, old)          # reads keep the old value until the signal
            self.bus.pending.append((self, key, old, value))
            return
        self.cache.pop(key, None)
        self.callback(key, old, value)
