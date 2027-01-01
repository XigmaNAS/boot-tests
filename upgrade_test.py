#!/usr/bin/env python3
"""Install an old XigmaNAS release on an empty disk (ZFS, GPT), upgrade it in the WebGUI
with a full .txz and check that it comes back with the new revision and the same settings. Then upload a broken
file and check that the WebGUI says why the upgrade failed (a warning while it does not).
"""
import argparse, html, http.client, json, os, re, shutil, socket, subprocess, sys, time

from boot_test import WebGUI, screenshot, sendkeys

# Answers of the console installer: menu 9, full install on ZFS, one disk, then the defaults.
INSTALLER = ['9 ret', '6 ret', '1 ret', 'spc ret'] + ['ret'] * 7
ERRORS = (OSError, http.client.HTTPException)
# a setting which is not the factory one, it has to survive the upgrade
MARKER = 'boottest-kept'


class Machine:
    def __init__(self, args, outdir):
        self.args, self.outdir = args, outdir
        self.kvm = os.access('/dev/kvm', os.R_OK | os.W_OK)
        self.monitor = '/tmp/qemu-monitor-%d' % os.getpid()
        self.disk = os.path.join(outdir, 'disk.qcow2')
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.qemu = None

    def start(self, cdrom=None):
        cmd = ['qemu-system-x86_64', '-m', str(self.args.memory), '-smp', '2', '-display', 'none', '-vga', 'std',
               '-monitor', 'unix:%s,server,nowait' % self.monitor,
               '-netdev', 'user,id=n0,net=192.168.1.0/24,host=192.168.1.2,dhcpstart=192.168.1.100,'
               'restrict=on,hostfwd=tcp:127.0.0.1:%d-192.168.1.250:80' % self.port,
               '-device', 'e1000,netdev=n0', '-drive', 'if=ide,format=qcow2,file=' + self.disk]
        cmd += ['-accel', 'kvm', '-cpu', 'host'] if self.kvm else ['-accel', 'tcg,thread=multi', '-cpu', 'max']
        cmd += ['-cdrom', cdrom, '-boot', 'd'] if cdrom else ['-boot', 'c']
        self.qemu = subprocess.Popen(cmd)

    def stop(self):
        if self.qemu:
            self.qemu.kill()
            self.qemu.wait()
        if os.path.exists(self.monitor):
            os.remove(self.monitor)

    def shot(self, name):
        screenshot(self.monitor, self.outdir, name)

    def wait_revision(self, revision=None):
        """Wait until the WebGUI accepts the login, and until /etc/prd.revision is <revision> if given."""
        limit = time.time() + (900 if self.kvm else 3600)
        found = ''
        while time.time() < limit and self.qemu.poll() is None:
            try:
                gui = WebGUI(self.port)
                if gui.login():
                    # the page prints the command before its output
                    lines = gui.execute('txtCommand', 'cat /etc/prd.revision').split()
                    found = lines[-1] if lines else ''
                    if found and revision in (None, found):
                        return gui, found
            except ERRORS:
                pass
            time.sleep(20)
        return None, found


def token(page):
    m = re.search(r'name="authtoken"[^>]*value="([^"]+)"|value="([^"]+)"[^>]*name="authtoken"', page)
    return (m.group(1) or m.group(2)) if m else ''


def upload(gui, name, content):
    """Upload a firmware file on System > Firmware Update, return the page which answers."""
    page = gui.request('/system_firmware.php')[2]
    page = gui.request('/system_firmware.php', {'submit': 'enable', 'authtoken': token(page)})[2]
    b = 'XNBOUNDARY'
    part = lambda n, v: ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, n, v)).encode()
    head = ('--%s\r\nContent-Disposition: form-data; name="ulfile"; filename="%s"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n' % (b, name)).encode()
    body = part('authtoken', token(page)) + part('submit', 'upgrade') + head + content + ('\r\n--%s--\r\n' % b).encode()
    c = http.client.HTTPConnection('127.0.0.1', gui.port, timeout=3600)
    try:
        c.request('POST', '/system_firmware.php', body, {
            'Host': '192.168.1.250', 'Content-Type': 'multipart/form-data; boundary=' + b,
            'Cookie': '; '.join('%s=%s' % i for i in gui.cookies.items())})
        return c.getresponse().read().decode('utf-8', 'replace')
    finally:
        c.close()


def text(page):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', page)).split())


def run(machine, args, check):
    revision = lambda path: re.search(r'(\d+)\.(?:iso|txz)$', path).group(1)
    old, new = revision(args.iso), revision(args.firmware_file)
    subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', machine.disk, '24G'], check=True)

    machine.start(cdrom=args.iso)
    gui, _ = machine.wait_revision()
    if not check('the LiveCD of r%s boots' % old, bool(gui)):
        return
    # the WebGUI answers before the menu of the console reads the keyboard
    time.sleep(60 if machine.kvm else 180)
    machine.shot('menu')
    for number, keys in enumerate(INSTALLER):
        sendkeys(machine.monitor, *keys.split())
        time.sleep(25)
        machine.shot('install-%02d' % number)
    time.sleep(150 if machine.kvm else 420)
    machine.shot('install-done')
    machine.stop()
    written = os.path.getsize(machine.disk) // 2**20
    if not check('the installer wrote the disk', written > 300, '(%d MiB)' % written):
        return

    machine.start()
    gui, found = machine.wait_revision()
    machine.shot('installed')
    if not check('the installed system boots r%s' % old, found == old, '(%s)' % (found or 'no WebGUI')):
        return

    gui.execute('txtPHPCommand', 'global $config; $config["system"]["hostname"] = "%s"; write_config();' % MARKER)
    saved = gui.execute('txtCommand', 'grep -c "<hostname>%s</hostname>" /conf/config.xml' % MARKER).split()
    if not check('a changed setting is saved', saved[-1:] == ['1']):
        return

    with open(args.firmware_file, 'rb') as f:
        answer = upload(gui, os.path.basename(args.firmware_file), f.read())
    check('the WebGUI takes the upload', 'firmware' in text(answer).lower())
    time.sleep(60)
    gui, found = machine.wait_revision(new)
    machine.shot('upgraded')
    if not check('upgraded to r%s' % new, bool(gui), '(%s)' % (found or 'no WebGUI')):
        return
    saved = gui.execute('txtCommand', 'grep -c "<hostname>%s</hostname>" /conf/config.xml' % MARKER).split()
    check('the configuration survives the upgrade', saved[-1:] == ['1'])
    name = gui.execute('txtCommand', 'hostname').split()
    check('the setting is applied after the reboot', bool(name) and name[-1].startswith(MARKER), '(%s)' % (name[-1:] or ['?'])[0])

    upload(gui, os.path.basename(args.firmware_file), b'this is not an archive' * 100)
    time.sleep(60)
    shown = 'The last firmware upgrade failed' in text(gui.request('/system_firmware.php')[2])
    check('a broken file: the WebGUI says why it failed', shown, '' if shown else '(no message)', warn=not shown)
    # a lock which stays redirects login.php to the firmware page and back, until a reboot
    login = WebGUI(machine.port).login()
    check('a broken file: a new login still works', login, '' if login else '(redirect loop)', warn=not login)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('iso', help='LiveCD of the release to upgrade from, name ends with .<revision>.iso')
    p.add_argument('firmware_file', help='full .txz to upgrade to, name ends with .<revision>.txz')
    p.add_argument('--memory', type=int, default=4096)
    p.add_argument('--out', default='result')
    args = p.parse_args()
    args.iso, args.firmware_file = os.path.abspath(args.iso), os.path.abspath(args.firmware_file)
    outdir = os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)
    checks, failed = [], []

    def check(name, ok, detail='', warn=False):
        print('%-4s %s %s' % ('WARN' if warn else 'ok' if ok else 'FAIL', name, detail), flush=True)
        checks.append({'name': name, 'ok': ok or warn, 'detail': detail, 'warn': warn})
        if not ok and not warn:
            failed.append(name)
        return ok

    machine = Machine(args, outdir)
    print('accelerator: %s' % ('kvm' if machine.kvm else 'tcg (slow)'), flush=True)
    try:
        run(machine, args, check)
    except ERRORS as error:
        check('the test ran to its end', False, '(%s)' % type(error).__name__)
    finally:
        if failed and machine.qemu and machine.qemu.poll() is None:
            machine.shot('failed')
        machine.stop()
        if os.path.exists(machine.disk):
            os.remove(machine.disk)
    with open(os.path.join(outdir, 'result.json'), 'w') as f:
        json.dump({'image': os.path.basename(args.firmware_file), 'media': 'upgrade', 'firmware': 'bios',
                   'checks': checks}, f, indent=1)
    print('RESULT: %s' % ('FAILED: ' + ', '.join(failed) if failed else 'PASSED'))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
