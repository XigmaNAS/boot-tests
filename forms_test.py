#!/usr/bin/env python3
"""Boot a XigmaNAS LiveCD, open the settings pages and save each one without changing it:
the page has to accept its own values, without a PHP error and without an error box.
"""
import argparse, json, os, sys
from html.parser import HTMLParser

from upgrade_test import ERRORS, Machine, text, token

PAGES = ['system.php', 'system_advanced.php', 'system_email.php', 'services_sshd.php', 'services_ftp.php',
         'services_samba.php', 'services_rsyncd.php', 'services_nfs.php', 'services_tftp.php',
         'services_snmp.php', 'services_ups.php', 'services_inadyn.php', 'services_unison.php']
# fields which are empty from the factory and required
FILL = {'system_email.php': {'from': 'nas@example.com', 'sendto': 'admin@example.com', 'server': 'mail.example.com'}}


class Form(HTMLParser):
    """The values a browser would send, and the values of the buttons named submit."""

    def __init__(self):
        super().__init__()
        self.fields, self.buttons, self.select, self.area, self.first = [], [], None, None, None
        self.old_save = None      # the older pages: <input name="Submit" value="Save">

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get('name')
        if tag in ('input', 'button') and name == 'submit':
            self.buttons.append(a.get('value'))
        elif tag == 'input' and name == 'Submit' and (a.get('value') or '').startswith('Save'):
            self.old_save = a.get('value')
        elif tag == 'input' and name and 'disabled' not in a:
            kind = a.get('type', 'text').lower()
            if kind in ('submit', 'button', 'file', 'reset', 'image'):
                return
            if kind not in ('checkbox', 'radio') or 'checked' in a:
                self.fields.append((name, a.get('value', 'on' if kind in ('checkbox', 'radio') else '') or ''))
        elif tag == 'select' and name and 'disabled' not in a:
            self.select, self.first, self.chosen = (name, 'multiple' in a), None, False
        elif tag == 'option' and self.select:
            if self.first is None:
                self.first = a.get('value', '')
            if 'selected' in a:
                self.fields.append((self.select[0], a.get('value', '')))
                self.chosen = True
        elif tag == 'textarea' and name and 'disabled' not in a:
            self.area = [name, '']

    def handle_data(self, data):
        if self.area:
            self.area[1] += data

    def handle_endtag(self, tag):
        if tag == 'textarea' and self.area:
            self.fields.append(tuple(self.area))
            self.area = None
        elif tag == 'select' and self.select:
            if not self.chosen and not self.select[1] and self.first is not None:
                self.fields.append((self.select[0], self.first))
            self.select = None


def parse(page):
    form = Form()
    form.feed(page)
    return form


def save(gui, name):
    """'' when the page took its own values, otherwise what went wrong."""
    status, _, page = gui.request('/' + name)
    if status != 200:
        return 'status %d' % status
    form = parse(page)
    if 'save' not in form.buttons and 'edit' in form.buttons:
        page = gui.request('/' + name, [('submit', 'edit'), ('authtoken', token(page))])[2]
        form = parse(page)
    if 'save' in form.buttons:
        button = ('submit', 'save')
    elif form.old_save:
        button = ('Submit', form.old_save)
    else:
        return 'no save button'
    fill = FILL.get(name, {})
    fields = [(key, fill.get(key, value)) for key, value in form.fields]
    status, location, answer = gui.request('/' + name, fields + [button])
    if status == 302 and 'login.php' not in location:
        answer = gui.request('/' + location.lstrip('/'))[2]
    elif status != 200:
        return 'status %d %s' % (status, location)
    if 'Fatal error' in answer or '</html>' not in answer:
        return 'broken answer'
    box = answer.find('id="errorbox"')
    return text(answer[box:box + 600].split('>', 1)[1])[:200] if box >= 0 else ''


def run(machine, args, check):
    machine.disks = []
    machine.start(cdrom=args.iso)
    gui, _ = machine.wait_revision()
    if not check('the LiveCD boots', bool(gui)):
        return
    for name in PAGES:
        problem = save(gui, name)
        check('save %s' % name, not problem, '(%s)' % problem if problem else '')


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('iso')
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
    with open(os.path.join(outdir, 'result.json'), 'w') as f:
        json.dump({'image': os.path.basename(args.iso), 'media': 'forms', 'firmware': 'bios', 'checks': checks}, f, indent=1)
    print('RESULT: %s' % ('FAILED: ' + ', '.join(failed) if failed else 'PASSED'))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
