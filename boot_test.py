#!/usr/bin/env python3
"""Boot a XigmaNAS image in QEMU and check that the WebGUI answers.

The guest gets a private user mode network 192.168.1.0/24 without any access to the
outside, so XigmaNAS answers on its factory address 192.168.1.250.
"""
import argparse, http.client, json, os, socket, struct, subprocess, sys, time, zlib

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

    def check(name, ok, detail=''):
        print('%-4s %s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
        checks.append({'name': name, 'ok': ok, 'detail': detail})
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
