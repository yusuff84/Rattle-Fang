#!/bin/sh
# The first program of the guest.
export PATH=/usr/sbin:/usr/bin HOME=/root
mount -t devtmpfs none /dev
exec < /dev/console > /dev/console 2>&1
mount -t proc none /proc; mount -t sysfs none /sys; mount -t tmpfs none /tmp; mount -t tmpfs none /run
mount -t debugfs none /sys/kernel/debug
echo 1 > /proc/sys/kernel/printk
ip link set lo up
ulimit -Hn 65536; ulimit -Sn 8192
echo "GUEST STARTED"
# The runner now gives each CPU of the guest a CPU of its own.
sleep 4
uname -a; cat /proc/cmdline /sys/devices/system/clocksource/clocksource0/current_clocksource /sys/devices/system/cpu/online
lscpu | grep -i 'model name\|thread\|core\|socket\|hypervisor'
for name in base_slice_ns min_granularity_ns latency_ns wakeup_granularity_ns; do
  if [ -e /sys/kernel/debug/sched/$name ]; then echo "$name $(cat /sys/kernel/debug/sched/$name)"; fi
done
cd /w; sh /command
echo "GUEST ENDED WITH $?"
dmesg | grep -i 'clocksource\|hung\|stall\|soft lockup' | tail -5
# Without a further boot, the machine ends here.
sleep 2; sync; echo b > /proc/sysrq-trigger; sleep 60
