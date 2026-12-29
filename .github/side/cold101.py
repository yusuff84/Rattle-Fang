"""What the profiler job costs when it starts without proofs, per output base of Bazel. For issue 681.

Arguments: separate|shared, checkout of master, folder for the results.
It runs the Bazel commands of the job in the same order, and none of the profiles. `separate` is the job of today on a push. `shared` adds
a disk cache that is empty when the job starts. Bazel logs every process with its inputs and outputs, so this can tell which
process of a later output base repeats one of an earlier output base, and whether both have written the same."""
import hashlib, json, os, shutil, subprocess, sys, threading, time
from pathlib import Path

arm, repo, out = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
assert arm in ('separate', 'shared'); out.mkdir(parents=True)
temp = Path(os.environ['RUNNER_TEMP']); rattle = os.environ['RATTLE_WORKSPACE']
core, meter, cache = temp / 'fang-prof-core', temp / 'meter-proofs', temp / 'proofs'
STARTUP, COMMON = ['bazel', '--batch'], ['--override_module=rattle=' + rattle, '--sandbox_default_allow_network=false']
if arm == 'shared':
    cache.mkdir()  # This fails if there is one already.
    COMMON.append('--disk_cache=' + str(cache))

def provider(command, target): return [(command, ['--@fang_openssl_backend//:mode=' + mode, target]) for mode in ('isolated', 'system')]
https = [step for pair in zip(provider('build', '//:https_fixture'), provider('test', '//:https_unit_test')) for step in pair]
BASES = [
    ('tools/fang-prof', repo / 'tools/fang-prof', [('build', ['//:profile_fixture']), ('test', ['//:meter_test'])]),
    ('copy of check_meter_proofs.py', meter, [('build', ['--override_module=fang=' + str(repo), '//:fang_prof'])]),
    ('core copy', core, [('test', ['//:protocol_test', '//tests:exchange_loopback_test'])]),
    ('core copy, tools/fang-prof', core / 'tools/fang-prof', [('build', ['//:profile_fixture'])]),
    ('tests/consumer', repo / 'tests/consumer', [('build', ['//:http2_fixture'])]),
    ('core copy, tests/consumer', core / 'tests/consumer', [('build', ['//:http2_fixture'])]),
    ('fang-https-openssl', repo / 'packages/fang-https-openssl', https),
    ('core copy, fang-https-openssl', core / 'packages/fang-https-openssl', https),
    ('fang-grpc/server', repo / 'packages/fang-grpc/server', [('build', ['//:fixture'])]),
    ('core copy, fang-grpc/server', core / 'packages/fang-grpc/server', [('build', ['//:fixture'])]),
]

low = {}
def sample():
    m = {l.split(':')[0]: int(l.split()[1]) for l in open('/proc/meminfo')}
    low['memory_mib'] = min(low.get('memory_mib', 1 << 40), m['MemAvailable'] // 1024)
    low['swap_mib'] = max(low.get('swap_mib', 0), (m['SwapTotal'] - m['SwapFree']) // 1024)
    low['disk_mib'] = min(low.get('disk_mib', 1 << 40), shutil.disk_usage('/').free >> 20)
def watch():
    """The least free memory and disk and the most swap in use since the last reset."""
    while True: sample(); time.sleep(1)
threading.Thread(target=watch, daemon=True).start()

def size(folder): return int(subprocess.run(['sudo', 'du', '-sm', str(folder)], capture_output=True, text=True).stdout.split()[0]) if folder.exists() else 0
def busy():
    v = [int(x) for x in open('/proc/stat').readline().split()[1:]]; return sum(v) - v[3] - v[4], sum(v)
def digest(x): return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()[:20]
def processes(log):
    """Bazel writes one JSON object after another."""
    text, at, decoder = log.read_text(), 0, json.JSONDecoder()
    while True:
        while at < len(text) and text[at].isspace(): at += 1
        if at == len(text): return
        one, at = decoder.raw_decode(text, at); yield one
def files(entries): return sorted((f.get('path', ''), (f.get('digest') or {}).get('hash', '')) for f in entries or [])

prepared = subprocess.run([sys.executable, '-I', 'tools/fang-prof/prepare_core.py', '--source', str(repo), '--destination', str(core)], cwd=repo)
assert prepared.returncode == 0
meter.mkdir()
for name in ('.bazelversion', 'MODULE.bazel', 'BUILD.bazel', 'fixture.rt'): shutil.copyfile(repo / 'tools/fang-prof' / name, meter / name)
for name in ('src', 'proofs'): shutil.copytree(repo / 'tools/fang-prof' / name, meter / name)

seen, rows, total, failed = {}, [], 0, []
print(open('/proc/cpuinfo').read().split('model name')[1].split('\n')[0], flush=True)
print(f"free disk {shutil.disk_usage('/').free >> 20} MiB before the first build", flush=True)
for number, (name, folder, steps) in enumerate(BASES, 1):
    low.clear(); sample(); began, (work, all_) = time.monotonic(), busy(); row = dict(arm=arm, number=number, base=name, steps=[], ran=0, reused=0, repeated=0, differs=0, new=0, ran_s=0.0, repeated_s=0.0, by_kind={})
    for index, (command, arguments) in enumerate(steps):
        log = temp / 'spawns.json'; start = time.monotonic()
        run = subprocess.run([*STARTUP, command, *COMMON, '--execution_log_json_file=' + str(log), '--color=no', '--curses=no', *arguments], cwd=folder)
        seconds = time.monotonic() - start; row['steps'].append(dict(command=command, arguments=arguments, seconds=round(seconds, 1), code=run.returncode))
        if run.returncode: failed.append((name, command, run.returncode))
        for p in processes(log) if log.exists() else []:
            key = digest([p.get('commandArgs'), p.get('environmentVariables'), p.get('platform'), p.get('listedOutputs'), files(p.get('inputs'))])
            wrote, hit = files(p.get('actualOutputs')), bool(p.get('cacheHit'))
            wall = float(str((p.get('metrics') or {}).get('executionWallTime', '0s')).rstrip('s') or 0)
            row['reused' if hit else 'ran'] += 1
            kind = row['by_kind'].setdefault(p.get('mnemonic', '?'), dict(ran=0, reused=0, repeated=0, ran_s=0.0)); kind['reused' if hit else 'ran'] += 1
            if not hit: row['ran_s'] += wall; kind['ran_s'] += wall
            if key in seen and seen[key]['base'] == name: row['again'] = row.get('again', 0) + (not hit)  # Within one output base, Bazel itself should not repeat anything.
            elif key in seen:
                row['repeated'] += not hit; kind['repeated'] += not hit; row['repeated_s'] += 0 if hit else wall; row['differs'] += seen[key]['wrote'] != wrote
            else:
                row['new'] += 1
                if hit: failed.append((name, p.get('targetLabel'), 'reused a result that this job has not made'))
                seen[key] = dict(kind=p.get('mnemonic'), label=p.get('targetLabel'), base=name, wrote=wrote, inputs=len(p.get('inputs') or []), status=p.get('status'), code=p.get('exitCode'), seconds=round(wall, 1), runner=p.get('runner'))
        log.unlink(missing_ok=True)
    row['seconds'] = round(time.monotonic() - began, 1); w, a = busy(); row['cpu_busy'] = round((w - work) / (a - all_), 3); sample(); row['low'] = dict(low)
    base = Path(subprocess.run([*STARTUP, 'info', *COMMON, 'output_base'], cwd=folder, capture_output=True, text=True).stdout.strip().splitlines()[-1])
    row['output_base_mib'] = size(base); row['cache_mib'] = size(cache); row['free_mib'] = shutil.disk_usage('/').free >> 20; total += row['output_base_mib']; row['all_output_bases_mib'] = total
    if arm == 'separate':  # The real job keeps them and runs out of disk space. This one has to reach the end.
        subprocess.run([*STARTUP, 'clean', '--expunge', *COMMON], cwd=folder, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rows.append(row); (out / 'bases.json').write_text(json.dumps(rows, indent=1)); (out / 'processes.json').write_text(json.dumps(seen, indent=0))
    print('ROW ' + json.dumps(row), flush=True)
print(f'\n| {arm} | Time, s | Processes run | Same as in an earlier output base | Time of these, s | Reused | Output differs | Output base, MiB | Sum, MiB | Disk cache, MiB | Free disk, MiB | Least free memory, MiB |')
print('| --- |' + ' ---: |' * 11)
for r in rows: print(f"| {r['number']}. {r['base']} | {r['seconds']:.0f} | {r['ran']} | {r['repeated']} | {r['repeated_s']:.0f} | {r['reused']} | {r['differs']} | {r['output_base_mib']} | {r['all_output_bases_mib']} | {r['cache_mib']} | {r['low']['disk_mib']} | {r['low']['memory_mib']} |")
print(f"| total | {sum(r['seconds'] for r in rows):.0f} | {sum(r['ran'] for r in rows)} | {sum(r['repeated'] for r in rows)} | {sum(r['repeated_s'] for r in rows):.0f} | {sum(r['reused'] for r in rows)} | {sum(r['differs'] for r in rows)} | | {total} | | | |")
if failed: print('PROBLEMS', failed); sys.exit(1)
