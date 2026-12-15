# BTRFS snapshots

Offered with the default btrfs layout (subvolume `@` at `/`).

The ESP is never in a snapshot: going back across a kernel update would boot the
new kernel against the old modules. Both tools get a hook,
`50-archinstoo-boot`, that rebuilds the boot files from the root you go back to.

## Snapper

- `root` and `home` configs, plus its timeline and cleanup timers
- **GRUB**: `grub-btrfs` lists the snapshots in the boot menu
- **systemd-boot, Efistub, Limine, rEFInd**: ready for `snapper rollback`
  - `@` is the btrfs default subvolume and the root is not pinned on the cmdline,
    so whatever the default is, boots
  - `/.snapshots` is in `/etc/fstab`, so it is still there inside a booted snapshot
  - hook: `/usr/lib/snapper/plugins/50-archinstoo-boot`

### Rolling back

1. `sudo snapper list`, pick the snapshot number
2. `sudo snapper --ambit classic rollback <number>`
3. Reboot, check: `findmnt -no SOURCE /` shows `/@/.snapshots/<new>/snapshot`

> [!NOTE]
> Only the **first** rollback needs `--ambit classic`: snapper detects the ambit
> only once the default subvolume is one of its snapshots.
> After that, `sudo snapper rollback <number>` is enough.

[`snap-pac`](https://github.com/wesbarnett/snap-pac) (in `extra`) takes a pre/post
snapshot pair on every pacman transaction. Works with the hook: rolling back to
the *pre* snapshot of a kernel update boots the old kernel.

## Timeshift

- Restores by swapping `@`: the root stays pinned to `@` and the default
  subvolume stays the top level, as Timeshift requires
- hook (any bootloader): `/etc/timeshift/restore-hooks.d/50-archinstoo-boot`

> [!NOTE]
> `E: Failed to remove directory` at the end of a restore is Timeshift's own
> cleanup, harmless.

## Either way

Only `/` goes back. `/home`, `/var/log` and `/var/cache/pacman/pkg` are their own
subvolumes and stay as they are.

To drop the hook, remove its file (see paths above).

> [!WARNING]
> Only if you handle the boot files yourself: no package owns it,
> and going back across a kernel update then stops at the first module it needs.

## More

- Arch wiki: [Snapper](https://wiki.archlinux.org/title/Snapper),
  [Timeshift](https://wiki.archlinux.org/title/Timeshift)
- openSUSE: [booting from snapshots and rollback](https://doc.opensuse.org/documentation/leap/reference/html/book-reference/cha-snapper.html#sec-snapper-snapshot-boot)
- Timeshift: [restore hooks](https://github.com/linuxmint/timeshift#post-restore-hooks)
- `man snapper`: `--ambit` and the plugin hooks
