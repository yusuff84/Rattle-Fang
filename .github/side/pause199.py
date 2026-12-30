"""Repeat exchanges with clients that read nothing for a while. Arguments: the program, the CPUs and the seconds.
Every line of the program that reports a long wait is printed with its class of pauses."""
import collections
import re
import subprocess
import sys
import threading
import time

program, cpus, seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])
# The shortest and the longest pause in microseconds, the exchanges of one run, and how many runs go on at the same time.
CLASSES = [(0, 0, 40, 1), (0, 1500, 40, 1), (1500, 4000, 40, 2), (4000, 20000, 30, 2), (20000, 190000, 10, 3), (190000, 450000, 5, 4)]
lock = threading.Lock()
exchanges, gaps, statuses = collections.Counter(), collections.defaultdict(list), collections.Counter()


def work(kind, end):
    shortest, longest, rounds, _ = kind
    name = f'{shortest}-{longest} us'
    while time.monotonic() < end:
        done = subprocess.run(['taskset', '-c', cpus, program, str(shortest), str(longest), str(rounds)],
            capture_output=True, text=True)
        with lock:
            exchanges[name] += rounds
            statuses[name, done.returncode] += 1
            text = (done.stdout + done.stderr).strip()
            if text: print(f'[{name}] status {done.returncode}\n{text[:6000]}', flush=True)
            gaps[name] += [float(value) for value in re.findall(r'^gap ([0-9.]+) s', text, re.M)]


def counters():
    text = subprocess.run(['nstat', '-asz'], capture_output=True, text=True).stdout
    return {words[0]: float(words[1]) for words in (line.split() for line in text.splitlines()) if len(words) >= 2 and words[0].startswith('Tcp')}


before = counters()
end = time.monotonic() + seconds
threads = [threading.Thread(target=work, args=(kind, end)) for kind in CLASSES for _ in range(kind[3])]
for thread in threads: thread.start()
for thread in threads: thread.join()
after = counters()
for kind in CLASSES:
    name = f'{kind[0]}-{kind[1]} us'
    found = sorted(gaps[name])
    ends = {status: number for (key, status), number in statuses.items() if key == name}
    print(f'== pause {name}: {exchanges[name]} exchanges, statuses {ends}, {len(found)} waits above 0.1 s'
        + (f', longest {found[-1]:.3f} s, median {found[len(found) // 2]:.3f} s' if found else ''))
print('counters: ' + ', '.join(f'{name} +{after[name] - before.get(name, 0):.0f}' for name in sorted(after) if after[name] != before.get(name, 0)))
