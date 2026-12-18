#!/usr/bin/python3 -u
"""VenusOS-RpiMonitor: the Raspberry Pi running Venus OS as one device on D-Bus ("Raspberry Pi 5"),
plus its 1-Wire temperature sensors.

  main.py [--state PATH] [--no-onewire] [--log-level LEVEL]   run the service (runit)
  main.py --print [--seconds N] [--no-onewire]                 JSON snapshot, no D-Bus
"""

import argparse
import json
import logging
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import collector  # noqa: E402
import common  # noqa: E402
import onewire  # noqa: E402
import rpi_device  # noqa: E402
import runstate  # noqa: E402
import sources  # noqa: E402

log = logging.getLogger('rpimonitor')

SAMPLE_MS = 1000           # under-voltage alarm, get_throttled, 5 V input
PUBLISH_S = 30             # everything else (D-Bus only signals what changed)
HEARTBEAT_S = 300          # last seen alive, kernel log reconciliation
CONNECT_RETRY_S = 5


def print_snapshot(seconds, read_onewire):
    col = collector.Collector(sources.PiSources())
    t0 = time.monotonic()
    col.sample()
    while time.monotonic() - t0 < seconds:
        time.sleep(1.0)
        col.sample()
    col.check_kernel(force=True)
    snap = col.snapshot(onewire=read_onewire)
    snap['collector_version'] = common.VERSION
    json.dump(snap, sys.stdout, indent=1, ensure_ascii=False)
    sys.stdout.write('\n')


def guarded(name, fn):
    """GLib timer callback that survives an exception (logged) and keeps repeating."""
    def run():
        try:
            fn()
        except Exception:
            log.exception('%s failed', name)
        return True
    return run


def run_service(state_path, read_onewire):
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    DBusGMainLoop(set_as_default=True)

    log.info('VenusOS-RpiMonitor %s starting', common.VERSION)
    bus = dbus.SystemBus()
    src = sources.PiSources()
    col = collector.Collector(src)
    device = rpi_device.RpiDevice(col, runstate.RunState(state_path), bus=bus)
    device.begin()
    mainloop = GLib.MainLoop()

    # Sampling starts at once: an under-voltage while waiting for localsettings is still counted
    def sample():
        if col.sample():
            device.alarm_changed()
    GLib.timeout_add(SAMPLE_MS, guarded('sample', sample))
    GLib.timeout_add_seconds(PUBLISH_S, guarded('publish', device.publish))
    GLib.timeout_add_seconds(HEARTBEAT_S, guarded('heartbeat', device.heartbeat))

    def connect():
        try:
            device.connect()
        except Exception as e:
            log.warning('Raspberry Pi device not published yet (%s), retrying in %d s', e, CONNECT_RETRY_S)
            return True
        return False
    if connect():
        GLib.timeout_add_seconds(CONNECT_RETRY_S, connect)

    reader = None
    if read_onewire:
        manager = onewire.OneWireManager(bus=bus)

        def deliver(sensors):
            def update():
                try:
                    manager.update(sensors)
                except Exception:
                    log.exception('1-Wire update failed')
                return False
            GLib.idle_add(update)
        reader = onewire.OneWireReader(src.onewire, deliver)
        reader.start()

    def on_signal():
        device.stop()
        if reader is not None:
            reader.stop()
        mainloop.quit()
        return False
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, sig, on_signal)

    mainloop.run()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='VenusOS-RpiMonitor ' + common.VERSION)
    parser.add_argument('--print', action='store_true', dest='print_only',
                        help='print a JSON snapshot and exit (no D-Bus)')
    parser.add_argument('--seconds', type=float, default=3.0,
                        help='with --print: sample the fast sources this long first (default 3)')
    parser.add_argument('--no-onewire', action='store_true', help='leave the 1-Wire sensors alone')
    parser.add_argument('--state', default=runstate.DEFAULT_PATH, help='run marker file (%(default)s)')
    parser.add_argument('--log-level', default=None, help='default: WARNING with --print, INFO otherwise')
    args = parser.parse_args(argv)
    level = args.log_level or ('WARNING' if args.print_only else 'INFO')
    # multilog adds the timestamps
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format='%(levelname)s %(name)s: %(message)s')
    if args.print_only:
        print_snapshot(args.seconds, not args.no_onewire)
        return 0
    return run_service(args.state, not args.no_onewire)


if __name__ == '__main__':
    sys.exit(main())
