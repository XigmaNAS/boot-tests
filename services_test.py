#!/usr/bin/env python3
"""Boot a XigmaNAS LiveCD with an empty disk, enable the services and check that they listen,
then create a ZFS pool, a dataset and a snapshot and roll it back.

The services are switched on as their pages do it (configuration, then rc_update_service),
the ZFS part uses the commands, not the pages of the WebGUI.
"""
import argparse, json, os, subprocess, sys, time

from upgrade_test import ERRORS, Machine

# name of the check: (key in the configuration, rc scripts in start order, TCP port)
SERVICES = {
    'SSH': ('sshd', ['sshd'], 22),
    'FTP': ('ftpd', ['proftpd'], 21),
    'SMB': ('samba', ['samba'], 445),
    'rsync': ('rsyncd', ['rsyncd'], 873),
    'NFS': ('nfsd', ['rpcbind', 'mountd', 'nfsd', 'statd', 'lockd'], 2049),
}


def run(machine, args, check):
    subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', machine.disk, '4G'], check=True)
    machine.start(cdrom=args.iso)
    gui, _ = machine.wait_revision()
    if not check('the LiveCD boots', bool(gui)):
        return
    sh = lambda command: gui.execute('txtCommand', command)

    for name, (key, scripts, port) in SERVICES.items():
        update = ''.join('rc_update_service("%s");' % s for s in scripts)
        answer = gui.execute('txtPHPCommand', 'global $config; $config["%s"]["enable"] = true; write_config(); %s' % (key, update))
        time.sleep(10)
        listening = sh('sockstat -l -P tcp | grep -E ":%d +" | head -1' % port).split('\n', 1)[1:]
        ok = bool(listening and listening[0].strip())
        check('%s listens on port %d' % (name, port), ok, '' if ok else '(%s)' % ' '.join(answer.split())[:200])

    commands = [
        ('a ZFS pool is created', 'zpool create -m /mnt/tank tank ada0 && zpool list -H -o health tank', 'ONLINE'),
        ('a dataset is created', 'zfs create tank/data && echo first > /mnt/tank/data/file && zfs list -H -o name tank/data', 'tank/data'),
        ('a snapshot is rolled back', 'zfs snapshot tank/data@one && echo second > /mnt/tank/data/file && '
                                      'zfs rollback tank/data@one && cat /mnt/tank/data/file', 'first'),
        ('the pool is exported and imported', 'zpool export tank && zpool import tank && zpool list -H -o health tank', 'ONLINE'),
    ]
    for name, command, expected in commands:
        words = sh(command + ' 2>&1').split()
        check(name, words[-1:] == [expected], '' if words[-1:] == [expected] else '(%s)' % ' '.join(words[-12:]))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('iso', help='LiveCD to test')
    p.add_argument('--memory', type=int, default=4096)
    p.add_argument('--out', default='result')
    args = p.parse_args()
    args.iso, outdir = os.path.abspath(args.iso), os.path.abspath(args.out)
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
        json.dump({'image': os.path.basename(args.iso), 'media': 'services', 'firmware': 'bios', 'checks': checks}, f, indent=1)
    print('RESULT: %s' % ('FAILED: ' + ', '.join(failed) if failed else 'PASSED'))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
