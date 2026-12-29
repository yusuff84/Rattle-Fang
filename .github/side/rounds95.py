"""Collect the samples of a comparison from the logs of its jobs, and compute the reported intervals from them.

Arguments: folder with one log per job (<run>/<job id>.log), jobs.json, output folder.

Every measuring job prints one JSON line per sample. This script copies the values without a change:
  samples.csv  one row per measured sample, in the order of the measurement
  rounds.csv   one row per round: both copies of both builds, and the change of the pull request
  runners.csv  one row per runner and cell: the median change of its rounds
  summary.json, summary.md  medians and 95% intervals

A round holds two copies of `master` and two copies of the pull request, one after another on one runner. The change of
a round compares the geometric means of the two copies. The interval of the median comes from 2,000 draws of whole
runners. `runner_mean` is a second method: the mean of the runner means with Student's t.

The draws depend on the order of the runners, so the order and the seed are fixed. Another order moves an end of an
interval by a few tenths of a point."""
import csv, json, math, random, re, statistics as st, sys
from collections import Counter, defaultdict
from pathlib import Path

logs, jobs, out = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text()), Path(sys.argv[3])
out.mkdir(parents=True, exist_ok=True)
MAIN = 52427805069
# Run: revisions of `master` and of the pull request. In the first version every ordinary wait publishes its time. The other
# three have the narrower version. The runs before MAIN add rounds only for 256 clients with one request per connection.
RUNS = {52194903324: ('92908ef', '2a32d15'), 52202869190: ('dce855a', 'b4f80e0'), 52406443912: ('64b3440', 'cef9731'), MAIN: ('3ff181b', '2c93881')}
NARROW = set(RUNS) - {52194903324}
jobs.sort(key=lambda job: (list(RUNS).index(job['run']), re.sub(r'[^A-Za-z0-9]+', '-', re.search(r'\((.*)\)', job['name'])[1])))
BUILD = {'base': ('master', 1), 'same': ('master', 2), 'head': ('pull request', 1), 'twin': ('pull request', 2)}
CPUS = {'single': '1+3', 'one': '1+3', 'shared': '4 shared'}
# Name in the tables: names in the rows of run.py and of the script for one request per connection.
FIELDS = {'p50_ms': ('p50_ms',), 'p95_ms': ('p95_ms',), 'p99_ms': ('p99_ms',), 'p99_9_ms': ('p99_9_ms', 'p99.9_ms'), 'rps': ('rps',),
          'server_cpu_us': ('server_cpu_us_per_request', 'server_us'), 'client_cpu_us': ('client_cpu_us_per_request', 'client_us'),
          'server_switches': ('server_switches_per_request', 'server_waits'), 'peak_rss_mib': ('server_peak_rss_mib',)}
LOAD = {'achieved_ratio': 'achieved_ratio', 'client_cpu_share': 'client_cpu_share', 'client_late_p99_ms': 'late_p99_ms', 'exchange_p99_ms': 'exchange_p99_ms'}
T = {1: 12.71, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160,
     14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060, 26: 2.056}


def first(row, names):
    return next((row[n] for n in names if row.get(n) is not None), None)


samples, runners, capacities = [], {}, []
for job in jobs:
    path = logs / str(job['run']) / f"{job['id']}.log"
    if job['conclusion'] != 'success' or not path.exists(): continue
    name = f"{job['run']}/{job['id']}"
    info = runners[name] = {'run': job['run'], 'job': job['id'], 'job_name': job['name'], 'url': job['url'], 'processor': None, 'kernel': None, 'binaries': {}}
    position = Counter()
    for raw in path.read_text(errors='replace').splitlines():
        text = raw.split('Z ', 1)[-1] if re.match(r'\d{4}-\d\d-\d\dT', raw) else raw
        if found := re.match(r'model name\s*: (.*)', text): info['processor'] = info['processor'] or found[1].strip()
        if found := re.match(r'(\d+\.\d+\.\d+-\d+-\w+)$', text.strip()): info['kernel'] = found[1]
        if found := re.match(r'([0-9a-f]{64})\s+\S+/bin/(\w+)$', text.strip()): info['binaries'][found[2]] = found[1]
        at = text.find('{"kind": ')
        if at < 0: continue
        row = json.loads(text[at:])
        if row['kind'] in ('calibration', 'capacity'): capacities.append({'runner': name, **{k: v for k, v in row.items() if v is not None}}); continue
        if row['kind'] not in ('rated', 'fixed', 'free') or row['server'] not in BUILD: continue
        load, batch = row.get('load') or {}, row.get('batch', 64)
        share = None if row['kind'] == 'free' else round(row['share'] * 100) if row['share'] <= 1 else row['share']
        cell = CPUS[row['place']], row['clients'], batch, share
        position[cell, row['repetition']] += 1
        build, copy = BUILD[row['server']]
        rss = first(row, ('server_peak_rss_mib',)) or (row['peak_rss_kb'] / 1024 if row.get('peak_rss_kb') else None)
        samples.append({'run': job['run'], 'job': job['id'], 'cpus': cell[0], 'clients': cell[1], 'requests_per_connection': cell[2],
            'percent_of_capacity': '' if share is None else share, 'round': row['repetition'], 'position': position[cell, row['repetition']], 'build': build, 'copy': copy, 'revision': RUNS[job['run']][BUILD[row['server']][0] != 'master'],
            'status': row.get('status', 'passed'), 'errors': row.get('errors', 0), 'offered_rps': row.get('rate') or '',
            **{k: first(row, names) for k, names in FIELDS.items()}, 'peak_rss_mib': rss, **{k: load.get(v) for k, v in LOAD.items()},
            **{f'slowest_percent_{k}': v for k, v in (load.get('slowest_percent_share') or {}).items()}, 'client_limits': ' '.join(load.get('client_limits') or [])})

rounds = defaultdict(dict)
for s in samples:
    key = (s['cpus'], s['clients'], s['requests_per_connection'], s['percent_of_capacity']), s['run'], s['job'], s['round']
    name = s['build'], s['copy']
    assert name not in rounds[key], (key, name)
    rounds[key][name] = s
whole = {k: g for k, g in rounds.items() if len(g) == 4 and all(s['status'] == 'passed' and not s['errors'] for s in g.values())}
M, N, P, Q = ('master', 1), ('master', 2), ('pull request', 1), ('pull request', 2)
VALUES = 'p50_ms', 'p95_ms', 'p99_ms', 'p99_9_ms', 'server_cpu_us', 'rps', 'peak_rss_mib'
percent = lambda x: 100 * (math.exp(x) - 1)


def changes(group, value):
    if not all(group[n][value] for n in (M, N, P, Q)): return None
    a, b, c, d = (math.log(group[n][value]) for n in (M, N, P, Q))
    return {'change': (c + d - a - b) / 2, 'second copy of master': b - a, 'second copy of the pull request': d - c}


def interval(rows):
    by = defaultdict(list)
    for runner, x in rows: by[runner].append(x)
    names, rng = list(by), random.Random(1)
    found = sorted(st.median([x for n in rng.choices(names, k=len(names)) for x in by[n]]) for _ in range(2000))
    means = [st.mean(v) for v in by.values()]; n = len(means)
    half = T[n - 1] * st.stdev(means) / math.sqrt(n) if n > 1 else math.nan
    return {'median': percent(st.median(x for _, x in rows)), 'interval': [percent(found[49]), percent(found[1949])],
            'runner_mean': percent(st.mean(means)), 'runner_mean_interval': [percent(st.mean(means) - half), percent(st.mean(means) + half)],
            'lower_rounds': sum(x < 0 for _, x in rows), 'rounds': len(rows), 'lower_runners': sum(st.median(v) < 0 for v in by.values()), 'runners': n}


def summary(title, cells, runs, eligible=False):
    chosen = {k: g for k, g in whole.items() if k[0] in cells and k[1] in runs and not (eligible and any(s['client_limits'] for s in g.values()))}
    if not chosen: return
    entry = {'cell': title, 'rounds': 'eligible' if eligible else 'all', 'runs': sorted(runs), 'values': {}}
    for value in VALUES:
        found = defaultdict(list)
        for (_, run, job, _), g in chosen.items():
            for name, x in (changes(g, value) or {}).items(): found[name].append((f'{run}/{job}', x))
        if not found: continue
        level = lambda names: st.median(g[n][value] for g in chosen.values() for n in names)
        entry['values'][value] = {'master': level((M, N)), 'pull_request': level((P, Q)), **{name: interval(rows) for name, rows in found.items()}}
    ratios = {build: [s['achieved_ratio'] for g in chosen.values() for n, s in g.items() if n[0] == build and s['achieved_ratio'] is not None] for build in ('master', 'pull request')}
    entry['lowest_achieved_ratio'] = {k: min(v) for k, v in ratios.items() if v}
    entry['samples_with_client_limits'] = {b: sum(bool(s['client_limits']) for g in chosen.values() for n, s in g.items() if n[0] == b) for b in ('master', 'pull request')}
    result.append(entry)


result = []
target, guard = [('1+3', 1024, 64, x) for x in (50, 65, 80)], [('4 shared', 64, 64, x) for x in (65, 80)]
fresh = ('1+3', 256, 1, 60), ('1+3', 256, 1, '')
for eligible in (False, True):
    for cell in target: summary(f'Target: 1+3 CPUs, 1,024 clients, {cell[3]}%', [cell], {MAIN}, eligible)
    summary('Target: 1+3 CPUs, 1,024 clients, all three rates', target, {MAIN}, eligible)
    for cell in guard: summary(f'Guard: 4 shared CPUs, 64 clients, {cell[3]}%', [cell], {MAIN}, eligible)
for cell, name in zip(fresh, ('60%', 'no rate limit')):
    summary(f'New TCP: 1+3 CPUs, 256 clients, one request per connection, {name}', [cell], {MAIN})
    summary(f'New TCP, {name}: all three runs of the narrower version', [cell], NARROW)
    summary(f'New TCP, {name}: the run of the first version, 2a32d15', [cell], {52194903324})


def table(path, rows):
    with open(out / path, 'w', newline='') as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator='\n'); writer.writeheader(); writer.writerows(rows)


table('samples.csv', samples)
short = {M: 'master_1', N: 'master_2', P: 'pull_request_1', Q: 'pull_request_2'}
flat, per = [], []
for (cell, run, job, number), g in whole.items():
    row = dict(zip(('cpus', 'clients', 'requests_per_connection', 'percent_of_capacity'), cell)) | {'run': run, 'job': job, 'round': number,
        'order': ' '.join(short[n] for n in sorted(g, key=lambda n: g[n]['position'])), 'eligible': int(not any(s['client_limits'] for s in g.values()))}
    for value in ('p99_ms', 'p99_9_ms'): row |= {f'{value}_{short[n]}': g[n][value] for n in (M, N, P, Q)}
    for value in VALUES: c = changes(g, value); row[f'{value}_change_percent'] = '' if c is None else round(percent(c['change']), 3)
    flat.append(row)
table('rounds.csv', flat)
by = defaultdict(list)
for (cell, run, job, _), g in whole.items(): by[cell, run, job].append(g)
for (cell, run, job), groups in by.items():
    row = dict(zip(('cpus', 'clients', 'requests_per_connection', 'percent_of_capacity'), cell)) | {'run': run, 'job': job, 'processor': runners[f'{run}/{job}']['processor'], 'rounds': len(groups)}
    for value in VALUES:
        found = [c for c in (changes(g, value) for g in groups) if c]
        level = lambda names: round(st.median(g[n][value] for g in groups for n in names), 4) if found else ''
        row |= {f'{value}_master': level((M, N)), f'{value}_pull_request': level((P, Q)), f'{value}_change_percent': round(percent(st.median(c['change'] for c in found)), 3) if found else ''}
    per.append(row)
table('runners.csv', per)
report = {'samples': len(samples), 'rounds': len(whole), 'incomplete_or_failed_rounds': len(rounds) - len(whole), 'errors': sum(s['errors'] or 0 for s in samples),
          'samples_below_0.99_of_the_rate': sum(s['achieved_ratio'] is not None and s['achieved_ratio'] < 0.99 for s in samples), 'runners': runners, 'capacities': capacities, 'summary': result}
(out / 'summary.json').write_text(json.dumps(report, indent=1) + '\n')

number = lambda x: '0.0' if round(x, 1) == 0 else f'{x:+.1f}'.replace('-', '−')
show = lambda v: f"{number(v['median'])}% ({number(v['interval'][0])} to {number(v['interval'][1])}), {v['lower_rounds']} of {v['rounds']}"
mean = lambda v: f"{number(v['runner_mean'])}% ({number(v['runner_mean_interval'][0])} to {number(v['runner_mean_interval'][1])}), {v['lower_runners']} of {v['runners']}"
lines = [f"{len(samples):,} samples, {len(whole):,} complete rounds, {report['incomplete_or_failed_rounds']} incomplete or failed, {report['errors']} errors, "
         f"{report['samples_below_0.99_of_the_rate']} samples below 0.99 of their rate, {len(runners)} runners: "
         + ', '.join(f'{n} × {p}' for p, n in Counter(r['processor'] for r in runners.values()).most_common()) + '.', '']
for value, title in (('p99_ms', 'P99'), ('p99_9_ms', 'P99.9'), ('server_cpu_us', 'Server CPU per request'), ('rps', 'Throughput'), ('peak_rss_mib', 'Peak RSS')):
    lines += [f'**{title}**', '', '| Cell | Rounds | `master` | Pull request | Change, median of the rounds | Change, mean of the runners | Second copy of `master` | Second copy of the pull request |', '| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |']
    for e in result:
        v = e['values'].get(value)
        if v is None or (e['rounds'] == 'eligible' and not value.startswith('p99')): continue
        digits = 3 if value.startswith('p99') else 2 if value != 'rps' else 0
        lines.append(f"| {e['cell']} | {e['rounds']} | {v['master']:,.{digits}f} | {v['pull_request']:,.{digits}f} | {show(v['change'])} | {mean(v['change'])} | {show(v['second copy of master'])} | {show(v['second copy of the pull request'])} |")
    lines.append('')
(out / 'summary.md').write_text('\n'.join(lines))
print('\n'.join(lines))
