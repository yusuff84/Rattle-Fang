#!/bin/bash
# Boot the kernel of a distribution in a virtual machine with the four CPUs of this runner, and run one measurement in it.
# Arguments: distribution, folder with the binaries, folder with the echo servers, minutes, command of the guest.
set -euo pipefail
distribution=$1; binaries=$2; echoes=$3; minutes=$4; shift 4
here=$(cd "$(dirname "$0")" && pwd); repository=$(cd "$here/../.." && pwd)
work=$RUNNER_TEMP/vm; root=$work/root; sudo rm -rf "$work"; mkdir -p "$work/kernel" "$work/files"

# The kernel comes from the signed archive of the distribution. Only its image and its configuration are used.
cd "$work/kernel"; apt=()
case "$distribution" in
  ubuntu) package=linux-image-generic;;
  debian)
    package=linux-image-amd64; mkdir -p "$work/apt/lists/partial" "$work/apt/cache/archives/partial"
    echo 'deb [arch=amd64 signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian trixie main' > "$work/apt/debian.list"
    apt=(-o "Dir::Etc::SourceList=$work/apt/debian.list" -o Dir::Etc::SourceParts=- -o "Dir::State::Lists=$work/apt/lists" -o "Dir::Cache=$work/apt/cache")
    apt-get "${apt[@]}" update -q;;
  *) echo "unknown distribution $distribution"; exit 1;;
esac
image=$(apt-cache "${apt[@]}" depends "$package" | awk '$1 == "Depends:" && $2 ~ /^linux-image-[0-9]/ && !found {print $2; found = 1}')
version=${image#linux-image-}
wanted=("$image"); if [ "$distribution" = ubuntu ]; then wanted+=("linux-modules-$version"); fi
apt-get "${apt[@]}" download -q "${wanted[@]}"
for deb in *.deb; do dpkg-deb -x "$deb" "$work/files"; done
settings=$(grep -E '^CONFIG_(HZ|PREEMPT|PREEMPT_VOLUNTARY|PREEMPT_DYNAMIC|PREEMPT_NONE|SCHED_DEBUG|SCHED_AUTOGROUP)=' "$work/files/boot/config-$version" | tr '\n' ' ')
echo "KERNEL $version $settings"
if [ -n "${NEED_HZ:-}" ] && [[ "$settings" != *"CONFIG_HZ=$NEED_HZ "* ]]; then echo "NOT MEASURED: this kernel does not have $NEED_HZ ticks per second"; exit 1; fi

# The root of the guest: the programs that the measurement needs, with their libraries, and nothing else.
mkdir -p "$root"/{usr/bin,usr/sbin,usr/lib,usr/lib64,proc,sys,dev,tmp,run,etc,root,w/.github,w/bin,w/echoes}
for name in bin sbin lib lib64; do ln -s "usr/$name" "$root/$name"; done
put() { # A file at the same place, without links.
  mkdir -p "$root$(dirname "$1")"; [ -e "$root$1" ] || cp -L "$1" "$root$1"
}
libraries() { # A static program has none.
  { ldd "$1" 2>/dev/null || true; } | { grep -oE '/[^ ]+' || true; } | sort -u | while read -r library; do put "$library"; done
}
for program in python3 dash bash taskset mount umount ip cat tee sleep uname grep sync mkdir lscpu dmesg; do
  found=$(PATH=/usr/sbin:/usr/bin:/sbin:/bin command -v "$program"); put "$found"; libraries "$found"
done
ln -sf dash "$root/usr/bin/sh"
library=$(/usr/bin/python3 -I -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')
mkdir -p "$root$library"; cp -a "$library/." "$root$library/"; rm -rf "$root$library/test"
for module in "$library"/lib-dynload/*.so; do libraries "$module"; done
printf '#!/bin/sh\nexec "$@"\n' > "$root/usr/bin/sudo"; chmod 755 "$root/usr/bin/sudo"
cp "$binaries"/* "$root/w/bin/"; cp "$echoes"/* "$root/w/echoes/"
for program in "$binaries"/* "$echoes"/*; do libraries "$program"; done
cp -r "$repository/benchmarks" "$root/w/benchmarks"; cp -r "$here" "$root/w/.github/side"
install -m 755 "$here/init155.sh" "$root/init"
printf '%s\n' "$*" > "$root/command"
(cd "$root" && find . -print0 | cpio --null --quiet -o -H newc) | zstd -q -T0 -3 > "$work/guest.img"
du -sh "$root" "$work/guest.img"

grep -m1 'model name' /proc/cpuinfo; uname -r
# An idle CPU of the guest polls. Otherwise every wakeup of it would need two switches to the hypervisor. For the same reason, the hypervisor should not
# interrupt a CPU that polls.
if grep -qm1 AuthenticAMD /proc/cpuinfo; then cpu=host,topoext=on; module=kvm_amd; polls=(pause_filter_count=0 pause_filter_thresh=0)
else cpu=host; module=kvm_intel; polls=(ple_gap=0); fi

hypervisor() { # Options of the module of the kernel.
  sudo modprobe -r "$module" || true
  sudo modprobe "$module" "$@" || sudo modprobe "$module"
  for option in ple_gap ple_window pause_filter_count pause_filter_thresh; do
    if [ -e "/sys/module/$module/parameters/$option" ]; then echo "$module $option $(cat "/sys/module/$module/parameters/$option")"; fi
  done
}
machine() { # Options of the CPU. Succeeds when the guest has started, and gives up after a minute.
  sudo rm -f "$work/serial.log"; : > "$work/qemu.log"
  sudo timeout --kill-after=30 "${minutes}m" qemu-system-x86_64 -name guest,debug-threads=on -machine q35,accel=kvm -cpu "$1" \
    -smp 4,sockets=1,cores=2,threads=2 -m 9G -nodefaults -no-user-config -display none -monitor none -no-reboot \
    -serial "file:$work/serial.log" -kernel "$work/files/boot/vmlinuz-$version" -initrd "$work/guest.img" \
    -append "console=ttyS0,115200 loglevel=4 panic=-1 idle=poll rdinit=/init" 2> "$work/qemu.log" &
  process=$!
  for _ in $(seq 60); do
    sleep 1
    if sudo grep -qs 'GUEST STARTED' "$work/serial.log"; then return 0; fi
    if grep -q 'entry failed' "$work/qemu.log" || [ -z "$(jobs -rp)" ]; then break; fi
  done
  echo "NOT STARTED with -cpu $1"; head -c 1500 "$work/qemu.log"; sudo tail -c 1500 "$work/serial.log" 2>/dev/null || true
  sudo pkill -x qemu-system-x86 || true
  wait "$process" || true
  return 1
}
hypervisor "${polls[@]}"
if ! machine "$cpu"; then
  hypervisor
  machine "$cpu" || machine "$cpu,pmu=off" || exit 1
fi
# Each CPU of the guest stays on the same CPU of the runner, so that hyperthreads stay hyperthreads.
for pid in $(pgrep -x qemu-system-x86); do
  for task in /proc/"$pid"/task/*; do
    name=$(cat "$task/comm" 2>/dev/null || true)
    case "$name" in "CPU "*/KVM) number=${name#CPU }; sudo taskset -cp "${number%/KVM}" "${task##*/}";; esac
  done
done
status=0; wait "$process" || status=$?
sudo cat "$work/serial.log" | tr -d '\r'
echo "MACHINE ENDED WITH $status"
sudo grep -q 'GUEST ENDED WITH 0' "$work/serial.log"
