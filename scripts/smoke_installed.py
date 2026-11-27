"""Installed-wheel acceptance with real HTTP/subprocess IO and explicit native fixtures.

Run with an isolated interpreter containing the wheel. No consumer source checkout, live homes,
production APIs, Docker or model calls. Native status/CLI below are named fixtures,
not evidence of integration against a deployed Hermes installation.
"""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata, resources
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit


def main():
    import hermes_langfuse_toolkit as toolkit
    repository = Path(__file__).resolve().parents[1]
    installed = Path(toolkit.__file__).resolve()
    assert not installed.is_relative_to(repository), installed
    assert metadata.version('hermes-langfuse-toolkit') == '0.1.0'
    vendored = resources.files(toolkit).joinpath('data/langfuse')
    vendor_manifest = json.loads(vendored.joinpath('VENDORED.json').read_text())
    for path, digest in vendor_manifest['files'].items():
        data = vendored.joinpath(path.removeprefix('skills/langfuse/')).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
    assert resources.files(toolkit).joinpath('data/editor/SKILL.md').is_file()
    primary = '---\r\nname: research-policy-researcher\r\ndescription: Use when researching.\r\n---\r\nRules\r\n'
    initial = {'SKILL.md': primary, 'SOUL.md': 'Research\r\n', 'USER.md': 'Operator', 'MEMORY.md': 'Facts'}
    versions, production, methods = {1: initial}, [1], []
    def document(version):
        return {'name': 'research-policy-researcher', 'version': version, 'files': [
            {'path': path, 'content': text, 'sha256Hash': base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}
            for path, text in versions[version].items()]}
    class API(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def answer(self, data):
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        def do_GET(self):
            methods.append('GET')
            assert self.headers['Authorization'] == 'Basic ' + base64.b64encode(b'fixture:fixture').decode()
            query = parse_qs(urlsplit(self.path).query)
            version = int(query['version'][0]) if 'version' in query else production[0]
            self.answer(document(version))
        def do_POST(self):
            methods.append('POST')
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            version = max(versions) + 1
            versions[version] = {item['path']: item['content'] for item in payload['files']}
            self.answer({'version': version})
        def do_PATCH(self):
            methods.append('PATCH')
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert payload == {'labels': ['production']}
            production[0] = int(self.path.rsplit('/', 1)[1])
            self.answer({})
    server = ThreadingHTTPServer(('127.0.0.1', 0), API)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stopped = False
    try:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home, authority = root / 'profiles/analyst', root / 'aggregate'
            home.mkdir(parents=True)
            authority.mkdir()
            status = authority / 'gateway_state.json'
            status.write_text(json.dumps({'gateway_state': 'running', 'active_agents': 0}))
            fixture = root / 'native-fixture'
            gateway = fixture / 'gateway'
            gateway.mkdir(parents=True)
            (gateway / '__init__.py').write_text('')
            (gateway / 'status.py').write_text('import json\ndef read_runtime_status(path):\n try: return json.loads(path.read_bytes())\n except (OSError, ValueError): return None\n')
            native = fixture / 'hermes'
            native.write_text('#!' + sys.executable + '\nimport json,os,sys\nfrom pathlib import Path\np=Path(os.environ["HERMES_HOME"])/"fixture-refresh.jsonl"\nwith p.open("a") as f: f.write(json.dumps({"argv":sys.argv[1:],"profile":os.environ["HERMES_PROFILE"]})+"\\n")\n')
            native.chmod(0o700)
            values = {'role': 'researcher', 'profile': 'analyst', 'home': str(home), 'package': 'research-policy',
                      'langfuse_base_url': f'http://127.0.0.1:{server.server_port}', 'status_home': str(authority),
                      'hermes_cli': str(native)}
            config = root / 'policy.json'
            config.write_text(json.dumps(values))
            env = {key: value for key, value in os.environ.items() if not key.startswith(('MEDIA_', 'HERMES_'))}
            env.update(LANGFUSE_PUBLIC_KEY='fixture', LANGFUSE_SECRET_KEY='fixture', PYTHONPATH=str(fixture), HERMES_PROFILE='wrong-sticky-profile')
            executable = str(Path(sys.executable).parent / 'hermes-langfuse')
            results = []
            def run(command, *arguments, expected=0):
                result = subprocess.run([executable, command, '--config', str(config), *arguments],
                                        cwd=home, env=env, capture_output=True, text=True, timeout=30)
                assert result.returncode == expected, (command, result.returncode, result.stdout, result.stderr)
                answer = json.loads(result.stdout)
                results.append({'command': command, 'result': answer})
                return answer
            assert run('pull')['action'] == 'pull'
            assert (home / 'SOUL.md').read_bytes() == b'Research\r\n'
            assert (home / 'skills/research-policy/SKILL.md').read_bytes() == primary.encode()
            refresh = json.loads((home / 'fixture-refresh.jsonl').read_text())
            assert refresh == {'argv': ['-p', 'analyst', 'sessions', 'refresh-prompts', '--json'], 'profile': 'analyst'}
            assert run('auto')['action'] == 'noop'
            draft = root / 'draft.json'
            mapping = {'SKILL.md': 'skills/research-policy/SKILL.md',
                       'USER.md': 'memories/USER.md', 'MEMORY.md': 'memories/MEMORY.md'}
            reviewed = {mapping.get(path, path): text for path, text in initial.items()}
            reviewed['SOUL.md'] = 'Approved external draft\r\n'
            reviewed['skills/research-policy/SKILL.md'] = primary + 'Approved primary Я\r\n'
            draft.write_text(json.dumps(reviewed))
            before_review = {str(path.relative_to(home)): path.read_bytes() for path in home.rglob('*') if path.is_file()}
            candidate = root / 'candidate.json'
            review = run('candidate', '--bundle', str(draft), '--output', str(candidate))
            assert {str(path.relative_to(home)): path.read_bytes() for path in home.rglob('*') if path.is_file()} == before_review
            assert review['sha256'] == hashlib.sha256(candidate.read_bytes()).hexdigest()
            assert run('push', '--candidate', str(candidate), '--approve-sha256', review['sha256'])['remote_version'] == 2
            assert production[0] == 2 and versions[2]['SOUL.md'] == 'Approved external draft\r\n'
            assert versions[2]['SKILL.md'] == reviewed['skills/research-policy/SKILL.md']
            assert (home / 'skills/research-policy/SKILL.md').read_bytes() == versions[2]['SKILL.md'].encode()
            assert (home / 'SOUL.md').read_bytes() == reviewed['SOUL.md'].encode()
            assert (home / 'memories/USER.md').read_bytes() == initial['USER.md'].encode()
            assert methods.count('POST') == 1 and methods.count('PATCH') == 1
            assert run('apply', '--version', '1')['action'] == 'apply'
            assert production[0] == 2 and (home / 'SOUL.md').read_bytes() == b'Research\r\n'
            assert (home / 'skills/research-policy/SKILL.md').read_bytes() == primary.encode()
            assert len(list((home / '.media-sync/backups').rglob('snapshot.json'))) == 2
            status.write_text('null')
            assert run('pull', expected=1)['action'] == 'deferred'
            assert (home / 'SOUL.md').read_bytes() == b'Research\r\n'
            server.shutdown()
            server.server_close()
            thread.join()
            stopped = True
            config.write_text(json.dumps(dict(values, bootstrap=True)))
            offline = run('sync')
            assert offline['last_good'] == 'validated' and offline['status'] == 'offline-or-rejected'
            print(json.dumps({'installed': str(installed), 'version': metadata.version('hermes-langfuse-toolkit'),
                              'official_skill_files_verified': len(vendor_manifest['files']),
                              'post_count': methods.count('POST'), 'patch_count': methods.count('PATCH'),
                              'primary_crlf_roundtrip': True,
                              'published_primary_sha256': hashlib.sha256(versions[2]['SKILL.md'].encode()).hexdigest(),
                              'native_integration': 'explicit-disposable-fixtures-only', 'checks': results}, sort_keys=True))
    finally:
        if not stopped:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    main()
