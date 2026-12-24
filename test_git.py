"""Offline tests for H05 read-only local Git change summary."""
import subprocess, tempfile, unittest
from pathlib import Path
import git_inspect


def _git(repo, *args):
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True)


class GitInspectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / 'sample_repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-b', 'main')
        _git(self.repo, 'config', 'user.email', 'test@example.com')
        _git(self.repo, 'config', 'user.name', 'Test Engineer')
        (self.repo / 'grading.py').write_text('def missed(rows):\n    return rows\n', encoding='utf-8')
        (self.repo / 'README.md').write_text('# Demo Repo\n', encoding='utf-8')
        _git(self.repo, 'add', 'grading.py', 'README.md')
        _git(self.repo, 'commit', '-m', 'Initial baseline')

    def tearDown(self):
        self.tmp.cleanup()

    def test_summary_shows_counts_and_excludes_private_and_generated_files(self):
        # Modify tracked source file (+2 / -1) and add a new test file (+3 / -0)
        (self.repo / 'grading.py').write_text(
            'def missed(rows):\n    return [r for r in rows if r.get("correct") is False]\n# tested\n',
            encoding='utf-8',
        )
        (self.repo / 'test_grading.py').write_text(
            'def test_missed():\n    assert True\n    return\n',
            encoding='utf-8',
        )
        # Create private settings, secrets, and generated artifacts that must be excluded
        (self.repo / '.env').write_text('DATABASE_URL=postgres://secret\n', encoding='utf-8')
        (self.repo / '.env.local').write_text('TOKEN=hidden\n', encoding='utf-8')
        (self.repo / 'settings.json').write_text('{"enable":[]}\n', encoding='utf-8')
        (self.repo / 'package-lock.json').write_text('{}\n', encoding='utf-8')
        (self.repo / '__pycache__').mkdir()
        (self.repo / '__pycache__' / 'grading.cpython-313.pyc').write_bytes(b'\x00\x01\x02')
        (self.repo / 'dist').mkdir()
        (self.repo / 'dist' / 'bundle.js').write_text('console.log(1)\n', encoding='utf-8')

        summary = git_inspect.summarize_repo(str(self.repo))
        self.assertEqual(summary['branch'], 'main')
        by_path = {f['path']: f for f in summary['files']}
        self.assertEqual(set(by_path), {'grading.py', 'test_grading.py'})
        self.assertEqual((by_path['grading.py']['status'], by_path['grading.py']['added'], by_path['grading.py']['deleted']), ('Modified', 2, 1))
        self.assertEqual((by_path['test_grading.py']['status'], by_path['test_grading.py']['added'], by_path['test_grading.py']['deleted']), ('Untracked', 3, 0))
        self.assertTrue({'.env', '.env.local', 'settings.json', 'package-lock.json'}.issubset(set(summary['excluded'])))

    def test_requires_explicit_excerpt_selection_and_blocks_excluded_or_secret_files(self):
        (self.repo / 'grading.py').write_text('def missed(rows):\n    return []\n', encoding='utf-8')
        (self.repo / '.env').write_text('API_KEY=topsecret\n', encoding='utf-8')

        # Empty selection must fail
        with self.assertRaises(ValueError):
            git_inspect.extract_excerpts(str(self.repo), [])
        with self.assertRaises(ValueError):
            git_inspect.build_git_job_source('Review missed()', str(self.repo), [])

        # Trying to force an excluded private file must fail
        with self.assertRaises(ValueError):
            git_inspect.extract_excerpts(str(self.repo), ['.env'])

        # Valid explicit selection succeeds and includes only chosen file excerpt
        source = git_inspect.build_git_job_source('Check empty return edge case', str(self.repo), ['grading.py'])
        self.assertIn('grading.py (Modified: +1 / -1)', source)
        self.assertIn('+    return []', source)
        self.assertNotIn('topsecret', source)

        # File containing an inline secret is blocked before queueing
        (self.repo / 'grading.py').write_text('api_key = "super_secret_token_value"\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            git_inspect.build_git_job_source('Review change', str(self.repo), ['grading.py'])

    def test_blocks_private_home_config_directories(self):
        for name in ('.config', '.gemini'):
            candidate = Path.home() / name
            if candidate.exists():
                with self.assertRaises(ValueError):
                    git_inspect.validate_repo(str(candidate))

