#!/usr/bin/env python3
"""Builds gui-v2/RpiMonitor.json, the gui-v2 plugin of this package, from gui-v2/RpiMonitor/.

The plugin is the "Maintenance" page under Settings > Devices > Raspberry Pi 5. The setup script
installs the built file; building is only needed after changing the page or its translations.

Needs, on the PC (a GX device has no Qt tools unless it runs a Large image):
  - gui-v2's plugin compiler, gui-v2-plugin-compiler.py, of the gui-v2 version the page is written
    for: /opt/victronenergy/gui-v2/ on the GX device, or tools/ in
    https://github.com/victronenergy/gui-v2 at tag v1.3.22 (Venus OS v3.85);
  - Qt's lupdate, lrelease and rcc: on the PATH, or in the directory given with --qt-bin, for
    example the PySide6 package directory after "pip install PySide6-Essentials".

    python gui-v2/build.py --compiler <path>/gui-v2-plugin-compiler.py [--qt-bin <dir>]

The compiler writes its intermediate files next to the sources, so it runs on a temporary copy.
lupdate refreshes the source locations in the .ts files: those are copied back.
"""

import argparse
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'src'))

import common  # noqa: E402
import rpi_device  # noqa: E402

NAME = 'RpiMonitor'                        # plugin name = source directory = /data/apps/*/<NAME>
PAGE = 'RpiMonitor_PageMaintenance.qml'
TITLE = 'rpimonitor_maintenance'           # translation id of the entry on the device page
MIN_GUI = 'v1.3.22'                        # the version it was written and tested for
MAX_GUI = 'v1.4.2'                         # 1.4.3 has a new plugin API and would refuse the page


def check(path):
    """Sanity checks of the built file; returns a one-line summary."""
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    rcc = base64.b64decode(data['resource'])
    if rcc[:4] != b'qres':
        raise SystemExit('not a Qt resource file')
    rcc_version = struct.unpack('>I', rcc[4:8])[0]
    if rcc_version > 3:
        # Qt 6.8 (Venus OS v3.85) reads the formats 1 to 3
        raise SystemExit('rcc format %d: too new for gui-v2 1.3 (use an rcc of Qt 6.8, or --format-version 3)'
                         % rcc_version)
    wanted = {'qrc:/%s/%s_%s.qm' % (NAME, NAME, lang) for lang in ('en', 'fr')}
    if not wanted <= set(data['translations']):
        raise SystemExit('translations missing: %s' % sorted(wanted - set(data['translations'])))
    (integration,) = data['integrations']
    expected = {'type': 2, 'productId': '0x%X' % rpi_device.PRODUCT_ID,
                'url': 'qrc:/%s/%s' % (NAME, PAGE), 'title': TITLE}
    if integration != expected:
        raise SystemExit('unexpected integration %r' % integration)
    return '%s %s, gui-v2 %s to %s, product id %s, rcc format %d, %d bytes' % (
        data['name'], data['version'], data['minRequiredVersion'], data['maxRequiredVersion'],
        integration['productId'], rcc_version, os.path.getsize(path))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--compiler', required=True, help='gui-v2-plugin-compiler.py')
    parser.add_argument('--qt-bin', help='directory of lupdate, lrelease and rcc')
    args = parser.parse_args()

    env = dict(os.environ)
    if args.qt_bin:
        env['PATH'] = os.path.abspath(args.qt_bin) + os.pathsep + env.get('PATH', '')
    for tool in ('lupdate', 'lrelease', 'rcc'):
        if not shutil.which(tool, path=env['PATH']):
            raise SystemExit('%s not found (PATH or --qt-bin)' % tool)

    src = os.path.join(HERE, NAME)
    out = os.path.join(HERE, NAME + '.json')
    with tempfile.TemporaryDirectory(prefix='rpimonitor-plugin-') as tmp:
        work = os.path.join(tmp, NAME)
        shutil.copytree(src, work)
        subprocess.run([sys.executable, os.path.abspath(args.compiler),
                        '--name', NAME, '--version', common.VERSION,
                        '--min-required-version', MIN_GUI, '--max-required-version', MAX_GUI,
                        '--devicelist', '0x%X' % rpi_device.PRODUCT_ID, PAGE, TITLE],
                       cwd=work, env=env, check=True)
        built = os.path.join(work, NAME + '.json')
        if not os.path.exists(built):
            raise SystemExit('the compiler wrote no %s.json' % NAME)
        print(check(built))
        with open(built, 'rb') as f:
            data = f.read().replace(b'\r\n', b'\n')     # the compiler writes text mode (CRLF on Windows)
        with open(out, 'wb') as f:
            f.write(data)
        for name in os.listdir(work):
            if name.endswith('.ts'):
                shutil.copyfile(os.path.join(work, name), os.path.join(src, name))
    print('written', out)


if __name__ == '__main__':
    main()
