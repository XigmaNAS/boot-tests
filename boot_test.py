#!/usr/bin/env python3
"""Boot a XigmaNAS image in QEMU and check that the WebGUI answers.

The guest gets a private user mode network 192.168.1.0/24 without any access to the
outside, so XigmaNAS answers on its factory address 192.168.1.250.
"""
import argparse, html, http.client, json, os, re, socket, struct, subprocess, sys, time, urllib.parse, zlib

REMOVED_PAGES = ['services_wireguard.php', 'services_ntpd.php', 'webterminal.php']


def qemu_command(args, monitor, port):
    kvm = os.access('/dev/kvm', os.R_OK | os.W_OK)
    cmd = ['qemu-system-x86_64', '-m', str(args.memory), '-smp', '2', '-display', 'none',
           '-vga', 'std', '-monitor', 'unix:%s,server,nowait' % monitor,
           '-netdev', 'user,id=n0,net=192.168.1.0/24,host=192.168.1.2,dhcpstart=192.168.1.100,'
           'restrict=on,hostfwd=tcp:127.0.0.1:%d-192.168.1.250:80' % port,
           '-device', 'e1000,netdev=n0']
    cmd += ['-accel', 'kvm', '-cpu', 'host'] if kvm else ['-accel', 'tcg,thread=multi', '-cpu', 'max']
    if args.firmware == 'uefi':
        cmd += ['-bios', args.ovmf]
    if args.media == 'cdrom':
        cmd += ['-cdrom', args.image, '-boot', 'd']
    else:
        cmd += ['-drive', 'if=none,id=d0,format=raw,snapshot=on,file=' + args.image,
                '-device', 'usb-ehci,id=usb', '-device', 'usb-storage,bus=usb.0,drive=d0,bootindex=0']
    return cmd, kvm


def write_png(ppm, png):
    """Turn the binary PPM of QEMU into a PNG with the standard library only."""
    with open(ppm, 'rb') as f:
        data = f.read()
    fields, pos = [], 0
    while len(fields) < 4:
        end = data.index(b'\n', pos)
        line = data[pos:end]
        pos = end + 1
        if not line.startswith(b'#'):
            fields += line.split()
    width, height = int(fields[1]), int(fields[2])
    rows = b''.join(b'\0' + data[pos + y * width * 3:pos + (y + 1) * width * 3] for y in range(height))

    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

    with open(png, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def screenshot(monitor, outdir, name):
    ppm = os.path.join(outdir, name + '.ppm')
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(20)
            s.connect(monitor)
            s.sendall(('screendump %s\n' % ppm).encode())
            # an emulated machine can need some seconds to write the file
            for _ in range(30):
                time.sleep(1)
                if os.path.exists(ppm) and os.path.getsize(ppm) > 0:
                    break
            time.sleep(1)
        write_png(ppm, os.path.join(outdir, name + '.png'))
        os.remove(ppm)
    except (OSError, ValueError, IndexError) as error:
        print('no screenshot: %s' % error)


def get(port, path):
    """Status, Location header and body of one request, redirects are not followed."""
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=90)
    try:
        c.request('GET', path, headers={'Host': '192.168.1.250'})
        r = c.getresponse()
        return r.status, r.getheader('Location', ''), r.read().decode('utf-8', 'replace')
    finally:
        c.close()


def sendkeys(monitor, *keys):
    """Type on the console of the guest."""
    for key in keys:
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(20)
                s.connect(monitor)
                s.sendall(('sendkey %s\n' % key).encode())
                time.sleep(1)
        except OSError as error:
            print('cannot type: %s' % error)


def screen_text(monitor):
    """The text on the console: it is in VGA text mode, so the video memory holds the characters."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(20)
            s.connect(monitor)
            answer = b''
            for line in (None, b'xp /4000bx 0xb8000\n'):
                if line:
                    s.sendall(line)
                    answer = b''
                while not answer.endswith(b'(qemu) '):
                    chunk = s.recv(65536)
                    if not chunk:
                        return ''
                    answer += chunk
    except OSError:
        return ''
    cells = [int(value, 16) for row in answer.decode(errors='replace').splitlines()
             if re.match(r'[0-9a-f]{16}:', row) for value in row.split(':', 1)[1].split()]
    rows = (bytes(cells[start:start + 160:2]).decode('cp437') for start in range(0, len(cells), 160))
    return '\n'.join(''.join(c if c.isprintable() else ' ' for c in row).rstrip() for row in rows)


def wait_screen(monitor, pattern, timeout):
    """(True, text) as soon as the console shows <pattern>, else (False, the last text)."""
    limit = time.time() + timeout
    while True:
        text = screen_text(monitor)
        if re.search(pattern, text):
            return True, text
        if time.time() > limit:
            return False, text
        time.sleep(2)


class WebGUI:
    """A logged in administrator, with the factory password of XigmaNAS."""

    def __init__(self, port):
        self.port, self.cookies = port, {}

    def request(self, path, form=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=180)
        headers = {'Host': '192.168.1.250'}
        if self.cookies:
            headers['Cookie'] = '; '.join('%s=%s' % item for item in self.cookies.items())
        if form is not None:
            form = urllib.parse.urlencode(form)
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        try:
            c.request('GET' if form is None else 'POST', path, form, headers)
            r = c.getresponse()
            for name, value in r.getheaders():
                if name.lower() == 'set-cookie':
                    cookie, _, content = value.split(';')[0].partition('=')
                    self.cookies[cookie] = content
            return r.status, r.getheader('Location', ''), r.read().decode('utf-8', 'replace')
        finally:
            c.close()

    def login(self):
        self.cookies = {}
        status, location, _ = self.request('/login.php', {'username': 'admin', 'password': 'xigmanas'})
        return status == 302 and 'index.php' in location

    def execute(self, field, value):
        """Run a shell or PHP command on the page Tools > Command, return what it prints."""
        page = self.request('/exec.php')[2]
        token = re.search(r'name="authtoken"[^>]*value="([^"]+)"|value="([^"]+)"[^>]*name="authtoken"', page)
        if not token:
            return ''
        form = {field: value, 'authtoken': token.group(1) or token.group(2), 'submit': 'Execute'}
        output = re.search(r'<pre class="cmdoutput">(.*?)</pre>', self.request('/exec.php', form)[2], re.S)
        return html.unescape(output.group(1)) if output else ''


PHP_LOG = '/tmp/php_errors.log'


def record_php_errors(gui, monitor):
    """XigmaNAS neither shows nor logs PHP errors: switch the log on in the test machine only.

    A warning is raised on purpose, the check is only worth something when it arrives.
    """
    gui.execute('txtCommand', "printf 'log_errors = on\\nerror_log = %s\\n' >> /usr/local/etc/php.ini" % PHP_LOG)
    for _ in range(3):
        sendkeys(monitor, 'ret', '1', '1', 'ret')   # console menu: 11) Restart WebGUI
        time.sleep(45)
        try:
            if gui.login():
                gui.execute('txtPHPCommand', 'trigger_error("boot-test-canary", E_USER_WARNING);')
                if 'boot-test-canary' in gui.execute('txtCommand', 'cat ' + PHP_LOG):
                    return True
        except (OSError, http.client.HTTPException):
            pass
    return False


def visit_pages(gui):
    """Open every page which is linked, without parameters and without sending a form."""
    seen, todo, broken = set(), ['index.php'], []
    while todo:
        name = todo.pop(0)
        if name in seen or name == 'logout.php':
            continue
        seen.add(name)
        try:
            status, location, page = gui.request('/' + name)
        except (OSError, http.client.HTTPException) as error:
            broken.append('%s (%s)' % (name, type(error).__name__))
            continue
        if status >= 400 or (status == 200 and '<html' in page and '</html>' not in page):
            broken.append('%s (%d)' % (name, status))
        if status == 302 and 'login.php' in location:
            broken.append('%s (session lost)' % name)
            gui.login()
        todo += [n for n in re.findall(r'href="/?([A-Za-z0-9_-]+\.php)"', page) if n not in seen]
    return seen, broken


def check_webgui(port, monitor, image, check):
    gui = WebGUI(port)
    ok = gui.login()
    check('login with the factory password', ok)
    if not ok:
        return
    page = gui.request('/index.php')[2]
    shown = re.search(r'<strong>(\d+(?:\.\d+)+)[^<]*</strong>\s*\(\D*?(\d+)\)', page)
    shown = '.'.join(shown.groups()) if shown else 'not found'
    expected = re.search(r'-(\d+(?:\.\d+){4})\.(?:iso|img)$', image)
    if expected:
        check('version and revision of the release', shown == expected.group(1), '(%s)' % shown)
    logged = record_php_errors(gui, monitor)
    check('PHP errors are recorded', logged)
    seen, broken = visit_pages(gui)
    check('all pages open (%d)' % len(seen), len(seen) > 50 and not broken, ' '.join(broken[:10]))
    if not logged:
        return
    log = gui.execute('txtCommand', 'cat ' + PHP_LOG)
    messages = sorted({re.sub(r'^\[[^]]*\] ', '', line) for line in log.splitlines()
                       if re.search(r'\] PHP ', line) and 'boot-test-canary' not in line})
    fatal = [m for m in messages if re.match(r'PHP (Fatal|Parse|Recoverable|Catchable)', m)]
    check('no fatal PHP error', not fatal, '; '.join(fatal[:5]))
    for message in [m for m in messages if m not in fatal][:30]:
        check('does not fail the test', True, message, warn=True)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('image', help='ISO, or raw disk image for --media usb')
    p.add_argument('--media', choices=['cdrom', 'usb'], default='cdrom')
    p.add_argument('--firmware', choices=['bios', 'uefi'], default='bios')
    p.add_argument('--ovmf', default='/usr/share/ovmf/OVMF.fd')
    p.add_argument('--memory', type=int, default=4096)
    p.add_argument('--out', default='result')
    p.add_argument('--timeout', type=int, help='seconds, default 600 with KVM and 3600 without')
    args = p.parse_args()
    args.image = os.path.abspath(args.image)
    outdir = os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)
    monitor = '/tmp/qemu-monitor-%d' % os.getpid()
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    cmd, kvm = qemu_command(args, monitor, port)
    limit = args.timeout or (600 if kvm else 3600)
    print('accelerator: %s, limit %d s' % ('kvm' if kvm else 'tcg (slow)', limit), flush=True)
    qemu = subprocess.Popen(cmd)
    start, failed, checks, shot = time.time(), [], [], 15

    def check(name, ok, detail='', warn=False):
        print('%-4s %s %s' % ('WARN' if warn else 'ok' if ok else 'FAIL', name, detail), flush=True)
        checks.append({'name': name, 'ok': ok, 'detail': detail, 'warn': warn})
        if not ok:
            failed.append(name)

    try:
        answer = None
        while time.time() - start < limit and qemu.poll() is None:
            try:
                answer = get(port, '/login.php')
                if answer[0] == 200:
                    break
            except (OSError, http.client.HTTPException):
                pass
            if time.time() - start > shot:
                screenshot(monitor, outdir, 'boot-%05d' % (time.time() - start))
                shot = time.time() - start + (15 if kvm else 60)
            time.sleep(5)
        booted = bool(answer) and answer[0] == 200
        check('WebGUI answers', booted, 'after %d s' % (time.time() - start))
        screenshot(monitor, outdir, 'console')
        if booted:
            with open(os.path.join(outdir, 'login.html'), 'w') as f:
                f.write(answer[2])
            check('login page is XigmaNAS', 'XigmaNAS' in answer[2])
            status, location, _ = get(port, '/services_samba.php')
            check('a page asks for a login', status == 302 and 'login.php' in location, '(%d %s)' % (status, location))
            status = get(port, '/no_such_page.php')[0]
            check('an unknown page is not found', status == 404, '(%d)' % status)
            for page in REMOVED_PAGES:
                status = get(port, '/' + page)[0]
                check('removed page ' + page, status == 404, '(%d)' % status)
            try:
                check_webgui(port, monitor, os.path.basename(args.image), check)
            except (OSError, http.client.HTTPException) as error:
                check('WebGUI pages', False, '(%s)' % type(error).__name__)
            screenshot(monitor, outdir, 'console')
    finally:
        qemu.kill()
        qemu.wait()
        if os.path.exists(monitor):
            os.remove(monitor)
    with open(os.path.join(outdir, 'result.json'), 'w') as f:
        json.dump({'image': os.path.basename(args.image), 'media': args.media, 'firmware': args.firmware,
                   'checks': checks}, f, indent=1)
    print('RESULT: %s' % ('FAILED: ' + ', '.join(failed) if failed else 'PASSED'))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
