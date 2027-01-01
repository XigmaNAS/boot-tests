#!/usr/bin/env python3
"""Install a XigmaNAS LiveCD on ZFS with a given layout and partition scheme, boot the
installed disks with BIOS or UEFI and check the pool.
"""
import argparse, json, os, re, subprocess, sys, time

from boot_test import sendkeys
from upgrade_test import ERRORS, Machine

# layout: (entry of the installer menu, number of disks)
LAYOUTS = {'stripe': ('1', 1), 'mirror': ('2', 2), 'raidz1': ('4', 3)}


def keys(layout, scheme):
    entry, count = LAYOUTS[layout]
    disks = ' down '.join(['spc'] * count) + ' ret'
    boot = '3 spc ret' if scheme == 'mbr' else 'ret'        # default: GPT for BIOS and UEFI
    # menu, ZFS installer, layout, disks, pool name, swap, partition size, dataset, boot mode, encryption, yes
    swap = ['ret', 'ret'] if count > 1 else ['ret']          # several disks: also the swap mode
    return ['9 ret', '6 ret', entry + ' ret', disks, 'ret'] + swap + ['ret', 'ret', boot, 'ret', 'ret']


def run(machine, args, check):
    count = LAYOUTS[args.layout][1]
    machine.disks = [os.path.join(machine.outdir, 'disk%d.qcow2' % n) for n in range(count)]
    for disk in machine.disks:
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', disk, '24G'], check=True)
    machine.start(cdrom=args.iso)
    if not check('the LiveCD boots', bool(machine.wait_revision()[0])):
        return
    time.sleep(60 if machine.kvm else 180)
    for number, line in enumerate(keys(args.layout, args.scheme)):
        sendkeys(machine.monitor, *line.split())
        time.sleep(25)
        machine.shot('install-%02d' % number)
    time.sleep(150 if machine.kvm else 420)
    machine.shot('install-done')
    machine.stop()
    written = sum(os.path.getsize(d) for d in machine.disks) // 2**20
    if not check('the installer wrote the disks', written > 300, '(%d MiB)' % written):
        return
    machine.bios = args.ovmf if args.firmware == 'uefi' else None
    machine.start()
    # a known failure does not deserve the whole wait
    gui, found = machine.wait_revision(wait=(300 if machine.kvm else 900) if args.known_failure else None)
    machine.shot('installed')
    if not check('the installed system boots (%s)' % args.firmware, bool(gui), '(r%s)' % found):
        return
    status = gui.execute('txtCommand', 'zpool status zroot')
    check('the pool is online', 'state: ONLINE' in status)
    # the installer labels the partitions gpt/sysdisk0, gpt/sysdisk1, ...
    members = len(re.findall(r'^\s*(?:gpt/sysdisk\d+|ada\d+\w*)', status, re.M))
    wanted = args.layout if args.layout != 'stripe' else ''
    check('the layout is %s on %d disks' % (args.layout, count), members == count and wanted in status, '(%d)' % members)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('iso')
    p.add_argument('--layout', choices=LAYOUTS, default='mirror')
    p.add_argument('--scheme', choices=['gpt', 'mbr'], default='gpt')
    p.add_argument('--firmware', choices=['bios', 'uefi'], default='bios')
    p.add_argument('--ovmf', default='/usr/share/ovmf/OVMF.fd')
    p.add_argument('--known-failure', action='store_true', help='a failed boot is a warning')
    p.add_argument('--memory', type=int, default=4096)
    p.add_argument('--out', default='result')
    args = p.parse_args()
    args.iso, outdir = os.path.abspath(args.iso), os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)
    checks, failed = [], []

    def check(name, ok, detail='', warn=False):
        warn = warn or (not ok and args.known_failure and name.startswith('the installed system boots'))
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
        for disk in machine.disks:
            if os.path.exists(disk):
                os.remove(disk)
    with open(os.path.join(outdir, 'result.json'), 'w') as f:
        json.dump({'image': os.path.basename(args.iso), 'media': 'install %s %s' % (args.layout, args.scheme),
                   'firmware': args.firmware, 'checks': checks}, f, indent=1)
    print('RESULT: %s' % ('FAILED: ' + ', '.join(failed) if failed else 'PASSED'))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
