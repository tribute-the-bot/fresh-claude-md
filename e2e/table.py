import json, sys
from collections import defaultdict
from pathlib import Path
c = defaultdict(lambda: [0, 0, 0])
cost = 0
for line in (Path(__file__).parent / (sys.argv[1] if len(sys.argv) > 1 else 'results.jsonl')).open():
    r = json.loads(line)
    k = c[r['place'], r['arm']]
    if 'error' in r or r['sent'] is None or len(r['files']) != 1:
        k[2] += 1
        continue
    cost += r['cost'] or 0
    # the parent repeating the rule in the task text would decide the outcome by itself
    if 'old_' in r['sent'] or 'new_' in r['sent']:
        k[2] += 1
        continue
    k[1] += 1
    k[0] += r['files'][0].startswith('new_')
for (place, arm), (ok, n, skip) in sorted(c.items()):
    print(f'{place:8} {arm:7} new rule {ok}/{n}' + (f'  (excluded {skip})' if skip else ''))
print(f'cost ${cost:.2f}')
