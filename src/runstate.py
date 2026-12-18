"""The run marker of the service (default /data/conf/rpi-monitor.json), written at once with fsync.

The counters themselves (under-voltages, abrupt shutdowns, boots) live in the Venus OS settings.
This small file only holds what must survive a power cut or be written while Venus OS shuts
down, when localsettings may already be gone (it saves 2 s after a change and quits on SIGTERM
like every service, so a last write could be lost):

  boot_id            kernel boot id of the last run
  clean_stop         True once the service was stopped by SIGTERM. At a reboot or a shutdown,
                     Venus OS stops every service (rc6: svc -d /service/*; rc0: killall5 -15).
                     A boot that finds False followed a power cut, a brown-out reset or a hang.
  last_seen          wall time of the last heartbeat (5 min) or stop
  counted            True once the boot (and an abrupt shutdown before it) is added to the
                     settings counters: a restart before localsettings answered counts it later
  uv_boot            under-voltages of this boot already added to the settings total
  previous_shutdown  'clean' / 'abrupt' / None (unknown: first boot seen)
  last_abrupt_seen   last_seen before the last abrupt shutdown (the power went after it)
  migrated           True once the packages RpiMonitor replaces were taken over (migrate.py)
"""

import json
import logging
import os

log = logging.getLogger('rpimonitor.runstate')

DEFAULT_PATH = '/data/conf/rpi-monitor.json'
FORMAT = 1


def _defaults():
    return {'format': FORMAT, 'boot_id': None, 'clean_stop': False, 'last_seen': None, 'counted': True,
            'uv_boot': 0, 'previous_shutdown': None, 'last_abrupt_seen': None, 'migrated': False}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _sanitize(loaded):
    data = _defaults()
    if isinstance(loaded.get('boot_id'), str):
        data['boot_id'] = loaded['boot_id']
    for key in ('clean_stop', 'counted', 'migrated'):
        if isinstance(loaded.get(key), bool):
            data[key] = loaded[key]
    for key in ('last_seen', 'last_abrupt_seen'):
        if _number(loaded.get(key)):
            data[key] = loaded[key]
    if isinstance(loaded.get('uv_boot'), int) and not isinstance(loaded['uv_boot'], bool) and loaded['uv_boot'] >= 0:
        data['uv_boot'] = loaded['uv_boot']
    if loaded.get('previous_shutdown') in ('clean', 'abrupt'):
        data['previous_shutdown'] = loaded['previous_shutdown']
    return data


class RunState(object):
    def __init__(self, path=DEFAULT_PATH):
        self.path = path
        self.data = self._load()

    def __getitem__(self, key):
        return self.data[key]

    def _load(self):
        try:
            with open(self.path, encoding='utf-8') as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                raise ValueError('not a JSON object')
        except FileNotFoundError:
            return _defaults()
        except (OSError, ValueError) as e:
            log.warning('%s unreadable (%s): starting again', self.path, e)
            try:
                os.replace(self.path, self.path + '.bad')
            except OSError:
                pass
            return _defaults()
        return _sanitize(loaded)

    def save(self):
        tmp = self.path + '.tmp'
        try:
            os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.data, f, indent=1, sort_keys=True)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            return True
        except OSError as e:
            log.warning('cannot write %s: %s', self.path, e)
            return False

    def start(self, boot_id, now):
        """Service start. Returns True on the first start of a new boot."""
        d = self.data
        new_boot = boot_id != d['boot_id']
        if new_boot:
            if d['boot_id'] is not None:
                clean = d['clean_stop']
                d['previous_shutdown'] = 'clean' if clean else 'abrupt'
                if not clean:
                    d['last_abrupt_seen'] = d['last_seen']
            else:
                d['previous_shutdown'] = None
            d['boot_id'] = boot_id
            d['uv_boot'] = 0
            d['counted'] = False
        d['clean_stop'] = False
        d['last_seen'] = now
        self.save()
        return new_boot

    def mark_migrated(self):
        self.data['migrated'] = True
        self.save()

    def mark_counted(self):
        self.data['counted'] = True
        self.save()

    def set_uv_boot(self, value):
        self.data['uv_boot'] = value
        self.save()

    def clear_last_abrupt(self):
        """Counters reset: the time of the last abrupt shutdown goes with them."""
        self.data['last_abrupt_seen'] = None
        self.save()

    def heartbeat(self, now):
        self.data['last_seen'] = now
        self.save()

    def stop(self, now):
        self.data['clean_stop'] = True
        self.data['last_seen'] = now
        self.save()
