"""Which processes of every Bazel build ran, and which results came from the disk cache. For issue 681.

`inventory.py add LOG CODE FOLDER ARGUMENTS...` prints one line of JSON for one build. `inventory.py report LINES FOLDER` writes builds.csv and
processes.csv and fails if a result of anything but the pinned standard library came from the cache."""
import csv, json, os, sys
from collections import Counter
from pathlib import Path

PROOFS = {'RattleTheorem': 'theorem', 'RattleContracts': 'contracts', 'RattleTyping': 'typing', 'RattleVerdict': 'verdict'}


def processes(log):
    """Bazel writes one JSON object after another."""
    text, at, decoder = Path(log).read_text(), 0, json.JSONDecoder()
    while True:
        while at < len(text) and text[at].isspace(): at += 1
        if at == len(text): return
        one, at = decoder.raw_decode(text, at); yield one


def add(log, code, folder, *arguments):
    rows = [dict(kind=p.get('mnemonic', ''), label=p.get('targetLabel', ''), cached=bool(p.get('cacheHit')), code=p.get('exitCode') or 0,
                 seconds=float(str((p.get('metrics') or {}).get('executionWallTime', '0s')).rstrip('s') or 0)) for p in processes(log)]
    print(json.dumps(dict(folder=folder, arguments=arguments, code=int(code), processes=rows)))


def report(lines, out):
    out = Path(out); out.mkdir(parents=True); wrong = []
    builds, single = csv.writer(open(out / 'builds.csv', 'w', newline='')), csv.writer(open(out / 'processes.csv', 'w', newline=''))
    builds.writerow(['build', 'folder', 'command', 'targets', 'exit_code', 'standard_library_ran', 'standard_library_cached', 'other_ran', 'other_failed', 'other_cached', *(f'other_{x}_ran' for x in PROOFS.values())])
    single.writerow(['build', 'kind', 'label', 'standard_library', 'cached', 'exit_code', 'seconds'])
    total = Counter()
    for number, line in enumerate(open(lines), 1):
        b = json.loads(line); command = next(a for a in b['arguments'] if a in ('build', 'test')); targets = ' '.join(a for a in b['arguments'] if a.startswith(('//', '@')))
        folder = b['folder']
        for name in ('RUNNER_TEMP', 'GITHUB_WORKSPACE'): folder = folder.replace(os.environ.get(name) or '\0', '$' + name)
        count = Counter()
        for p in b['processes']:
            std = p['label'].startswith('@@rattle+//'); group = 'std' if std else 'other'
            count[group, 'cached' if p['cached'] else 'ran'] += 1
            if not std and p['code']: count['other', 'failed'] += 1
            if not std and not p['cached'] and p['kind'] in PROOFS: count[PROOFS[p['kind']]] += 1
            if p['cached'] and not std: wrong.append((number, p['kind'], p['label']))
            single.writerow([number, p['kind'], p['label'], int(std), int(p['cached']), p['code'], p['seconds']])
        row = [count['std', 'ran'], count['std', 'cached'], count['other', 'ran'], count['other', 'failed'], count['other', 'cached'], *(count[x] for x in PROOFS.values())]
        builds.writerow([number, folder, command, targets, b['code'], *row]); total.update({i: v for i, v in enumerate(row)})
        print(f'{number:3} {folder[-58:]:58} {command:5} exit {b["code"]}  standard library: {row[0]:3} ran {row[1]:3} cached  everything else: {row[2]:3} ran ({row[3]} failed) {row[4]:3} cached  {targets[-60:]}')
    print('total', [total[i] for i in range(9)])
    if wrong: print('FROM THE CACHE, BUT NOT THE STANDARD LIBRARY:', wrong); sys.exit(1)
    print('Only results of the standard library came from the cache.')


{'add': add, 'report': report}[sys.argv[1]](*sys.argv[2:])
