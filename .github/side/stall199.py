"""Run a program again and again and look closely at every run that takes too long.

Arguments: the CPUs, how many copies run at the same time, the seconds, and the program with its arguments. A run that
succeeds ends with status 50, like a test of the rule `rattle_test`.
"""
import collections
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

cpus, copies, seconds, program = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), sys.argv[4:]
LOOKS = (1.5, 3.5)
COUNTERS = re.compile('Tcp(Ext)?(TCP|Retrans|Listen|Backlog|Rcv|Prune|OfoP)')
lock = threading.Lock()
status_counts, durations, reports = collections.Counter(), [], []


def shell(*words):
    done = subprocess.run(words, capture_output=True, text=True)
    return (done.stdout + done.stderr).strip()


def counters():
    values = {}
    for line in shell('nstat', '-asz').splitlines():
        words = line.split()
        if len(words) >= 2 and COUNTERS.match(words[0]): values[words[0]] = float(words[1])
    return values


def look(pid, age):
    """What every thread of this process waits for, and the state of its connections in the kernel."""
    lines = [f'-- after {age} s']
    # The columns: user nice system idle iowait irq softirq steal. A CPU that the host has stopped shows as steal.
    lines += [line for line in Path('/proc/stat').read_text().splitlines() if line.startswith('cpu')]
    lines += [f'{name} {Path("/proc/pressure", name).read_text().splitlines()[0]}' for name in ('cpu', 'io', 'memory')]
    for task in sorted(Path(f'/proc/{pid}/task').glob('*'), key=lambda task: int(task.name)):
        values = {what: shell('sudo', 'cat', str(task / what)) for what in ('wchan', 'syscall', 'stack')}
        state = re.search(r'State:\s+(\S+)', shell('sudo', 'cat', str(task / 'status')))
        fields = shell('sudo', 'cat', str(task / 'stat')).rsplit(')', 1)[-1].split()
        place = fields[36] if len(fields) > 36 else '?'
        lines.append(f"thread {task.name}: {state.group(1) if state else '?'} on CPU {place} {values['wchan']} | syscall {values['syscall']}")
        lines += ['    ' + line for line in values['stack'].splitlines()[:9]]
    lines.append(shell('sudo', 'bash', '-c', f'ls -l /proc/{pid}/fd | tail -n +2 | cut -d" " -f9-'))
    lines.append(shell('sudo', 'bash', '-c', f'grep -H tfd /proc/{pid}/fdinfo/* || true'))
    table = shell('sudo', 'ss', '-tanpmoieO').splitlines()
    mine = [line for line in table if f'pid={pid},' in line]
    ports = {port for line in mine for port in re.findall(r'127\.0\.0\.1:(\d+)', line)}
    # A socket that its owner has closed has no process any more.
    lines += [line for line in table if any(re.search(rf':{port}\b', line) for port in ports)]
    return lines


def work(end):
    while time.monotonic() < end:
        start = time.monotonic()
        process = subprocess.Popen(['taskset', '-c', cpus, *program], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        looks = []
        for age in LOOKS:
            try:
                process.wait(max(0.0, start + age - time.monotonic()))
                break
            except subprocess.TimeoutExpired:
                looks.append('\n'.join(look(process.pid, age)))
        output, errors = process.communicate()
        time_needed = time.monotonic() - start
        with lock:
            status_counts[process.returncode] += 1
            durations.append(time_needed)
            if process.returncode != 50 or looks:
                reports.append((time_needed, process.returncode, (output + errors).strip()[-1500:], looks))
                print(f'run {len(durations)}: status {process.returncode} after {time_needed:.2f} s: '
                    f'{(output + errors).strip()[-700:]!r}', flush=True)


before = counters()
threads = [threading.Thread(target=work, args=(time.monotonic() + seconds,)) for _ in range(copies)]
for thread in threads: thread.start()
for thread in threads: thread.join()
after = counters()
durations.sort()
print(f'\n== {" ".join(program)[-60:]} on {cpus}, {copies} at once: {len(durations)} runs, statuses {dict(status_counts)}, '
    f'median {durations[len(durations) // 2]:.3f} s, 99% {durations[len(durations) * 99 // 100]:.3f} s, longest {durations[-1]:.3f} s')
print('counters: ' + ', '.join(f'{name} +{after[name] - before.get(name, 0):.0f}' for name in sorted(after)
    if after[name] != before.get(name, 0)))
for time_needed, status, text, looks in reports[:12]:
    print(f'\n#### status {status} after {time_needed:.2f} s\n{text}')
    print('\n'.join(looks))
