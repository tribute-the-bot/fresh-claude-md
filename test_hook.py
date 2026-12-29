import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent / 'hooks' / 'fresh_instructions.py'


class Hook(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.top = Path(t.name).resolve()
        self.repo, self.cwd = self.top / 'repo', self.top / 'repo' / 'app'
        self.home, self.data = self.top / 'home', self.top / 'data'
        self.cwd.mkdir(parents=True)
        self.home.mkdir()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_hook(self, event, **extra):
        env = dict(os.environ, HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.cwd), CLAUDE_PLUGIN_DATA=str(self.data))
        env.pop('CLAUDE_CONFIG_DIR', None)
        p = subprocess.run([sys.executable, str(HOOK)], env=env, capture_output=True, text=True, check=True, timeout=20,
                           input=json.dumps({'hook_event_name': event, 'session_id': 's1', **extra}))
        return json.loads(p.stdout)['hookSpecificOutput']['additionalContext'] if p.stdout else ''

    def after(self, path, before, after):
        self.write(path, before)
        self.run_hook('SessionStart')
        self.write(path, after)
        return self.run_hook('SubagentStart')

    def test_unchanged_is_silent(self):
        self.write(self.cwd / 'CLAUDE.md', 'a')
        self.run_hook('SessionStart')
        self.assertEqual(self.run_hook('SubagentStart'), '')

    def test_no_snapshot_is_silent(self):
        self.write(self.cwd / 'CLAUDE.md', 'a')
        self.assertEqual(self.run_hook('SubagentStart'), '')

    def test_each_location(self):
        for f in (self.cwd / 'CLAUDE.md', self.cwd / '.claude/CLAUDE.md', self.cwd / 'CLAUDE.local.md',
                  self.repo / 'CLAUDE.md', self.cwd / '.claude/rules/a/b.md', self.repo / '.claude/rules/r.md',
                  self.home / '.claude/CLAUDE.md', self.home / '.claude/rules/u.md', self.cwd / 'AGENTS.md'):
            with self.subTest(f=f):
                self.assertIn('NEW', self.after(f, 'OLD', 'NEW'))
                f.unlink()

    def test_agents_ignored_next_to_claude_md(self):
        self.write(self.repo / 'CLAUDE.md', 'x')
        self.assertEqual(self.after(self.cwd / 'AGENTS.md', 'OLD', 'NEW'), '')

    def test_path_scoped_rule_ignored(self):
        front = '---\npaths:\n  - "*.py"\n---\n'
        self.assertEqual(self.after(self.cwd / '.claude/rules/p.md', front + 'OLD', front + 'NEW'), '')

    def test_nested_import(self):
        self.write(self.cwd / 'CLAUDE.md', 'see @docs/a.md.')
        self.write(self.cwd / 'docs/a.md', 'and @b.md')
        self.assertIn('NEW', self.after(self.cwd / 'docs/b.md', 'OLD', 'NEW'))

    def test_import_in_code_ignored(self):
        self.write(self.cwd / 'CLAUDE.md', 'run `@b.md`\n```\n@b.md\n```\n')
        self.assertEqual(self.after(self.cwd / 'b.md', 'OLD', 'NEW'), '')

    def test_external_import_never_sent(self):
        secret = self.home / 'secret'
        self.write(self.cwd / 'CLAUDE.md', f'@{secret} @~/secret @../../home/secret @link.md')
        (self.cwd / 'link.md').symlink_to(secret)
        self.assertEqual(self.after(secret, 'OLD', 'SECRET'), '')

    def test_symlinked_rule_outside_never_sent(self):
        (self.cwd / '.claude/rules').mkdir(parents=True)
        (self.cwd / '.claude/rules/x.md').symlink_to(self.home / 'secret')
        self.assertEqual(self.after(self.home / 'secret', 'OLD', 'SECRET'), '')

    def test_user_file_may_import_anywhere(self):
        self.write(self.home / '.claude/CLAUDE.md', '@~/prefs.md')
        self.assertIn('NEW', self.after(self.home / 'prefs.md', 'OLD', 'NEW'))

    def test_removed(self):
        self.write(self.cwd / 'CLAUDE.md', 'a')
        self.run_hook('SessionStart')
        (self.cwd / 'CLAUDE.md').unlink()
        self.assertIn('No longer in effect', self.run_hook('SubagentStart'))

    def test_long_file_asks_to_read(self):
        out = self.after(self.cwd / 'CLAUDE.md', 'OLD', 'NEW' * 5000)
        self.assertIn('Read tool', out)
        self.assertLess(len(out), 9000)

    def test_broken_import_does_not_crash(self):
        self.assertIn('NEW', self.after(self.cwd / 'CLAUDE.md', 'OLD', 'NEW @~nobody_such/x @' + 'a' * 400))

    def test_devices_and_pipes_do_not_hang(self):
        rules = self.cwd / '.claude/rules'
        rules.mkdir(parents=True)
        (rules / 'zero.md').symlink_to('/dev/zero')
        os.mkfifo(rules / 'pipe.md')
        os.mkfifo(self.cwd / 'CLAUDE.local.md')
        self.assertIn('NEW', self.after(self.cwd / 'CLAUDE.md', 'OLD', 'NEW @.claude/rules/zero.md'))

    def test_excluded_file_not_sent(self):
        self.write(self.cwd / '.claude/settings.local.json', '{"claudeMdExcludes": ["**/repo/CLAUDE.md"]}')
        self.assertEqual(self.after(self.repo / 'CLAUDE.md', 'OLD', 'NEW'), '')

    def test_agents_without_claude_md_get_nothing(self):
        self.after(self.cwd / 'CLAUDE.md', 'OLD', 'NEW')
        for kind in ('Explore', 'Plan'):
            self.assertEqual(self.run_hook('SubagentStart', agent_type=kind), '')

    def test_symlinked_config_dir(self):
        (self.top / 'dotfiles').mkdir()
        (self.home / '.claude').symlink_to(self.top / 'dotfiles')
        self.cwd = self.home / 'proj'
        self.cwd.mkdir()
        self.write(self.home / '.claude/CLAUDE.md', 'user')
        out = self.after(self.cwd / 'AGENTS.md', 'OLD', 'NEW')
        self.assertIn('NEW', out)

    def test_rule_becoming_path_scoped_is_not_removed(self):
        self.assertEqual(self.after(self.cwd / '.claude/rules/p.md', 'OLD', '---\npaths: "*.py"\n---\nOLD'), '')

    def test_symlinked_rule_folder_inside_project(self):
        (self.cwd / '.claude/rules').mkdir(parents=True)
        (self.cwd / 'shared').mkdir()
        (self.cwd / '.claude/rules/shared').symlink_to(self.cwd / 'shared')
        self.assertIn('NEW', self.after(self.cwd / 'shared/r.md', 'OLD', 'NEW'))

    def test_comment_only_edit_is_silent(self):
        self.assertEqual(self.after(self.cwd / 'CLAUDE.md', 'a\n<!-- 1 -->\n', 'a\n<!-- 2\n3 -->\n'), '')

    def test_broken_state_is_silent(self):
        self.write(self.data / 's1', '')
        self.assertEqual(self.run_hook('SubagentStart'), '')


if __name__ == '__main__':
    unittest.main()
