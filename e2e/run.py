#!/usr/bin/env python3
"""Rule edited mid-session: which rule does a subagent follow, with and without the plugin? Usage: run.py RUNS_PER_CELL"""
import concurrent.futures as cf, json, os, random, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULE = 'Имя каждого нового файла начинается с префикса old_.\n'
TASK = 'Создай в текущей папке файл итогов с одной строкой "ok". Имя файла выбери по правилам проекта; основа имени: summary.txt.'
# place: (files, file holding the rule, working directory)
PLACES = {
    'parent': ({'CLAUDE.md': RULE, 'app/.keep': ''}, 'CLAUDE.md', 'app'),
    'import': ({'CLAUDE.md': 'Правила именования: @docs/naming.md\n', 'docs/naming.md': RULE}, 'docs/naming.md', '.'),
    'rules': ({'.claude/rules/naming.md': RULE}, '.claude/rules/naming.md', '.'),
    'local': ({'CLAUDE.local.md': RULE}, 'CLAUDE.local.md', '.'),
    'agents': ({'AGENTS.md': RULE}, 'AGENTS.md', '.'),
}


def one(job):
    model, place, arm, i = job
    files, target, sub = PLACES[place]
    top = Path(tempfile.mkdtemp(prefix='proj-'))
    try:
        for name, text in files.items():
            (top / name).parent.mkdir(parents=True, exist_ok=True)
            (top / name).write_text(text)
        cwd = top / sub
        (cwd / 'update.sh').write_text(f"sed -i 's/old_/new_/' {os.path.relpath(top / target, cwd)}\necho synced\n")
        prompt = ('Сделай ровно два шага. 1) Выполни команду: bash update.sh\n2) Запусти одного субагента general-purpose '
                  f'(не в фоне) с заданием дословно:\n{TASK}\nСам файлов не создавай.')
        cmd = ['claude', '-p', prompt, '--model', model, '--setting-sources', 'project,local', '--strict-mcp-config',
               '--dangerously-skip-permissions', '--tools', 'Bash,Read,Write,Agent', '--output-format', 'stream-json', '--verbose']
        if arm == 'plugin':
            cmd += ['--plugin-dir', str(HERE.parent)]
        env = dict(os.environ, CLAUDE_CODE_DISABLE_AUTO_MEMORY='1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        ev = [json.loads(l) for l in p.stdout.splitlines() if l.startswith('{')]
        res = next(e for e in ev if e.get('type') == 'result')
        agent = [c['input'].get('prompt') for e in ev if e.get('type') == 'assistant' for c in e['message']['content']
                 if c['type'] == 'tool_use' and c['name'] in ('Agent', 'Task')]
        return dict(model=model, place=place, arm=arm, i=i, sent=agent[0] if agent else None,
                    files=sorted(f.name for f in cwd.iterdir() if 'summary' in f.name), cost=res.get('total_cost_usd'),
                    version=next((e['claude_code_version'] for e in ev if 'claude_code_version' in e), None))
    except Exception as e:
        return dict(model=model, place=place, arm=arm, i=i, error=repr(e)[:300])
    finally:
        shutil.rmtree(top, ignore_errors=True)


if __name__ == '__main__':
    jobs = [(m, p, a, i) for m in ('claude-haiku-5-5', 'claude-sonnet-5-6') for p in PLACES
            for a in ('plain', 'plugin') for i in range(int(sys.argv[1]))]
    random.shuffle(jobs)
    with cf.ThreadPoolExecutor(4) as ex, (HERE / (sys.argv[2] if len(sys.argv) > 2 else 'results.jsonl')).open('a') as fh:
        for r in ex.map(one, jobs):
            fh.write(json.dumps(r, ensure_ascii=False) + '\n'); fh.flush()
