#!/usr/bin/env python3
"""Install a XigmaNAS LiveCD on ZFS with a given layout and partition scheme, boot the
installed disks with BIOS or UEFI and check the pool.
"""
import argparse, json, os, re, subprocess, sys

from upgrade_test import ERRORS, INSTALLERS, Machine, drive

# layout: (entry of the installer menu, number of disks)
# the entry of the installer menu and the number of disks
LAYOUTS = {'stripe': ('1', 1), 'mirror': ('2', 2), 'raid10': ('3', 4), 'raidz1': ('4', 3), 'raidz2': ('5', 4),
           'raidz3': ('6', 5)}


# typed on the keyboard of the machine, one key each
PASSPHRASE = ' '.join('boottest') + ' ret'


def steps(layout, scheme, geli=False):
    entry, count = LAYOUTS[layout]
    answers = dict(INSTALLERS['zfs'])
    answers['XigmaNAS Installer Options'] = entry + ' ret'
    answers['Choose destination drive'] = ' down '.join(['spc'] * count) + ' ret'
    if scheme == 'mbr':                                     # default: GPT for BIOS and UEFI
        answers['Boot mode selection'] = '3 spc ret'
    result = list(answers.items())
    if geli:                                                # encrypted disks, the passphrase twice
        at = [title for title, _ in result].index('Encryption option')
        result[at:at + 1] = [('Encryption option', 'spc ret'), ('strong passphrase', PASSPHRASE),
                             ('Re-enter password', PASSPHRASE)]
    if count > 1:                                           # several disks: also the swap mode
        result.insert([title for title, _ in result].index('Customize Swap size') + 1, ('System Swap Mode', 'ret'))
    return result


def run(machine, args, check):
    count = LAYOUTS[args.layout][1]
    machine.disks = [os.path.join(machine.outdir, 'disk%d.qcow2' % n) for n in range(count)]
    for disk in machine.disks:
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', disk, '24G'], check=True)
    machine.start(cdrom=args.iso)
    if not check('the LiveCD boots', bool(machine.wait_revision()[0])):
        return
    if not drive(machine, steps(args.layout, args.scheme, args.geli), 'install', check):
        return
    machine.stop()
    written = sum(os.path.getsize(d) for d in machine.disks) // 2**20
    if not check('the installer wrote the disks', written > 300, '(%d MiB)' % written):
        return
    machine.bios = args.ovmf if args.firmware == 'uefi' else None
    machine.start()
    if args.geli and not drive(machine, [('(?i)passphrase.*:', PASSPHRASE)], 'passphrase', check):
        return
    # a known failure does not deserve the whole wait
    gui, found = machine.wait_revision(wait=(300 if machine.kvm else 900) if args.known_failure else None)
    machine.shot('installed')
    if not check('the installed system boots (%s)' % args.firmware, bool(gui), '(r%s)' % found):
        return
    # the keys for an entry which the menu does not offer leave the default, without any error
    table = args.scheme.upper()
    check('the disk has a %s partition table' % table, table in gui.execute('txtCommand', 'gpart show').split())
    status = gui.execute('txtCommand', 'zpool status zroot')
    check('the pool is online', 'state: ONLINE' in status)
    # the installer labels the partitions gpt/sysdisk0, gpt/sysdisk1, ...
    members = len(re.findall(r'^\s*(?:gpt/sysdisk\d+|ada\d+\w*)', status, re.M))
    # zpool shows RAID10 as two mirrors
    wanted = {'stripe': [], 'raid10': ['mirror-0', 'mirror-1']}.get(args.layout, [args.layout])
    check('the layout is %s on %d disks' % (args.layout, count),
          members == count and all(w in status for w in wanted), '(%d)' % members)
    if args.stale_lock:
        # what a power cut leaves behind when the configuration was in use
        gui.execute('txtCommand', 'touch /var/run/config.lock; sync')
        machine.stop()
        machine.start()
        gui, found = machine.wait_revision(wait=600 if machine.kvm else 1500)
        machine.shot('stale-lock')
        # a warning until the fix is in the nightly builds
        check('it boots with a stale lock of the configuration', bool(gui), '' if gui else '(it hangs)', warn=not gui)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('iso')
    p.add_argument('--layout', choices=LAYOUTS, default='mirror')
    p.add_argument('--scheme', choices=['gpt', 'mbr'], default='gpt')
    p.add_argument('--geli', action='store_true', help='encrypt the disks')
    p.add_argument('--firmware', choices=['bios', 'uefi'], default='bios')
    p.add_argument('--ovmf', default='/usr/share/ovmf/OVMF.fd')
    p.add_argument('--stale-lock', action='store_true', help='boot again with a lock of the configuration left over')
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
        json.dump({'image': os.path.basename(args.iso), 'media': 'install %s %s%s' % (args.layout, args.scheme, ' geli' if args.geli else ''),
                   'firmware': args.firmware, 'checks': checks}, f, indent=1)
    print('RESULT: %s' % ('FAILED: ' + ', '.join(failed) if failed else 'PASSED'))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
