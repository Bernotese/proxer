#!/usr/bin/env bash
# Managed by Proxer (module disks). Sets up data disks: partition table, partitions, file systems,
# mounts. Every action only ever adds: a partition or file system that exists is never changed or
# formatted again. The "is-*" commands are the checks (exit 0 = nothing to do).
#
#   proxer-disks is-table DISK             | table DISK
#   proxer-disks is-part DISK N            | part DISK N SIZE_GB|rest linux|swap
#   proxer-disks is-grown DISK N           | grow DISK N
#   proxer-disks is-fs DISK N FS           | mkfs DISK N FS [LABEL]
#   proxer-disks is-full DISK N FS         | fill DISK N FS
#   proxer-disks is-mounted DISK N FS MOUNT OPTIONS | mount DISK N FS MOUNT OPTIONS
set -euo pipefail
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin

die() { echo "$*" >&2; exit 1; }

cmd="${1:-}"; disk="${2:-}"
[[ -n "$cmd" && -n "$disk" ]] || die "usage: proxer-disks COMMAND DISK [...]"
dev="$(readlink -f "$disk" 2>/dev/null || true)"
if [[ -z "$dev" || ! -b "$dev" ]]; then
  [[ "$cmd" == is-* ]] && exit 1
  die "disk $disk not found on the machine. Apply the machine first (the disk is added on Proxmox; it shows up without a reboot)."
fi

settle() { partprobe "$dev" 2>/dev/null || partx -u "$dev" 2>/dev/null || true; udevadm settle 2>/dev/null || true; }
parts() { lsblk -nrpo NAME,TYPE "$dev" | awk '$2 == "part" {print $1}'; }
part() { parts | sed -n "${1}p"; }
need_part() { p="$(part "$1")"; [[ -n "$p" ]] || die "partition $1 of $dev does not exist"; }
fstype() { blkid -o value -s TYPE "$1" 2>/dev/null || true; }
swap_on() { grep -qxF "$p" <<< "$(swapon --noheadings --show=NAME)"; }
rescan() { local f; f="/sys/class/block/$(basename "$dev")/device/rescan"; if [[ -w "$f" ]]; then echo 1 > "$f" || true; fi; }

case "$cmd" in
  is-table)
    [[ "$(blkid -o value -s PTTYPE "$dev" 2>/dev/null || true)" == gpt ]] ;;
  table)
    found="$(lsblk -nro FSTYPE "$dev" | tr -d '[:space:]')$(blkid -o value -s PTTYPE "$dev" 2>/dev/null || true)"
    [[ -z "$found" ]] || die "$dev is not empty (found: $found). Proxer only partitions an empty disk."
    echo 'label: gpt' | sfdisk -q "$dev"
    settle ;;
  is-part)
    [[ -n "$(part "$3")" ]] ;;
  part)
    n="$3"; size="$4"; kind="$5"
    have="$(parts | wc -l)"
    [[ "$have" -eq $((n - 1)) ]] || die "$dev has $have partition(s), so partition $n cannot be added (partitions are only added at the end)"
    type=L; [[ "$kind" == swap ]] && type=S
    if [[ "$size" == rest ]]; then spec=",,$type"; else spec=",${size}G,$type"; fi
    rescan
    echo "$spec" | sfdisk -q --append --no-reread "$dev" \
      || die "partition $n (${size} GB) does not fit on $dev: not enough space after the partitions that exist"
    settle
    [[ -n "$(part "$n")" ]] || die "partition $n of $dev did not appear" ;;
  is-grown)
    need_part "$3"; rescan
    # growpart: exit 0 = it would grow, 1 = nothing to do
    ! growpart --dry-run "$dev" "$3" >/dev/null 2>&1 ;;
  grow)
    need_part "$3"; rescan
    growpart "$dev" "$3" >/dev/null || [[ $? -eq 1 ]]
    settle ;;
  is-fs)
    need_part "$3"
    [[ "$(fstype "$p")" == "$4" ]] ;;
  mkfs)
    need_part "$3"; fs="$4"; label="${5:-}"
    have="$(fstype "$p")"
    [[ -z "$have" ]] || die "$p already holds a $have file system. Proxer never formats a partition that has one; change the spec to $have or empty the partition yourself (wipefs)."
    case "$fs" in
      ext4) mkfs.ext4 -q ${label:+-L "$label"} "$p" ;;
      xfs)  mkfs.xfs -q ${label:+-L "$label"} "$p" ;;
      swap) mkswap ${label:+-L "$label"} "$p" >/dev/null ;;
      *) die "unknown file system $fs" ;;
    esac
    settle ;;
  is-full)
    need_part "$3"; fs="$4"
    [[ "$fs" == swap ]] && exit 0
    mp="$(findmnt -rno TARGET -S "$p" | head -n1)"
    [[ -n "$mp" ]] || exit 0  # not mounted yet: mkfs made it as large as the partition
    fs_bytes="$(findmnt -brno SIZE -M "$mp" | head -n1)"
    part_bytes="$(blockdev --getsize64 "$p")"
    # a file system is a little smaller than its partition; more than 5 % and 64 MiB: it was not grown
    [[ $((part_bytes - fs_bytes)) -le $((part_bytes / 20 + 67108864)) ]] ;;
  fill)
    need_part "$3"; fs="$4"
    mp="$(findmnt -rno TARGET -S "$p" | head -n1)"
    case "$fs" in
      ext4) resize2fs "$p" >/dev/null 2>&1 ;;
      xfs)  [[ -n "$mp" ]] && xfs_growfs "$mp" >/dev/null ;;
    esac ;;
  is-mounted)
    need_part "$3"; fs="$4"; mp="$5"; opts="$6"
    uuid="$(blkid -o value -s UUID "$p")"
    [[ -n "$uuid" ]] || exit 1
    if [[ "$fs" == swap ]]; then
      grep -qxF "UUID=$uuid none swap $opts 0 0" /etc/fstab && swap_on
    else
      grep -qxF "UUID=$uuid $mp $fs $opts 0 2" /etc/fstab && [[ "$(findmnt -rno SOURCE -M "$mp")" == "$p" ]]
    fi ;;
  mount)
    need_part "$3"; fs="$4"; mp="$5"; opts="$6"
    uuid="$(blkid -o value -s UUID "$p")"
    [[ -n "$uuid" ]] || die "$p has no file system yet"
    tmp="$(mktemp /etc/fstab.proxer.XXXXXX)"
    if [[ "$fs" == swap ]]; then
      line="UUID=$uuid none swap $opts 0 0"
      awk -v u="UUID=$uuid" '$1 != u' /etc/fstab > "$tmp"
    else
      line="UUID=$uuid $mp $fs $opts 0 2"
      cur="$(findmnt -rno SOURCE -M "$mp" || true)"
      [[ -z "$cur" || "$cur" == "$p" ]] || die "$mp is already the mount point of $cur"
      awk -v u="UUID=$uuid" -v m="$mp" '!($1 == u || ($2 == m && $1 !~ /^#/))' /etc/fstab > "$tmp"
    fi
    echo "$line" >> "$tmp"
    chmod 0644 "$tmp"; mv -f "$tmp" /etc/fstab
    systemctl daemon-reload 2>/dev/null || true
    if [[ "$fs" == swap ]]; then
      swap_on || swapon "$p"
      exit 0
    fi
    if [[ "$cur" == "$p" ]]; then
      mount -o "remount,$opts" "$mp"
      exit 0
    fi
    mkdir -p "$mp"
    if [[ -n "$(ls -A "$mp" 2>/dev/null)" ]]; then
      # The folder has content (e.g. /var/log or /home of the image): it moves onto the new file system,
      # so nothing is hidden under the mount. Programs that have files open there keep writing to the
      # old place until they restart, so a reboot is asked for.
      stage="$(mktemp -d /run/proxer-disks.XXXXXX)"
      mount "$p" "$stage"
      if [[ -z "$(find "$stage" -mindepth 1 -maxdepth 1 ! -name lost+found -print -quit)" ]]; then
        cp -a "$mp/." "$stage/"
        echo "copied what was in $mp onto the new file system; reboot the machine so every program uses it"
        touch /run/reboot-required 2>/dev/null || true
        grep -qsxF "proxer-disks" /run/reboot-required.pkgs || echo "proxer-disks" >> /run/reboot-required.pkgs
      fi
      umount "$stage"; rmdir "$stage"
    fi
    mount "$mp" ;;
  *)
    die "unknown command $cmd" ;;
esac
