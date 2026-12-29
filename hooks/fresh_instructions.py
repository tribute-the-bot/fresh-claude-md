#!/usr/bin/env python3
"""Claude Code hook: a subagent gets the instruction files as they are on disk now, not the session-start copy.

SessionStart: remember a hash of every instruction file. SubagentStart: send the ones that changed since.
Workaround for anthropics/claude-code#120053.

Files watched: ~/.claude/CLAUDE.md and rules; in the working directory and above it CLAUDE.md, .claude/CLAUDE.md,
CLAUDE.local.md, .claude/rules/**/*.md without `paths:`, AGENTS.md when there is no CLAUDE file; their @imports.
A file from the project is never sent if it resolves outside the project: Claude Code asks before loading
external imports, and a hook must not get around that question.
"""
import fnmatch, hashlib, json, os, re, sys, time
from pathlib import Path

LIMIT = 9000  # the whole message; additionalContext is cut at 10,000 characters
MAX_FILE = 200_000  # bytes; a larger "instruction file" is ignored
MAX_FILES = 200
SKIP_AGENTS = ('Explore', 'Plan')  # Claude Code starts these without CLAUDE.md


def inside(path, base):
    return path == base or base in path.parents


def read(path):
    """Text of a regular file of sane size, else None. Never opens devices or pipes."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE:
            return None
        return path.read_text(encoding='utf-8', errors='replace')
    except (OSError, RuntimeError, ValueError):
        return None


def strip_comments(text):
    """Claude Code drops block HTML comments (outside code blocks) before loading a file."""
    parts = re.split(r'(^(?:```|~~~).*?^(?:```|~~~)[^\n]*$)', text, flags=re.M | re.S)
    parts[::2] = [re.sub(r'^[ \t]*<!--.*?-->[ \t]*\n?', '', x, flags=re.M | re.S) for x in parts[::2]]
    return ''.join(parts)


def excludes(cwd, config):
    """claudeMdExcludes globs from user, project and local settings."""
    found = []
    for f in (config / 'settings.json', cwd / '.claude' / 'settings.json', cwd / '.claude' / 'settings.local.json'):
        try:
            found += [x for x in json.loads(read(f) or '{}').get('claudeMdExcludes', []) if isinstance(x, str)]
        except (ValueError, AttributeError, TypeError):
            pass
    return found


def markdown(folder, fence):
    """*.md under folder, following symlinked folders that stay inside the fence."""
    seen, out = set(), []
    for top, dirs, names in os.walk(folder, followlinks=True):
        real = Path(top).resolve()
        if real in seen or len(seen) > MAX_FILES or (fence and not inside(real, fence)):
            dirs.clear()
            continue
        seen.add(real)
        out += [Path(top) / n for n in names if n.endswith('.md')]
    return sorted(out)[:MAX_FILES]


def imports(text):
    text = re.sub(r'^(```|~~~).*?^\1', '', text, flags=re.M | re.S)
    text = re.sub(r'`[^`\n]*`', '', text)
    return [m.replace('\\ ', ' ').rstrip('.,;:)') for m in re.findall(r'(?<!\S)@((?:\\ |[^\s])+)', text)]


def path_scoped(text):
    m = re.match(r'---\s*\n(.*?)\n---', text, re.S)
    return bool(m and re.search(r'^paths\s*:', m.group(1), re.M))


def collect(cwd, config):
    """{path: text} of the instruction files loaded at launch."""
    found = {}
    skip = excludes(cwd, config)

    def add(path, fence, depth=0):
        # fence: directory the file must resolve into, None for the user's own files
        try:
            real = path.resolve()
        except (OSError, RuntimeError, ValueError):
            return
        if str(path) in found or len(found) >= MAX_FILES or (fence and not inside(real, fence)):
            return
        if any(fnmatch.fnmatch(str(x), g) for g in skip for x in (path, real)):
            return
        text = read(path)
        if text is None:
            return
        found[str(path)] = text = strip_comments(text)
        if depth < 4:
            for name in imports(text)[:MAX_FILES]:
                try:
                    target = Path(name).expanduser()
                except RuntimeError:
                    continue
                add(Path(os.path.normpath(path.parent / target)), fence and cwd, depth + 1)

    def rules(folder, fence):
        for f in markdown(folder, fence) if folder.is_dir() else []:
            text = read(f)
            if text is not None and not path_scoped(text):
                add(f, fence)

    add(config / 'CLAUDE.md', None)
    rules(config / 'rules', None)
    tree = [d for d in [*reversed(cwd.parents), cwd] if d != Path(d.anchor)]
    own = [f for d in tree for f in (d / 'CLAUDE.md', d / '.claude' / 'CLAUDE.md', d / 'CLAUDE.local.md')
           if f.is_file() and f.resolve() != (config / 'CLAUDE.md').resolve()]
    if not own:
        own = [f for d in tree for f in (d / 'AGENTS.md', d / '.claude' / 'AGENTS.md')]
    for f in own:
        add(f, f.parent.parent if f.parent.name == '.claude' else f.parent)
    for d in tree:
        if (d / '.claude').resolve() != config:
            rules(d / '.claude' / 'rules', d)
    return found


def digests(files):
    return {p: hashlib.sha256(t.encode()).hexdigest() for p, t in files.items()}


def message(old, files):
    new = digests(files)
    changed = [p for p in new if old.get(p) != new[p]]
    # a file that still exists but is no longer watched (excluded, now path-scoped) is not called removed
    removed = [p for p in old if p not in new and not os.path.lexists(p)]
    if not changed and not removed:
        return None
    head = 'Instruction files changed on disk after your copy of them was loaded.'
    if removed:
        head += ' No longer in effect, ignore what your copy says from: ' + ', '.join(removed) + '.'
    if not changed:
        return head
    body = ''.join(f'\n\n=== {p} (current) ===\n{files[p]}' for p in changed)
    full = head + ' The current files are below; they replace the older copies wherever they differ.' + body
    if len(full) <= LIMIT:
        return full
    return (head + ' Before doing the task, read these files in full with the Read tool, they replace your copies: '
            + ', '.join(changed))[:LIMIT]


def main():
    ev = json.load(sys.stdin)
    cwd = Path(os.environ.get('CLAUDE_PROJECT_DIR') or ev.get('cwd') or '.').resolve()
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude').resolve()
    if ev['hook_event_name'] == 'SubagentStart' and ev.get('agent_type') in SKIP_AGENTS:
        return
    store = os.environ.get('CLAUDE_PLUGIN_DATA') or config / 'fresh-instructions'
    state = Path(store) / re.sub(r'[^\w-]', '_', ev['session_id'])
    files = collect(cwd, config)
    if ev['hook_event_name'] == 'SessionStart':
        # a resume, /clear or compaction renews the snapshot
        state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for old in state.parent.iterdir():
            if old.is_file() and time.time() - old.stat().st_mtime > 30 * 86400:
                old.unlink(missing_ok=True)
        state.write_text(json.dumps(digests(files)))
        return
    try:
        old = json.loads(state.read_text())
    except (OSError, ValueError):
        return
    text = message(old, files)
    if text:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SubagentStart', 'additionalContext': text}}))


if __name__ == '__main__':
    main()
