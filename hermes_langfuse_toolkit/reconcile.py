#!/usr/bin/env python3
"""Explicit bounded instruction reconciliation. The timer remains download-only.

The home flock serializes the timer and this CLI, NOT other hosts or Langfuse UI.
No atomic label compare-and-swap is assumed: use one publisher per role.
"""
import sys
import json
import os
from pathlib import Path
import urllib.error
import stat
import hashlib

from . import sync
from .config import current, required, remote_name, validate_target

BUNDLED_SKILLS = None  # Optional compatibility override; generic policy is explicit.


class UnsupportedSkill(ValueError):
    def __init__(self, paths):
        super().__init__('unsupported skill paths')
        self.paths = paths


def walk_error(error):
    raise error


def skill_inventory(root, owned=False):
    result = {}
    for directory, dirs, names in os.walk(root, followlinks=False, onerror=walk_error):
        for name in [*dirs, *names]:
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or (owned and info.st_uid != os.getuid()):
                raise ValueError('unsafe skill ownership/link')
            if not stat.S_ISDIR(info.st_mode):
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError('unsafe skill file')
                result[str(path.relative_to(root))] = path
                if len(result) > 4096:
                    raise ValueError('oversized skill inventory')
    return result


def pristine(root, relative):
    catalog = BUNDLED_SKILLS or current().bundled_skills
    if catalog is None:
        return False
    shipped = catalog / relative
    if not shipped.is_dir():
        return False
    local = skill_inventory(root, owned=True)
    original = skill_inventory(shipped)
    if local.keys() != original.keys():
        return False
    for name, path in local.items():
        source = original[name]
        if path.stat().st_size != source.stat().st_size:
            return False
        # Hash in bounded chunks, never serialize shipped code/assets for upload.
        def digest(p):
            with p.open('rb') as stream:
                return hashlib.file_digest(stream, 'sha256').digest()
        if digest(path) != digest(source):
            return False
    return True

def api(path, method='GET', payload=None):
    return sync.request_api(current().langfuse_base_url, os.environ['LANGFUSE_PUBLIC_KEY'],
                            os.environ['LANGFUSE_SECRET_KEY'], path, method, payload)


def remote(role):
    path = f'/api/public/skills/{remote_name(role)}'
    try:
        doc = api(path + '?label=production')
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return None
        raise
    if doc.get('name') != remote_name(role) or type(doc.get('version')) is not int or doc['version'] < 1:
        raise ValueError('invalid production identity')
    version = doc['version']
    doc = api(path + f'?version={version}&includeContent=true')
    files = sync.decode_skill(doc, role)
    if doc['version'] != version:
        raise ValueError('immutable version changed')
    return {'version': version, 'files': files}


def baseline(home, role):
    path = sync.checked(home, '.media-sync/active.json')
    if not path.exists():
        return None
    if path.stat().st_size > sync.MAX_JOURNAL_BYTES:
        raise ValueError('oversized active snapshot')
    state = json.loads(path.read_bytes().decode('utf-8'))
    if state.get('role') != role or type(state.get('version')) is not int or state['version'] < 1:
        raise ValueError('invalid baseline role/version')
    sync.validate_files(state['files'])
    return state


def local_files(home, known=()):
    names = set(required()) | set(known)
    skills = home / 'skills'
    sync.checked(home, f'skills/{current().package}/SKILL.md')
    for directory, dirs, leaves in (os.walk(skills, followlinks=False, onerror=walk_error) if skills.exists() else ()):
        dirs[:] = [name for name in dirs if not name.startswith('.')]
        for name in dirs:
            path = Path(directory) / name
            if path.is_symlink() or path.stat().st_uid != os.getuid():
                raise ValueError('unsafe skill directory')
        if 'SKILL.md' not in leaves:
            continue
        root = Path(directory)
        relative = str(root.relative_to(skills))
        sync.checked(home, 'skills/' + relative + '/SKILL.md')
        managed = any(p.startswith('skills/' + relative + '/') for p in known)
        if relative != current().package and not managed and pristine(root, relative):
            dirs[:] = []
            continue
        inventory = skill_inventory(root, owned=True)
        paths = ['skills/' + relative + '/' + p for p in inventory]
        unsupported = sorted(p for p in paths if not sync.managed_path(p) or (home / p).stat().st_mode & 0o111)
        if unsupported:
            raise UnsupportedSkill(unsupported)
        names.update(paths)
        dirs[:] = []
    files = {}
    for name in sorted(names):
        path = sync.checked(home, name)
        if path.exists():
            if path.stat().st_size > 32768:
                raise ValueError('local file too large')
            files[name] = path.read_bytes().decode('utf-8')
    return files


def differences(left, right):
    return sorted(p for p in left.keys() | right.keys() if left.get(p) != right.get(p))


def inspect(home, role):
    base = baseline(home, role)
    central = remote(role)
    old = base['files'] if base else {}
    files = local_files(home, old)
    published = central['files'] if central else {}
    complete = required().issubset(files)
    if complete:
        sync.validate_files(files)
        if f'\nname: {remote_name(role)}\n' not in sync.frontmatter_view(files[f'skills/{current().package}/SKILL.md']):
            raise ValueError('local role frontmatter identity mismatch')
    missing = bool(set(old) - set(files))
    if central and base and (central['version'] < base['version'] or
                             (central['version'] == base['version'] and published != old)):
        action = 'conflict'
    elif central and base is None and not files:
        action = 'pull'
    elif missing or not complete:
        action = 'conflict'
    elif files == published:
        action = 'noop' if base and base['version'] == central['version'] and old == files and not base.get('refresh_pending') else 'adopt'
    elif central is None:
        action = 'push' if base is None else 'conflict'
    elif base is None:
        action = 'conflict'
    elif central['version'] == base['version'] and published == old:
        action = 'push'
    elif files == old and not (set(old) - set(published)):
        action = 'pull'
    else:
        action = 'conflict'
    return {'role': role, 'base_version': base['version'] if base else None,
            'remote_version': central['version'] if central else None, 'action': action,
            'differences': {'local_base': differences(files, old),
                            'remote_base': differences(published, old),
                            'local_remote': differences(files, published)}}, base, central, files


def runtime_status(home):
    return sync.runtime_status(home)


def empty_result(role, action):
    return {'role': role, 'base_version': None, 'remote_version': None, 'action': action,
            'differences': {'local_base': [], 'remote_base': [], 'local_remote': []}}


def snapshot(home, names):
    return {name: (sync.checked(home, name).read_bytes().decode('utf-8')
                   if sync.checked(home, name).exists() else None) for name in names}


def validate_publication_precondition(home, role, decision):
    """Validate persisted pre-approval local bytes independently of reviewed bytes."""
    expected = decision['expected_snapshot']
    local = decision['expected_local']
    base = decision['expected_base']
    if (not isinstance(expected, dict) or len(expected) > 48 or not isinstance(local, dict) or
            any(not sync.managed_path(name) or (text is not None and not isinstance(text, str))
                for name, text in expected.items()) or
            {name: text for name, text in expected.items() if text is not None} != local or
            not set(decision['files']).issubset(expected)):
        raise ValueError('invalid approved local snapshot')
    for name in expected:
        sync.checked(home, name)
    if base is not None:
        if (not isinstance(base, dict) or base.get('role') != role or
                type(base.get('version')) is not int or base['version'] < 1):
            raise ValueError('invalid approved baseline')
        sync.validate_files(base['files'])
        if not set(base['files']).issubset(expected):
            raise ValueError('incomplete approved snapshot')
    if f'\nname: {remote_name(role)}\n' not in sync.frontmatter_view(decision['files'][f'skills/{current().package}/SKILL.md']):
        raise ValueError('approved bundle identity mismatch')


def publication_snapshot(home, role, receipt, base):
    """A receipt keeps pre-approval bytes across retries, never rebaselines drift."""
    files = receipt['files']
    if 'expected_local' not in receipt:
        expected = snapshot(home, set(files) | (set(base['files']) if base else set()))
        if local_files(home, base['files'] if base else ()) != files:
            raise ValueError('local publication candidate changed; receipt retained')
        return expected
    validate_publication_precondition(home, role, receipt)
    actual_base = baseline(home, role)
    actual_local = local_files(home, receipt['expected_snapshot'])
    committed = (actual_base is not None and actual_base['version'] == receipt['version'] and
                 actual_base['files'] == files and actual_local == files)
    if committed:
        return snapshot(home, receipt['expected_snapshot'])
    if (actual_base != receipt['expected_base'] or actual_local != receipt['expected_local'] or
            snapshot(home, receipt['expected_snapshot']) != receipt['expected_snapshot']):
        raise ValueError('approved local snapshot changed; receipt retained')
    return receipt['expected_snapshot']


def publish(home, role, files, expected_remote, base, refresh, *, approval=None):
    """Persist intent before POST; a lost POST reply is deliberately fail-closed.

    Once a version is recorded, retries read it back and resume without another
    POST/PATCH. An ambiguous unrecorded version needs operator investigation.
    """
    import uuid
    sync.validate_files(files)
    names = set(files) | (set(base['files']) if base else set())
    if approval is not None:
        names |= set(approval['expected_snapshot'])
    expected = snapshot(home, names)
    before = dict(expected)
    state = sync.checked(home, '.media-sync/active.json')
    before['.media-sync/active.json'] = state.read_bytes().decode('utf-8') if state.exists() else None
    sync.journal_entries(home, json.dumps(before, ensure_ascii=False))
    receipt_path = sync.checked(home, '.media-sync/publication.json')
    receipt = {'role': role, 'transaction': uuid.uuid4().hex, 'files': files,
               'expected_remote': expected_remote, 'version': None}
    if approval is not None:
        receipt.update({key: approval[key] for key in ('expected_local', 'expected_snapshot', 'expected_base')})
        publication_snapshot(home, role, receipt, base)
    receipt_text = json.dumps(receipt, ensure_ascii=False)
    if len(receipt_text.encode()) > sync.MAX_JOURNAL_BYTES:
        raise ValueError('oversized publication receipt')
    mapping = {f'skills/{current().package}/SKILL.md': 'SKILL.md', 'memories/USER.md': 'USER.md',
               'memories/MEMORY.md': 'MEMORY.md'}
    payload = {'files': [{'path': mapping.get(name, name.removeprefix('skills/' + current().package + '/')),
                          'content': text} for name, text in sorted(files.items())],
               'commitMessage': 'media-sync:' + receipt['transaction']}
    if len(json.dumps(payload, ensure_ascii=False).encode('utf-8')) > 262144:
        raise ValueError('remote request too large')
    sync.atomic_text(receipt_path, receipt_text)
    created = api('/api/public/skills', 'POST', payload)
    version = created.get('version')
    if type(version) is not int or version < 1:
        raise ValueError('invalid assigned version')
    receipt['version'] = version
    sync.atomic_text(receipt_path, json.dumps(receipt, ensure_ascii=False))
    return finish_publication(home, role, receipt, base, refresh)


def read_receipt(home, role):
    path = sync.checked(home, '.media-sync/publication.json')
    if not path.exists():
        return None
    if path.stat().st_size > sync.MAX_JOURNAL_BYTES:
        raise ValueError('oversized publication receipt')
    receipt = json.loads(path.read_bytes().decode('utf-8'))
    if receipt.get('role') != role or not isinstance(receipt.get('transaction'), str) or not sync.re.fullmatch('[0-9a-f]{32}', receipt['transaction']):
        raise ValueError('invalid publication receipt identity')
    version = receipt.get('version')
    if version is not None and (type(version) is not int or version < 1):
        raise ValueError('invalid publication receipt version')
    sync.validate_files(receipt['files'])
    expected_remote = receipt['expected_remote']
    if expected_remote is not None:
        if type(expected_remote.get('version')) is not int or expected_remote['version'] < 1:
            raise ValueError('invalid expected production version')
        sync.validate_files(expected_remote['files'])
    if any(key in receipt for key in ('expected_local', 'expected_snapshot', 'expected_base')):
        validate_publication_precondition(home, role, receipt)
    return receipt


def finish_publication(home, role, receipt, base, refresh):
    files, version = receipt['files'], receipt['version']
    previous = receipt['expected_remote']
    if previous is not None and version <= previous['version']:
        raise ValueError('assigned publication version is not newer')
    expected = publication_snapshot(home, role, receipt, base)
    uploaded = api(f'/api/public/skills/{remote_name(role)}?version={version}&includeContent=true')
    if uploaded.get('version') != version or sync.decode_skill(uploaded, role) != files:
        raise ValueError('uploaded version readback mismatch')
    labels = uploaded.get('labels', [])
    if (not isinstance(labels, list) or any(not isinstance(label, str) for label in labels) or
            set(labels) - {'latest', 'production'}):
        raise ValueError('unexpected publication target labels; operator review required')
    current = remote(role)
    candidate = {'version': version, 'files': files}
    if current not in (candidate, receipt['expected_remote']):
        raise ValueError('publication raced; immutable version retained')
    expected = publication_snapshot(home, role, receipt, base)
    if not sync.status_allows_activation(runtime_status(home)):
        raise ValueError('publication deferred until idle')
    if current != candidate:
        api(f'/api/public/skills/{remote_name(role)}/versions/{version}', 'PATCH', {'labels': ['production']})
    if remote(role) != candidate:
        raise ValueError('production readback mismatch')
    sync.activate(home, role, version, files, refresh=refresh, expected_snapshot=expected)
    sync.checked(home, '.media-sync/publication.json').unlink()
    return version


def reconcile(home, role, mode='auto', refresh=True, *, approval=None):
    import fcntl
    if not sync.valid_role(role) or mode not in {'check', 'auto', 'push', 'pull'}:
        raise ValueError('invalid role or mode')
    validate_target(home, role)
    home = Path(home)
    lock = sync.checked(home, '.media-sync/lock')
    if mode == 'check':
        if sync.checked(home, '.media-sync/journal.json').exists():
            return empty_result(role, 'recovery-required')
        if sync.checked(home, '.media-sync/publication.json').exists():
            return empty_result(role, 'publication-pending')
        # An absent lock is not created by a read-only inspection.
        if not lock.exists():
            return inspect(home, role)[0]
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW)
    else:
        lock.parent.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd) as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return empty_result(role, 'busy')
        if mode == 'check':
            return inspect(home, role)[0]
        if not sync.status_allows_activation(runtime_status(home)):
            return empty_result(role, 'deferred')
        sync.recover(home)
        receipt = read_receipt(home, role)
        if receipt:
            if approval is not None and (approval.get('schema') != 2 or
                    approval.get('files') != receipt['files'] or approval.get('remote') != receipt['expected_remote'] or
                    any(approval.get(key) != receipt.get(key) for key in ('expected_local', 'expected_snapshot', 'expected_base'))):
                raise ValueError('publication pending; approval does not match recorded transaction')
            result = empty_result(role, 'publication-unknown' if receipt['version'] is None else 'push')
            base = baseline(home, role)
            result['base_version'] = base['version'] if base else None
            if receipt['version'] is not None:
                result['remote_version'] = finish_publication(home, role, receipt, base, refresh)
            return result
        result, base, central, files = inspect(home, role)
        if approval is not None:
            if approval.get('schema') == 2:
                validate_publication_precondition(home, role, approval)
                if (mode != 'push' or files != approval['expected_local'] or base != approval['expected_base'] or
                        snapshot(home, approval['expected_snapshot']) != approval['expected_snapshot'] or
                        central != approval.get('remote')):
                    raise ValueError('approved candidate changed; create and approve a new candidate')
                desired = sync.validate_files(approval['files'])
                if central is not None and desired == central['files']:
                    if remote(role) != central or not sync.status_allows_activation(runtime_status(home)):
                        raise ValueError('approved activation changed or deferred')
                    sync.activate(home, role, central['version'], desired, refresh=refresh,
                                  expected_snapshot=approval['expected_snapshot'])
                    result['action'] = 'adopt'
                else:
                    result['action'] = 'push'
                    result['remote_version'] = publish(home, role, desired, central, base, refresh, approval=approval)
                return result
            if (mode != 'push' or approval.get('files') != files or approval.get('remote') != central or
                    approval.get('base_version') != (base['version'] if base else None)):
                raise ValueError('approved candidate changed; create and approve a new candidate')
        if mode == 'push' and files != (central['files'] if central else {}):
            sync.validate_files(files)
            result['action'] = 'push'
        elif mode == 'pull' and result['action'] != 'noop':
            result['action'] = ('pull' if files != central['files'] else 'adopt') if central else 'conflict'
        if result['action'] == 'push':
            result['remote_version'] = publish(home, role, files, central, base, refresh)
        if result['action'] in {'pull', 'adopt'}:
            target = central['files']
            expected = snapshot(home, set(files) | set(target) | (set(base['files']) if base else set()))
            if local_files(home, base['files'] if base else ()) != files or remote(role) != central:
                result['action'] = 'conflict'
                return result
            if not sync.status_allows_activation(runtime_status(home)):
                result['action'] = 'deferred'
                return result
            sync.activate(home, role, central['version'], target, refresh=refresh, expected_snapshot=expected)
        return result


def apply_version(home, role, version, refresh=True):
    """One-shot local activation, not a retained pin; never moves remote labels."""
    import fcntl
    if not sync.valid_role(role) or type(version) is not int or version < 1:
        raise ValueError('invalid selected role/version')
    validate_target(home, role)
    home = Path(home)
    lock = sync.checked(home, '.media-sync/lock')
    lock.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd) as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return empty_result(role, 'busy')
        if not sync.status_allows_activation(runtime_status(home)):
            return empty_result(role, 'deferred')
        if sync.checked(home, '.media-sync/publication.json').exists():
            return empty_result(role, 'publication-pending')
        sync.recover(home)
        base = baseline(home, role)
        known = base['files'] if base else ()
        local = local_files(home, known)
        path = f'/api/public/skills/{remote_name(role)}?version={version}&includeContent=true'
        doc = api(path)
        files = sync.decode_skill(doc, role)
        if doc['version'] != version:
            raise ValueError('selected immutable version mismatch')
        expected = snapshot(home, set(local) | set(files) | set(known))
        again = api(path)
        if (again.get('version') != version or sync.decode_skill(again, role) != files or
                local_files(home, known) != local):
            raise ValueError('selected candidate changed during decision')
        if not sync.status_allows_activation(runtime_status(home)):
            return empty_result(role, 'deferred')
        sync.activate(home, role, version, files, refresh=refresh, expected_snapshot=expected)
        result = empty_result(role, 'apply')
        result.update(base_version=base['version'] if base else None, remote_version=version)
        return result


def main():
    from .compat import MediaConfig, reconcile_main
    if isinstance(current(), MediaConfig):
        return reconcile_main(globals())
    from .cli import main as cli_main
    return cli_main(sys.argv[1:])


if __name__ == '__main__':
    main()
