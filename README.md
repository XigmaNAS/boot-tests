# XigmaNAS boot tests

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

Every run writes a summary with the checks and screenshots of the boot, and a `report.html`
artifact. The screenshots of the last 20 runs are on the branch `ci-screenshots`.

The guest runs in a private user mode network without access to the outside.
A virtual machine says nothing about real disk controllers or network cards, and the
`embedded` and `full` images are not tested.

## Run it

**Actions → Boot test → Run workflow**, with the name of a release or empty for the newest
nightly builds. It also runs once a day. GitHub disables the daily run of a repository
without activity for 60 days.

On a Linux computer with QEMU:

    python3 boot_test.py XigmaNAS-x64-LiveCD-<version>.iso
