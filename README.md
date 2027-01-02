# XigmaNAS boot tests

[![Boot test](https://github.com/XigmaNAS/boot-tests/actions/workflows/boot-test.yml/badge.svg)](https://github.com/XigmaNAS/boot-tests/actions/workflows/boot-test.yml)

Boots the published [XigmaNAS](https://github.com/XigmaNAS/xigmanas) images in QEMU on GitHub Actions.

| Image | Firmware |
|---|---|
| LiveCD | BIOS |
| LiveUSB MBR | BIOS |
| LiveUSB GPT | UEFI |

For every image the test checks that

* the downloaded file has the SHA512 sum of the release,
* the WebGUI answers on the factory address 192.168.1.250,
* a page of the WebGUI asks for a login,
* pages which were removed from XigmaNAS are not found,
* the factory login works and the start page shows the version and revision of the release,
* every linked page opens, without a fatal PHP error. PHP warnings are listed in the report,
  they do not fail the test. Forms are not sent,
* the CD has no WireGuard kernel module (LiveCD only).

With the LiveCD it also

* enables SSH, FTP, SMB, rsync and NFS and checks that they listen, and uses a ZFS pool
  (`services_test.py`),
* saves the settings pages without changing them (`forms_test.py`),
* installs on ZFS as a mirror (booted with UEFI), as RAID10, RAIDZ1, RAIDZ2, RAIDZ3 and on a MBR
  disk, and boots what was installed (`install_test.py`). MBR is tested on 14.5 only, 15.2 does not offer it. There
  it does not boot in the builds of today, which is a warning,
* boots the mirror again with a lock of the configuration left over, as after a power cut. It
  hangs today, which is a warning,
* installs the release of 14.5 and upgrades it to the newest nightly: ZFS in the WebGUI, embedded
  and embedded, each in the WebGUI and from the console of the new LiveCD. The settings have to
  survive, and on ZFS the obsolete files of older releases have to be gone, a warning until the
  nightly builds remove them (`upgrade_test.py`).

Every run writes a summary with the checks and screenshots of the boot, and a `report.html`
artifact. The screenshots of the last 20 runs are on the branch `ci-screenshots`.

The guest runs in a private user mode network without access to the outside.
A virtual machine says nothing about real disk controllers or network cards. An upgrade from
a `full` installation is not tested.

## Read the result

The summary of a run has one row per image and, below it, every check:

| Label | Meaning |
|---|---|
| `OK` | the check passed |
| `FAIL` | the image is not as expected, the run is red |
| `WARN` | a PHP warning on a page, or a known failure: the run stays green |

PHP does not log errors in XigmaNAS. The test switches the log on inside the virtual machine
only, and raises one warning on purpose to make sure the log works.

## Run it

It starts by itself when a new nightly build has been published, and once a day. GitHub
disables the daily run of a repository without activity for 60 days.

By hand: **Actions → Boot test → Run workflow**, with the name of a release or empty for the
newest nightly builds.

On a Linux computer with QEMU:

    python3 boot_test.py XigmaNAS-x64-LiveCD-<version>.iso
