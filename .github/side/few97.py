"""Collect the samples of the measurements with few clients from the logs of their jobs, and compute the reported changes from them.

Arguments: folder with one log per job (<run>/<job id>.log), jobs.json, output folder.

Every measuring job prints one JSON line per sample. This script copies the values without a change:
  samples.csv  one row per sample without a tracer
  stages.csv   one row per sample and kind of request with a tracer on the sockets: the stages of a request
  queue.csv    one row per sample with a tracer on the scheduler: how long threads that can run wait for a CPU
  wakes.csv    one row per sample with a tracer on the wake-ups: which side wakes which, and the time of the send calls
  capacity.csv the closed-loop throughput that sets the rates of a runner
  rounds.csv   one row per round and comparison
  runners.csv  one row per runner, cell and comparison: the median change of its rounds
  summary.json, summary.md  medians and 95% intervals

A round holds one sample of each build, one after another on one runner. The change of a round is the ratio of two of its
samples. The reported value is the median over the rounds, and its interval comes from 2,000 draws of whole runners.
`runner_mean` is a second method: the mean of the runner means with Student's t. The draws depend on the order of the
runners, so the order and the seed are fixed."""
import csv, json, math, random, re, statistics as st, sys
from collections import Counter, defaultdict
from pathlib import Path

logs, jobs, out = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text()), Path(sys.argv[3])
out.mkdir(parents=True, exist_ok=True)
FIXED, SHARE_1, SHARE_2, OLD, CLIENTS, STAGES_FIXED, STAGES_SHARE, WAKES = 52427805069, 52433728334, 52438710662, 52436954570, 52440881613, 52431258546, 52438814570, 52440041539
RUNS = [FIXED, SHARE_1, SHARE_2, OLD, CLIENTS, STAGES_FIXED, STAGES_SHARE, WAKES]
# Name in the logs: build, copy, revision. Two runs also measure an unfinished experiment under names that are not here.
BUILDS = {'base': ('master', 1, '3ff181b'), 'same': ('master', 2, '3ff181b'), 'due': ('pull request 552', 1, '2c93881'), 'copy': ('pull request 552', 2, '2c93881'), 'axum': ('axum', 1, '0.8.9')}
EARLIER = {'old': ('earlier master', 1, 'a1ada7c'), 'twin': ('earlier master', 2, 'a1ada7c')}
CLIENT = {'go': 'official', 'short': 'official, slices of 0.1 ms', 'exact': 'never sleeps'}
CPUS = {'cross': '2+2, one thread of each core per side'}
T = {1: 12.71, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120}
number = lambda job: int(re.search(r'\((\d+)\)', job['name'])[1])
jobs = sorted((job for job in jobs if job['run'] in RUNS), key=lambda job: (RUNS.index(job['run']), number(job)))

samples, stages, queue, wakes, capacity, runners, left_out = [], [], [], [], [], {}, Counter()
for job in jobs:
    path = logs / str(job['run']) / f"{job['id']}.log"
    if job['conclusion'] != 'success' or not path.exists(): continue
    name = f"{job['run']}/{number(job)}"
    info = runners[name] = {'run': job['run'], 'runner': number(job), 'url': job['url'], 'processor': None, 'binaries': {}}
    position = Counter()
    for text in path.read_text(errors='replace').splitlines():
        if found := re.search(r'model name\s*: (.*)', text): info['processor'] = info['processor'] or found[1].strip()
        if found := re.search(r'([0-9a-f]{64})\s+\S+/bin/(\w+)$', text.strip()): info['binaries'][found[2]] = found[1]
        at = text.find('{"')
        if at < 0: continue
        try: row = json.loads(text[at:])
        except ValueError: continue
        if 'closed' in row:
            capacity += [{'run': job['run'], 'runner': number(job), 'build': BUILDS[b][0], 'repetition': i + 1, 'rps': x, 'rate_of_100_percent': row['capacity']} for b, v in row['closed'].items() for i, x in enumerate(v)]
        if row.get('kind') not in ('fixed', 'clients', 'stages', 'wakes'): continue
        mode, client, share = row.get('mode', 'control'), row.get('client', 'go'), row['share']
        cell = {'cpus': CPUS.get(row['place'].split('-')[0], '2+2'), 'client': CLIENT[client], 'clients': row['clients'], 'requests_per_connection': row['batch'],
                'percent_of_capacity': share if share <= 100 else '', 'fixed_rps': '' if share <= 100 else row['rate']}
        key = *cell.values(), mode, row['repetition']
        position[key] += 1
        build = (EARLIER if job['run'] == OLD else {}).get(row['server']) or BUILDS.get(row['server'])
        if not build: left_out[job['run'], row['server']] += 1; continue
        head = {'run': job['run'], 'runner': number(job), **cell, 'round': row['repetition'] + 1, 'position': position[key], 'build': build[0], 'copy': build[1], 'revision': build[2]}
        if mode == 'control':
            load, kinds = row.get('load') or {}, row.get('kinds') or {}
            if client == 'exact':
                values = {'p50_ms': row['due_ms'][0], 'p95_ms': '', 'p99_ms': row['due_ms'][2], 'p99_9_ms': row['due_ms'][3], 'reused_exchange_p99_ms': row['kept_ms'][2], 'first_exchange_p99_ms': row['first_ms'][2]}
            else:
                values = {'p50_ms': row['p50_ms'], 'p95_ms': row['p95_ms'], 'p99_ms': row['p99_ms'], 'p99_9_ms': row['p99.9_ms'], 'reused_exchange_p99_ms': kinds['kept_exchange_p99'], 'first_exchange_p99_ms': kinds['first_exchange_p99']}
            samples.append({**head, 'errors': row['errors'], 'offered_rps': row['rate'], 'rps': row['rps'], **values, 'server_cpu_us': row['server_us'], 'client_cpu_us': row.get('client_us', ''),
                            'server_sleeps': row['server_waits'], 'client_sleeps': row.get('client_waits', ''), 'server_preempted': row['server_preempted'], 'client_limits': ' '.join(load.get('client_limits') or [])})
            continue
        trace = row['trace']
        assert not row['errors'] and 'error' not in trace, (name, head)
        if mode == 'path':
            for kind, title in (('later', 'reused'), ('first', 'first')):
                t = trace[kind]
                stages.append({**head, 'requests': title, 'traced': t['count'], 'lost_events': trace['lost'], **{f'{q}_{s}_us': t[q][s] for q in ('p50', 'p95', 'p99') for s in ('send', 'claim', 'serve', 'return', 'read', 'whole')},
                               **{f'slowest_percent_{s}_us': x for s, x in t['slowest1'].items()}, **{f'longest_in_slowest_percent_{s}': x for s, x in t['largest'].items()}})
        elif mode == 'wakes':
            side = lambda s: 'client' if s == 'client' else 'server'
            total = Counter()
            for pair, n in trace['wakes'].items():
                if all(x in ('client', 'server', 'tokio-rt-worker') for x in pair.split('>')): total['_wakes_'.join(map(side, pair.split('>')))] += n
            calls, spent = Counter(), Counter()
            for thread, n in trace['sends'].items(): calls[side(thread)] += n; spent[side(thread)] += trace['send_us'][thread]
            wakes.append({**head, **{f'{a}_wakes_{b}': total[f'{a}_wakes_{b}'] / row['requests'] for a in ('client', 'server') for b in ('client', 'server')}, **{f'{s}_send_call_us': spent[s] / calls[s] for s in ('client', 'server')}})
        else:
            queue.append({**head, 'trace': json.dumps(trace, sort_keys=True)})

rounds = defaultdict(dict)
CELL = 'cpus', 'client', 'clients', 'requests_per_connection', 'percent_of_capacity', 'fixed_rps'
for s in samples:
    key = s['run'], s['runner'], tuple(s[c] for c in CELL), s['round']
    assert (s['build'], s['copy']) not in rounds[key], key
    rounds[key][s['build'], s['copy']] = s
M, N, A, P, O, Q = ('master', 1), ('master', 2), ('axum', 1), ('pull request 552', 1), ('earlier master', 1), ('earlier master', 2)
PAIRS = {'master / Axum': (M, A), 'second copy / master': (N, M), 'pull request 552 / master': (P, M), 'earlier master / Axum': (O, A), 'master / earlier master': (M, O), 'second copy / earlier master': (Q, O)}
VALUES = 'p50_ms', 'p95_ms', 'p99_ms', 'p99_9_ms', 'reused_exchange_p99_ms', 'first_exchange_p99_ms', 'server_cpu_us', 'client_cpu_us', 'server_sleeps', 'client_sleeps'
percent = lambda x: 100 * (math.exp(x) - 1)


def interval(rows):
    by = defaultdict(list)
    for runner, x in rows: by[runner].append(x)
    names, rng = list(by), random.Random(1)
    found = sorted(st.median([x for n in rng.choices(names, k=len(names)) for x in by[n]]) for _ in range(2000))
    means = [st.mean(v) for v in by.values()]; n = len(means)
    half = T[n - 1] * st.stdev(means) / math.sqrt(n)
    return {'median': percent(st.median(x for _, x in rows)), 'interval': [percent(found[49]), percent(found[1949])], 'runner_mean': percent(st.mean(means)),
            'runner_mean_interval': [percent(st.mean(means) - half), percent(st.mean(means) + half)], 'lower_rounds': sum(x < 0 for _, x in rows), 'rounds': len(rows),
            'lower_runners': sum(st.median(v) < 0 for v in by.values()), 'runners': n, 'runner_medians': [percent(min(map(st.median, by.values()))), percent(max(map(st.median, by.values())))]}


def summary(title, runs, eligible=False, **cell):
    want = {'cpus': '2+2', 'client': 'official', 'clients': 16, 'requests_per_connection': 64, 'percent_of_capacity': '', 'fixed_rps': '', **cell}
    chosen = {k: g for k, g in rounds.items() if k[0] in runs and dict(zip(CELL, k[2])) == want}
    entry = {'title': title, 'runs': sorted(runs), **want, 'rounds': 'eligible' if eligible else 'all', 'values': {}}
    for value in VALUES:
        for pair, (one, two) in PAIRS.items():
            rows, levels = [], ([], [])
            for (run, runner, _, _), g in chosen.items():
                if one not in g or two not in g or eligible and (g[one]['client_limits'] or g[two]['client_limits']): continue
                x, y = g[one][value], g[two][value]
                if x == '' or y == '' or not x or not y: continue
                rows.append((f'{run}/{runner}', math.log(x / y))); levels[0].append(x); levels[1].append(y)
            if rows: entry['values'].setdefault(value, {})[pair] = {'medians': [st.median(levels[0]), st.median(levels[1])], **interval(rows)}
    of = [s for g in chosen.values() for s in g.values()]
    entry['samples'] = len(of); entry['errors'] = sum(s['errors'] for s in of)
    entry['below_99_percent_of_the_rate'] = dict(Counter(s['build'] for s in of if s['rps'] < .99 * s['offered_rps']))
    entry['samples_with_client_limits'] = {f'{b} {c}': sum(bool(s['client_limits']) for s in of if (s['build'], s['copy']) == (b, c)) for b, c in sorted({(s['build'], s['copy']) for s in of})}
    result.append(entry)


result = []
for eligible in (False, True):
    for share in (35, 50, 65, 80): summary(f'{share}% of the capacity', {SHARE_1, SHARE_2}, eligible, percent_of_capacity=share)
    for rate in (24000, 12000): summary(f'{rate:,} requests per second', {FIXED}, eligible, fixed_rps=rate)
    summary('24,000 requests per second, 16 requests per connection', {FIXED}, eligible, fixed_rps=24000, requests_per_connection=16)
    summary('16,000 requests per second, 256 clients', {FIXED}, eligible, fixed_rps=16000, clients=256)
summary('24,000 requests per second, one thread of each core per side', {SHARE_1}, cpus=CPUS['cross'], fixed_rps=24000)
for rate, clients in ((24000, 16), (12000, 16), (16000, 256)): summary(f'With the earlier master: {rate:,} requests per second, {clients} clients', {OLD}, fixed_rps=rate, clients=clients)
for client in CLIENT.values():
    for share in (50, 65, 80): summary(f'Three clients: {client}, {share}%', {CLIENTS}, client=client, percent_of_capacity=share)


# Does the change between master and Axum depend on the client? The ratio of the two changes of the same round.
against = []
for share in (50, 65, 80):
    for value in ('p99_ms', 'reused_exchange_p99_ms', 'first_exchange_p99_ms'):
        for other in (CLIENT['short'], CLIENT['exact']):
            of, rows = lambda c: ('2+2', c, 16, 64, share, ''), []
            for (run, runner, cell, repetition), g in rounds.items():
                if run != CLIENTS or cell != of(CLIENT['go']): continue
                h = rounds[run, runner, of(other), repetition]
                rows.append((f'{run}/{runner}', math.log(g[M][value] / g[A][value]) - math.log(h[M][value] / h[A][value])))
            against.append({'percent_of_capacity': share, 'value': value, 'official client over': other, **interval(rows)})


def table(name, rows):
    with open(out / name, 'w', newline='') as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator='\n'); writer.writeheader(); writer.writerows(rows)


for name, rows in (('samples', samples), ('stages', stages), ('queue', queue), ('wakes', wakes), ('capacity', capacity)): table(f'{name}.csv', rows)
flat, per = [], defaultdict(list)
for (run, runner, cell, repetition), g in rounds.items():
    for pair, (one, two) in PAIRS.items():
        if one not in g or two not in g: continue
        change = {f'{v}_change': round(percent(math.log(g[one][v] / g[two][v])), 2) if g[one][v] and g[two][v] else '' for v in VALUES}
        flat.append({'run': run, 'runner': runner, **dict(zip(CELL, cell)), 'round': repetition, 'comparison': pair, 'eligible': not (g[one]['client_limits'] or g[two]['client_limits']), **change})
        per[run, runner, cell, pair].append(change)
table('rounds.csv', flat)
table('runners.csv', [{'run': run, 'runner': runner, 'processor': runners[f'{run}/{runner}']['processor'], **dict(zip(CELL, cell)), 'comparison': pair, 'rounds': len(v),
                       **{f'median_{k}': round(st.median([x[k] for x in v if x[k] != '']), 2) if any(x[k] != '' for x in v) else '' for k in v[0]}} for (run, runner, cell, pair), v in per.items()])
traced = {}
for run, title in ((STAGES_FIXED, 'fixed'), (STAGES_SHARE, 'share')):
    for r in stages:
        if r['run'] == run: traced.setdefault((r['fixed_rps'] or r['percent_of_capacity'], r['requests']), []).append(r)
medians = {f'{cell}, {kind} requests': {b: {'samples': len(v), 'traced': sum(r['traced'] for r in v), **{k: st.median(r[k] for r in v) for k in v[0] if k.endswith('_us') or k.startswith('longest')}}
           for b in ('master', 'axum') for v in [[r for r in rows if (r['build'], r['copy']) == (b, 1)]]} for (cell, kind), rows in traced.items()}
awake = {f'{share}%': {b: {k: st.median(r[k] for r in wakes if (r['build'], r['copy'], r['percent_of_capacity']) == (b, 1, share)) for k in wakes[0] if '_wakes_' in k or k.endswith('call_us')} for b in ('master', 'axum')} for share in (50, 65, 80)}
(out / 'summary.json').write_text(json.dumps({'runners': runners, 'left_out': {f'{r} {n}': c for (r, n), c in left_out.items()}, 'cells': result, 'official_client_over_others': against, 'stages': medians, 'wakes': awake}, indent=1))

one = lambda x: '0.0' if round(x, 1) == 0 else f'{x:+.1f}'.replace('-', '−')
level = lambda x: f'{x:,.0f}' if x >= 99.5 else f'{x:.1f}' if x >= 9.95 else f'{x:.2f}'
change = lambda v: f"{one(v['median'])}% ({one(v['interval'][0])} to {one(v['interval'][1])})"
def cell(entry, value, pair):
    v = entry['values'].get(value, {}).get(pair)
    if not v: return '-'
    unit = 1000 if value.endswith('_ms') else 1
    return f"{level(unit * v['medians'][0])} / {level(unit * v['medians'][1])}<br>{change(v)}, {v['lower_rounds']} of {v['rounds']}"
TITLES = {'p50_ms': 'P50, µs', 'p95_ms': 'P95, µs', 'p99_ms': 'P99, µs', 'p99_9_ms': 'P99.9, µs', 'reused_exchange_p99_ms': 'Reused requests, exchange P99, µs', 'first_exchange_p99_ms': 'First requests, exchange P99, µs',
          'server_cpu_us': 'Server CPU per request, µs', 'client_cpu_us': 'Client CPU per request, µs', 'server_sleeps': 'Sleeps of the server per request', 'client_sleeps': 'Sleeps of the client per request'}
text = ['# Fang and Axum with few clients on 2+2 CPUs', '', f"{len(samples):,} samples without a tracer on {len(runners)} runners, {sum(s['errors'] for s in samples)} failed requests. "
        'A cell has the medians of both builds, the median change over the rounds with a 95% interval over the runners, and the rounds in which the first build is lower.', '']
for pair in PAIRS:
    for eligible in ('all', 'eligible'):
        shown = [e for e in result if e['rounds'] == eligible and pair in e['values'].get('p99_ms', {})]
        if not shown: continue
        text += [f'## {pair}, {eligible} rounds', '', '| Cell | ' + ' | '.join(TITLES.values()) + ' |', '| --- |' + ' ---: |' * len(TITLES)]
        text += [f"| {e['title']} | " + ' | '.join(cell(e, v, pair) for v in TITLES) + ' |' for e in shown] + ['']
mean = lambda v: f"{one(v['runner_mean'])}% ({one(v['runner_mean_interval'][0])} to {one(v['runner_mean_interval'][1])})"
P99 = 'p99_ms', 'reused_exchange_p99_ms', 'first_exchange_p99_ms'
text += ['## Second method: the mean of the runner means with Student\'s t', '', '| Cell | Comparison | ' + ' | '.join(TITLES[v].replace(', µs', '') for v in P99) + ' |', '| --- | --- | ---: | ---: | ---: |']
text += [f"| {e['title']} | {pair} | " + ' | '.join(mean(e['values'][v][pair]) for v in P99) + ' |' for e in result if e['rounds'] == 'all' for pair in e['values']['p99_ms']] + ['']
text += ['## Does the change between master and Axum depend on the client?', '', 'The change with the official client over the change with another client, from the same rounds. Zero means that both clients show the same change.', '',
         '| Rate | Value | Other client | Median over the rounds | Mean of the runners |', '| --- | --- | --- | ---: | ---: |']
text += [f"| {x['percent_of_capacity']}% | {TITLES[x['value']].replace(', µs', '')} | {x['official client over']} | {change(x)}, below zero in {x['lower_rounds']} of {x['rounds']} | {mean(x)} |" for x in against]
(out / 'summary.md').write_text('\n'.join(text) + '\n')
print(len(samples), 'samples', len(stages), 'traced rows', len(queue), 'queue', len(wakes), 'wakes', len(runners), 'runners', 'left out', dict(left_out))
