"""Prove wheel/native profile alignment in the pinned image, with disposable homes only.

No production mounts, network, model calls or package installation inside the image.
The actual native resolver and actual sessions refresh CLI are exercised, not mocks.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

IMAGE = 'nousresearch/hermes-agent@sha256:3e9fe4c6ef36490f43aa0d0d80f9df64e9c92a576eee3042f1a97c8813c05355'
CODE = r'''
import hashlib, json, os, shutil, sys
from pathlib import Path
sys.path.insert(0, '/toolkit.whl')
from hermes_langfuse_toolkit import Config, using, sync
import hermes_cli.profiles as native
root = Path('/proof')
independent = root / 'independent'
fleet = root / 'fleet'
named = fleet / 'profiles/analyst'
other = fleet / 'profiles/other'
for home in (independent, named, other, independent / 'profiles/other', independent / 'profiles/analyst'):
    home.mkdir(parents=True, exist_ok=True)
    (home / 'config.yaml').write_text('{}\n')
(fleet / 'active_profile').write_text('other')
(independent / 'active_profile').write_text('other')
cli = shutil.which('hermes')
assert cli, 'native Hermes CLI missing'
results = []
files = {'SOUL.md':'Native resolver proof\r\n', 'memories/USER.md':'Fixture operator',
         'memories/MEMORY.md':'Fixture facts', 'skills/research-policy/SKILL.md':
         '---\nname: research-policy-researcher\ndescription: Use when testing native routing.\n---\nFixture'}
# A named refresh must not hit its root or the conflicting sticky profile.
for home, profile in ((named, 'analyst'), (independent, 'default')):
    os.environ['HERMES_HOME'] = str(home)
    os.environ['HERMES_PROFILE'] = 'wrong-inherited-profile'
    resolved = Path(native.resolve_profile_env(profile))
    assert resolved == home, (home, profile, resolved)
    config = Config(role='researcher', profile=profile, home=home, package='research-policy',
                    langfuse_base_url='https://example.invalid', status_home=home, hermes_cli=cli)
    with using(config):
        sync.activate(home, config.role, 1, files, refresh=True)
    assert (home / 'state.db').is_file(), ('refresh missed activated home', home)
    assert not (home / 'profiles/other/state.db').exists()
    assert json.loads((home / '.media-sync/active.json').read_bytes())['refresh_pending'] is False
    assert (home / 'SOUL.md').read_bytes() == files['SOUL.md'].encode()
    results.append({'home':str(home), 'profile':profile, 'native_resolved_home':str(resolved),
                    'native_state_db_created':True, 'native_refresh_completed':True})
assert not (fleet / 'state.db').exists()
assert not (other / 'state.db').exists()
rejected = []
for home, profile in ((independent, 'analyst'), (named, 'default'), (other, 'analyst')):
    os.environ['HERMES_HOME'] = str(home)
    actual = str(native.resolve_profile_env(profile))
    assert actual != str(home)
    before = {str(p.relative_to(root)):p.read_bytes() for p in root.rglob('*') if p.is_file()}
    try:
        Config(role='researcher', profile=profile, home=home, package='research-policy',
               langfuse_base_url='https://example.invalid', status_home=home, hermes_cli=cli)
    except ValueError:
        rejected.append({'home':str(home), 'profile':profile, 'native_would_resolve':actual})
    else:
        raise AssertionError('unsafe native profile mapping accepted')
    assert {str(p.relative_to(root)):p.read_bytes() for p in root.rglob('*') if p.is_file()} == before
print(json.dumps({'native_profiles_sha256':hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest(),
                  'native_cli':cli, 'accepted':results, 'rejected_without_mutation':rejected,
                  'scope':'isolated pinned native resolver and real CLI; no provider turns or Langfuse writes'},sort_keys=True))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wheel', type=Path, default=Path(__file__).resolve().parents[1] / 'dist/hermes_langfuse_toolkit-0.1.0-py3-none-any.whl')
    args = parser.parse_args()
    wheel = args.wheel.resolve(strict=True)
    command = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
               '--user', '10000:10000', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
               '--tmpfs', '/proof:uid=10000,gid=10000,mode=0700',
               '--mount', f'type=bind,source={wheel},target=/toolkit.whl,readonly',
               '--workdir', '/opt/hermes', '--env', 'TMPDIR=/proof',
               '--env', 'HERMES_HOME=/proof/independent', '--env', 'HERMES_PROFILE=default',
               '--env', 'PYTHONDONTWRITEBYTECODE=1', '--entrypoint', '/opt/hermes/.venv/bin/python',
               IMAGE, '-B', '-c', CODE]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    evidence = json.loads(result.stdout)
    evidence.update(image=IMAGE, wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest())
    print(json.dumps(evidence, sort_keys=True))


if __name__ == '__main__':
    main()
