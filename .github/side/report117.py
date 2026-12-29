"""The one look at the open cell of pull request 552, exactly as declared in issue comment 8176581322 before the measurement.

Arguments: folder with one log per job (<job id>.log), jobs.json, output folder, expected runners, expected rounds per runner.

Every measuring job prints one JSON line per sample. This script copies the values without a change:
  samples.csv  one row per measured sample, in the order of the measurement
  rounds.csv   one row per round: both copies of both revisions, the change and the control
  runners.csv  one row per runner: the median change and the median control of its rounds
  summary.json, summary.md  the estimates, the 95% intervals and the decision

Change of a round: the mean of the logarithms of both copies of the pull request against that of both copies of `master`.
Control of a round: the second copies of both revisions against the first copies. They are the same files, so it should be zero.
A runner gives the median over its rounds. The interval is Student's t over the runners. Every round counts.

1. The control decides first: its whole interval has to lie within ±3% for P99 and ±5% for P99.9. Otherwise the cell stays unresolved.
2. Then the interval of the change has to end at or below +3% for P99 and at or below +5% for P99.9."""
import csv, json, math, re, statistics as st, sys
from collections import Counter, defaultdict
from pathlib import Path

logs, jobs, out = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text()), Path(sys.argv[3])
RUNNERS, ROUNDS = int(sys.argv[4]), int(sys.argv[5])
out.mkdir(parents=True, exist_ok=True)
REVISIONS = {'master': '3ff181b', 'pull request': '2c93881'}
LIMITS = {'p99_ms': 3.0, 'p99_9_ms': 5.0}
BUILD = {'base': ('master', 1), 'same': ('master', 2), 'head': ('pull request', 1), 'twin': ('pull request', 2)}
SUMS = {'base': '3d121ff5d0e59346fa69483b88673e76817c6ddb4c435935a3b250d12b35ab00', 'same': '3d121ff5d0e59346fa69483b88673e76817c6ddb4c435935a3b250d12b35ab00',
        'head': '1c2df621e1b16fc8ef0d0aaba0e3492fc4c6de37ac35ad92907e295eda80ec3a', 'twin': '1c2df621e1b16fc8ef0d0aaba0e3492fc4c6de37ac35ad92907e295eda80ec3a'}
FIELDS = {'p50_ms': 'p50_ms', 'p95_ms': 'p95_ms', 'p99_ms': 'p99_ms', 'p99_9_ms': 'p99.9_ms', 'rps': 'rps', 'server_cpu_us': 'server_us', 'client_cpu_us': 'client_us',
          'server_switches': 'server_waits'}
LOAD = {'achieved_ratio': 'achieved_ratio', 'client_cpu_share': 'client_cpu_share', 'client_late_p99_ms': 'late_p99_ms', 'exchange_p99_ms': 'exchange_p99_ms'}
VALUES = 'p99_ms', 'p99_9_ms', 'p50_ms', 'p95_ms', 'server_cpu_us', 'rps', 'peak_rss_mib'
CELL = {'cpus': '1+3', 'clients': 256, 'requests_per_connection': 1, 'percent_of_capacity': 60}
M, N, P, Q = ('master', 1), ('master', 2), ('pull request', 1), ('pull request', 2)
percent = lambda x: 100 * (math.exp(x) - 1)


def t95(df):
    """The 97.5% quantile of Student's t: Simpson's rule for the density and a bisection, so that no table is needed."""
    scale = math.gamma((df + 1) / 2) / (math.sqrt(df * math.pi) * math.gamma(df / 2))
    density = lambda u: scale * (1 + u * u / df) ** (-(df + 1) / 2)

    def above(x, n=4000):
        h = x / n
        return .5 - h / 3 * (density(0) + density(x) + 4 * sum(density((2 * i + 1) * h) for i in range(n // 2)) + 2 * sum(density(2 * i * h) for i in range(1, n // 2)))
    low, high = 1.9, 13.0
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if above(middle) > .025 else (low, middle)
    return low


samples, runners, capacities, seen = [], {}, [], set()
# If GitHub lost a runner, its number ran again. The first complete one of each number counts.
for job in sorted(jobs, key=lambda job: (job['attempt'], job['id'])):
    number = int(re.search(r'\((\d+)\)', job['name'])[1])
    path = logs / f"{job['id']}.log"
    if job['conclusion'] != 'success' or number in seen: continue
    seen.add(number)
    info = runners[job['id']] = {'run': job['run'], 'job': job['id'], 'attempt': job['attempt'], 'job_name': job['name'], 'url': job['url'], 'number': number,
                                 'processor': None, 'kernel': None, 'binaries': {}}
    position = Counter()
    for raw in path.read_text(errors='replace').splitlines():
        text = raw.split('Z ', 1)[-1] if re.match(r'\ufeff?\d{4}-\d\d-\d\dT', raw) else raw
        if found := re.match(r'model name\s*: (.*)', text): info['processor'] = info['processor'] or found[1].strip()
        if found := re.match(r'(\d+\.\d+\.\d+-\d+-\w+)$', text.strip()): info['kernel'] = found[1]
        if found := re.match(r'(\w+): OK$', text.strip()): info['binaries'][found[1]] = SUMS.get(found[1], 'as declared in the workflow')
        if not text.startswith('{"kind": '): continue
        row = json.loads(text)
        if (row['place'], row['clients'], row['batch']) != ('one', 256, 1): continue
        if row['kind'] == 'capacity': capacities.append({'job': job['id'], **row}); continue
        if row['kind'] != 'fixed' or row['server'] not in BUILD: continue
        load, (build, copy) = row.get('load') or {}, BUILD[row['server']]
        position[row['repetition']] += 1
        samples.append({'run': job['run'], 'job': job['id'], **CELL, 'round': row['repetition'], 'position': position[row['repetition']], 'build': build, 'copy': copy,
            'revision': REVISIONS[build], 'errors': row['errors'], 'offered_rps': row['rate'], **{k: row.get(v) for k, v in FIELDS.items()},
            'peak_rss_mib': row['peak_rss_kb'] / 1024, **{k: load.get(v) for k, v in LOAD.items()},
            **{f'slowest_percent_{k}': (load.get('slowest_percent_share') or {}).get(k) for k in ('blocked', 'late', 'connect', 'exchange')},
            'client_limits': ' '.join(load.get('client_limits') or [])})

rounds = defaultdict(dict)
for s in samples:
    key, name = (s['job'], s['round']), (s['build'], s['copy'])
    assert name not in rounds[key], (key, name)
    rounds[key][name] = s
usable = {key: g for key, g in rounds.items() if len(g) == 4 and all(not s['errors'] and s[v] for s in g.values() for v in VALUES)}
per_runner = Counter(job for job, _ in rounds)
problems = [f"{len(seen)} of {RUNNERS} runners are complete"] if len(seen) != RUNNERS else []
problems += [f"job {job} has {n} of {ROUNDS} rounds" for job, n in per_runner.items() if n != ROUNDS]
problems += [f"{len(rounds) - len(usable)} rounds have an error or lack a sample"] if len(usable) != len(rounds) else []


def table(path, rows):
    with open(out / path, 'w', newline='') as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator='\n'); writer.writeheader(); writer.writerows(rows)


def compare(group, value):
    a, b, c, d = (math.log(group[n][value]) for n in (M, N, P, Q))
    return {'change': (c + d - a - b) / 2, 'control': (b + d - a - c) / 2, 'copies of master': b - a, 'copies of the pull request': d - c}


def estimate(value, name):
    """The median over the rounds of each runner, then Student's t over the runners."""
    by = defaultdict(list)
    for (job, _), g in usable.items(): by[job].append(compare(g, value)[name])
    medians = [st.median(v) for v in by.values()]
    mean, half = st.mean(medians), t95(len(medians) - 1) * st.stdev(medians) / math.sqrt(len(medians))
    return {'estimate': percent(mean), 'interval': [percent(mean - half), percent(mean + half)], 'lower_runners': sum(m < 0 for m in medians), 'runners': len(medians)}


table('samples.csv', samples)
short = {M: 'master_1', N: 'master_2', P: 'pull_request_1', Q: 'pull_request_2'}
flat, per = [], []
for (job, number), g in rounds.items():
    row = {'run': runners[job]['run'], 'job': job, **CELL, 'round': number, 'order': ' '.join(short[n] for n in sorted(g, key=lambda n: g[n]['position'])), 'usable': int((job, number) in usable)}
    for value in LIMITS:
        row |= {f'{value}_{short[n]}': g[n][value] if n in g else '' for n in (M, N, P, Q)}
    for value in VALUES:
        found = compare(g, value) if (job, number) in usable else None
        row |= {f'{value}_{name}_percent': '' if found is None else round(percent(found[name]), 3) for name in ('change', 'control')}
    flat.append(row)
table('rounds.csv', flat)
for job, info in runners.items():
    groups = [g for (j, _), g in usable.items() if j == job]
    row = {'run': info['run'], 'job': job, 'number': info['number'], 'attempt': info['attempt'], 'processor': info['processor'], **CELL,
           'offered_rps': next(s['offered_rps'] for s in samples if s['job'] == job), 'rounds': len(groups)}
    for value in VALUES:
        row |= {f'{value}_master': round(st.median(g[n][value] for g in groups for n in (M, N)), 4), f'{value}_pull_request': round(st.median(g[n][value] for g in groups for n in (P, Q)), 4),
                **{f'{value}_{name}_percent': round(percent(st.median(compare(g, value)[name] for g in groups)), 3) for name in ('change', 'control')}}
    per.append(row)
table('runners.csv', per)

result = {value: {'master': st.median(g[n][value] for g in usable.values() for n in (M, N)), 'pull_request': st.median(g[n][value] for g in usable.values() for n in (P, Q)),
                  **{name: estimate(value, name) for name in ('change', 'control', 'copies of master', 'copies of the pull request')}} for value in VALUES}
control = {value: -limit <= result[value]['control']['interval'][0] and result[value]['control']['interval'][1] <= limit for value, limit in LIMITS.items()}
guard = {value: result[value]['change']['interval'][1] <= limit for value, limit in LIMITS.items()}
if problems: decision = 'incomplete'
elif not all(control.values()): decision = 'unresolved, because the control is outside its limits'
elif all(guard.values()): decision = 'passed'
else: decision = 'limit missed'
report = {'decision': decision, 'problems': problems, 'control_within_limits': control, 'change_within_limits': guard, 'limits_percent': LIMITS, 'method': __doc__,
          'samples': len(samples), 'rounds': len(rounds), 'usable_rounds': len(usable), 'errors': sum(s['errors'] for s in samples),
          'samples_below_0.99_of_the_rate': sum(s['achieved_ratio'] < 0.99 for s in samples), 'lowest_achieved_ratio': min(s['achieved_ratio'] for s in samples),
          'samples_with_client_limits': dict(Counter(s['build'] for s in samples if s['client_limits'])),
          'runners_repeated': sorted(i['number'] for i in runners.values() if i['attempt'] > 1), 'values': result, 'runners': runners, 'capacities': capacities}
(out / 'summary.json').write_text(json.dumps(report, indent=1) + '\n')

number = lambda x: '0.0' if round(x, 1) == 0 else f'{x:+.1f}'.replace('-', '−')
show = lambda e: f"{number(e['estimate'])}% ({number(e['interval'][0])} to {number(e['interval'][1])}), lower on {e['lower_runners']} of {e['runners']}"
titles = {'p99_ms': ('P99, ms', 3), 'p99_9_ms': ('P99.9, ms', 3), 'p50_ms': ('P50, ms', 3), 'p95_ms': ('P95, ms', 3), 'server_cpu_us': ('Server CPU per request, µs', 2),
          'rps': ('Throughput, requests/s', 0), 'peak_rss_mib': ('Peak RSS, MiB', 2)}
lines = [f"**Decision: {decision}.**", '', *(f'- {p}' for p in problems),
         f"{len(samples):,} samples, {len(usable):,} of {len(rounds):,} rounds usable, {report['errors']} errors, {report['samples_below_0.99_of_the_rate']} samples below 0.99 of their rate, "
         f"runners repeated: {report['runners_repeated'] or 'none'}. " + ', '.join(f'{n} × {p}' for p, n in Counter(i['processor'] for i in runners.values()).most_common()) + '.', '',
         '| Value | Limit | `master` | Pull request | Change | Control |', '| --- | ---: | ---: | ---: | ---: | ---: |']
for value, (title, digits) in titles.items():
    r = result[value]
    lines.append(f"| {title} | {'±' + format(LIMITS[value], '.0f') + '%' if value in LIMITS else 'none'} | {r['master']:,.{digits}f} | {r['pull_request']:,.{digits}f} | {show(r['change'])} | {show(r['control'])} |")
lines += ['', 'Copies of one file against each other: ' + '; '.join(f"{titles[v][0].split(',')[0]} of {n[10:]} {show(result[v][n])}" for v in LIMITS for n in ('copies of master', 'copies of the pull request')) + '.', '']
(out / 'summary.md').write_text('\n'.join(lines))
print('\n'.join(lines))
