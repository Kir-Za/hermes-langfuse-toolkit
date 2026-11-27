"""Exercise the real CLI over a disposable local HTTP Skills endpoint."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


class CLITests(unittest.TestCase):
    def test_standalone_candidate_digest_and_explicit_profile(self):
        self.assertTrue((Path(__file__).parents[1] / 'hermes_langfuse_toolkit/cli.py').exists(), 'CLI missing')
        files = {'SOUL.md': 'remote\r\n', 'USER.md': 'operator', 'MEMORY.md': 'facts',
                 'SKILL.md': '---\nname: research-policy-researcher\ndescription: Use when researching.\n---\nRules'}
        document = {'name': 'research-policy-researcher', 'version': 3, 'files': [
            {'path': path, 'content': text, 'sha256Hash': base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}
            for path, text in files.items()]}
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                requests.append(self.path)
                data = json.dumps(document).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                home = root / 'independent-home'
                home.mkdir()
                config = root / 'policy.json'
                config.write_text(json.dumps({'role': 'researcher', 'profile': 'default', 'home': str(home),
                    'package': 'research-policy', 'langfuse_base_url': f'http://127.0.0.1:{server.server_port}',
                    'status_home': str(root / 'authority')}))
                env = dict(os.environ, LANGFUSE_PUBLIC_KEY='fixture', LANGFUSE_SECRET_KEY='fixture')
                def run(*args):
                    return subprocess.run([sys.executable, '-m', 'hermes_langfuse_toolkit', *args, '--config', str(config)],
                                          env=env, capture_output=True, text=True)
                report = run('check')
                self.assertEqual(report.returncode, 0, report.stderr + report.stdout)
                self.assertEqual(json.loads(report.stdout)['action'], 'pull')
                self.assertFalse((home / '.media-sync').exists())
                # A candidate is complete local bytes, never an implicit adoption of remote.
                mapping = {'USER.md': 'memories/USER.md', 'MEMORY.md': 'memories/MEMORY.md',
                           'SKILL.md': 'skills/research-policy/SKILL.md'}
                for path, text in files.items():
                    destination = home / mapping.get(path, path)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(text.encode())
                (home / 'SOUL.md').write_bytes(b'local candidate\r\n')
                candidate = root / 'review.json'
                report = run('candidate', '--output', str(candidate))
                self.assertEqual(report.returncode, 0, report.stderr + report.stdout)
                digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
                self.assertEqual(json.loads(report.stdout)['sha256'], digest)
                self.assertEqual(candidate.stat().st_mode & 0o777, 0o600)
                saved = json.loads(candidate.read_text())
                self.assertEqual(saved['files']['SOUL.md'], 'local candidate\r\n')
                self.assertIn('-remote', saved['diff'])
                self.assertIn('+local candidate', saved['diff'])
                rejected = run('push', '--candidate', str(candidate), '--approve-sha256', '0' * 64)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertEqual(json.loads(rejected.stdout)['error_type'], 'ValueError')
                # Without the installed native reader, mutations defer instead of inventing idle.
                deferred = run('push', '--candidate', str(candidate), '--approve-sha256', digest)
                self.assertEqual(json.loads(deferred.stdout)['action'], 'deferred')
                self.assertNotEqual(deferred.returncode, 0)
                self.assertEqual(requests.count('/api/public/skills/research-policy-researcher?label=production'), 4)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
