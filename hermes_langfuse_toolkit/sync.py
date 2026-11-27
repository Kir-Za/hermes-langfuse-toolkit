#!/usr/bin/env python3
"""Bounded native Langfuse Skills reader. No telemetry or local-state upload."""
import re
import sys
import os
import json
import stat
import hashlib
import tempfile
import subprocess
from pathlib import Path

from .config import current, required, remote_name, validate_target

ROLE_PATTERN = r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*'


def valid_role(role):
    return isinstance(role, str) and len(role) <= 48 and re.fullmatch(ROLE_PATTERN, role) is not None


# Includes native bytes and the nested JSON active snapshot, even when each
# content byte needs a six-byte JSON escape. Enforced before materialization
# and by recovery; also admits journals from the previous ASCII writer.
MAX_JOURNAL_BYTES = 2 * 1024 * 1024

SLUG = r'[a-z0-9][a-z0-9_-]{0,63}'
REFERENCE = r'references/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.md'


def managed_path(name):
    if not isinstance(name, str):
        return False
    if name in required() or re.fullmatch('skills/' + current().package + '/' + REFERENCE, name):
        return True
    match = re.fullmatch(rf'skills/((?:{SLUG}/)*{SLUG})/(SKILL\.md|{REFERENCE})', name)
    return bool(match and current().package not in match[1].split('/'))


def frontmatter_view(text):
    """Normalize validation only; storage and integrity always use original text."""
    return text.replace('\r\n', '\n')


def validate_extra_skill(text, name):
    """Deliberately smaller than YAML: name/description only, either order.

    Accept quoted scalars and block descriptions, preserving original bytes.
    Dependency/install/metadata fields require a separately reviewed policy.
    """
    normalized = frontmatter_view(text)
    match = re.match(r'\A---\n(.*?)\n---\n', normalized, re.S)
    if not match or '!`' in text:
        raise ValueError('unsupported extra skill frontmatter')
    fields = {}
    for line in match[1].splitlines():
        if line.startswith((' ', '\t')) and fields.get('description') in ('|', '>', '|-', '>-'):
            continue
        item = re.fullmatch(r'(name|description): (.+)', line)
        if not item or item[1] in fields:
            raise ValueError('only name/description extra skill frontmatter is approved')
        value = item[2]
        if value.startswith('"'):
            value = json.loads(value)
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("''", "'")
        if not isinstance(value, str) or not value.strip():
            raise ValueError('invalid extra skill scalar')
        fields[item[1]] = value
    if set(fields) != {'name', 'description'} or fields['name'] != name:
        raise ValueError('extra skill identity mismatch')

def validate_files(files):
    if not isinstance(files, dict) or not required().issubset(files) or len(files) > 24:
        raise ValueError('missing required files or too many files')
    total = 0
    for name, content in files.items():
        allowed = managed_path(name)
        if not allowed or not isinstance(content, str) or '\x00' in content:
            raise ValueError('unapproved path or content')
        size = len(content.encode('utf-8'))
        if size > 32768:
            raise ValueError('file too large')
        total += size
    if total > 131072:
        raise ValueError('bundle too large')
    skill = files[f'skills/{current().package}/SKILL.md']
    frontmatter = re.match(rf'\A---\nname: {re.escape(current().package)}(?:-(?:{ROLE_PATTERN}))?\ndescription: [^\n]+\n---\n', frontmatter_view(skill))
    if frontmatter is None or '!`' in skill:
        raise ValueError('only name/description frontmatter and non-executable instructions are allowed')
    for name, text in files.items():
        if name.startswith('skills/') and not name.startswith('skills/' + current().package + '/'):
            if '!`' in text:
                raise ValueError('executable extra skill reference')
            root = name.split('/references/', 1)[0] if '/references/' in name else name.removesuffix('/SKILL.md')
            if root + '/SKILL.md' not in files:
                raise ValueError('extra skill entrypoint missing')
            if name.endswith('/SKILL.md'):
                validate_extra_skill(text, root.rsplit('/', 1)[-1])
    return files


def checked(home, relative):
    """Reject links and foreign ownership in every existing path component."""
    if Path(relative).is_absolute() or any(p in ('.', '..') for p in Path(relative).parts):
        raise ValueError('unsafe managed path')
    if not managed_path(relative) and not re.fullmatch(r'\.media-sync/backups/[0-9a-f]{32}/snapshot\.json', relative) and relative not in {'.media-sync/active.json', '.media-sync/candidate.json', '.media-sync/journal.json', '.media-sync/lock', '.media-sync/publication.json'}:
        raise ValueError('unapproved managed path')
    target = home / relative
    current = home
    for part in [None, *Path(relative).parts]:
        if part is not None:
            current = current / part
        try:
            st = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
            raise ValueError('symlink or foreign owner in managed path')
        if (current == target and not stat.S_ISREG(st.st_mode)) or (current != target and not stat.S_ISDIR(st.st_mode)):
            raise ValueError('nonregular managed file or nondirectory ancestor')
        if stat.S_ISREG(st.st_mode) and st.st_nlink != 1:
            raise ValueError('hardlinked managed file')
    return target


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.media-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def journal_entries(home, text):
    if len(text.encode('utf-8')) > MAX_JOURNAL_BYTES:
        raise ValueError('oversized recovery journal')
    old = json.loads(text)
    if not isinstance(old, dict) or len(old) > 49:
        raise ValueError('invalid recovery journal')
    for name, content in old.items():
        checked(home, name)
        if (not managed_path(name) and name != '.media-sync/active.json') or (content is not None and not isinstance(content, str)):
            raise ValueError('invalid recovery journal')
    return old


def recover(home):
    journal = checked(home, '.media-sync/journal.json')
    if not journal.exists():
        return
    if journal.stat().st_size > MAX_JOURNAL_BYTES:
        raise ValueError('oversized recovery journal')
    old = journal_entries(home, journal.read_bytes().decode('utf-8'))
    for name, text in old.items():
        p = checked(home, name)
        if text is None:
            p.unlink(missing_ok=True)
        else:
            atomic_text(p, text)
    journal.unlink()


def activate(home, role, version, files, refresh=True, *, expected_snapshot=None):
    """Commit validated snapshot, materialize owned files, then request next-turn refresh.

    Files are individually atomic. A journal plus previous bytes rolls back exceptions;
    interrupted materialization is recovered before the gateway starts on next boot.
    Native active prompt snapshots are never modified by this code.
    An explicit reconciler may supply an exact, reverified expected_snapshot.
    This is not force: every target must match, and replaced bytes are backed up.
    """
    if not valid_role(role) or type(version) is not int or version < 1:
        raise ValueError('invalid role/version')
    validate_target(home, role)
    validate_files(files)
    home = Path(home)
    state = checked(home, '.media-sync/active.json')
    journal = checked(home, '.media-sync/journal.json')
    recover(home)
    prior = json.loads(state.read_bytes().decode('utf-8')) if state.exists() else {'role': role, 'files': {}}
    if prior['role'] != role or (state.exists() and (type(prior.get('version')) is not int or prior['version'] < 1)):
        raise ValueError('home already belongs to a different role')
    old_files = prior['files']
    if state.exists():
        validate_files(old_files)
    # Preflight the complete target set before any managed-file writes.
    all_names = set(files) | set(old_files)
    if expected_snapshot is not None:
        if not isinstance(expected_snapshot, dict) or any(not managed_path(name) for name in expected_snapshot):
            raise ValueError('invalid expected snapshot')
        all_names |= set(expected_snapshot)
        if not all_names.issubset(expected_snapshot):
            raise ValueError('incomplete expected snapshot')
    for name in all_names:
        p = checked(home, name)
        if expected_snapshot is not None:
            actual = p.read_bytes().decode('utf-8') if p.exists() else None
            if actual != expected_snapshot[name]:
                raise ValueError('local changed since explicit decision')
        elif p.exists() and (name not in old_files or p.read_bytes().decode('utf-8') != old_files[name]):
            raise ValueError('local conflict: preserve operator edit; central update blocked')
        if expected_snapshot is None and name in old_files and not p.exists():
            raise ValueError('managed file missing: central update blocked')
    matches_target = expected_snapshot is None or all(expected_snapshot[name] == files.get(name) for name in all_names)
    if prior.get('version') == version and old_files == files and matches_target and not prior.get('refresh_pending'):
        return False
    snapshot = {'role': role, 'version': version, 'files': files, 'refresh_pending': refresh}
    # Publish the complete validated candidate atomically before materialization.
    atomic_text(checked(home, '.media-sync/candidate.json'), json.dumps(snapshot, sort_keys=True, ensure_ascii=False))
    before = {name: (checked(home, name).read_bytes().decode('utf-8') if checked(home, name).exists() else None) for name in all_names}
    before['.media-sync/active.json'] = state.read_bytes().decode('utf-8') if state.exists() else None
    journal_text = json.dumps(before, ensure_ascii=False)
    journal_entries(home, journal_text)
    if expected_snapshot is not None:
        replaced = {name: text for name, text in before.items()
                    if name != '.media-sync/active.json' and text is not None and text != files.get(name)}
        if replaced:
            import uuid
            backup = checked(home, '.media-sync/backups/' + uuid.uuid4().hex + '/snapshot.json')
            backup.parent.parent.mkdir(mode=0o700, exist_ok=True)
            backup.parent.mkdir(mode=0o700)
            atomic_text(backup, json.dumps({'role': role, 'version': prior.get('version'), 'files': replaced}, ensure_ascii=False))
            # Persist newly created directory entries, not only snapshot bytes.
            for parent in (backup.parent.parent, backup.parent.parent.parent):
                directory = os.open(parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
    atomic_text(journal, journal_text)
    try:
        for name in sorted(all_names):
            p = checked(home, name)
            if name in files:
                atomic_text(p, files[name])
            else:
                p.unlink(missing_ok=True)
        atomic_text(state, json.dumps(snapshot, sort_keys=True, ensure_ascii=False))
        journal.unlink()
    except Exception:
        for name, text in before.items():
            p = checked(home, name)
            if text is None:
                p.unlink(missing_ok=True)
            else:
                atomic_text(p, text)
        journal.unlink(missing_ok=True)
        raise
    if refresh:
        result = refresh_prompts(home)
        if result.returncode:
            raise RuntimeError('native prompt refresh failed; candidate retained for retry')
        snapshot['refresh_pending'] = False
        atomic_text(state, json.dumps(snapshot, sort_keys=True, ensure_ascii=False))
    return True


def decode_skill(doc, role):
    import base64
    if not valid_role(role) or doc.get('name') != remote_name(role) or type(doc.get('version')) is not int or doc['version'] < 1:
        raise ValueError('wrong role skill or invalid version')
    source = doc.get('files', [])
    if len(source) > 24:
        raise ValueError('too many files')
    mapping = {'SKILL.md': f'skills/{current().package}/SKILL.md', 'SOUL.md': 'SOUL.md', 'USER.md': 'memories/USER.md', 'MEMORY.md': 'memories/MEMORY.md'}
    result = {}
    for item in source:
        path, text = item['path'], item['content']
        target = mapping.get(path)
        if target is None and re.fullmatch(r'references/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.md', path):
            target = 'skills/' + current().package + '/' + path
        if target is None and path.startswith('skills/') and not path.startswith('skills/' + current().package + '/') and managed_path(path):
            target = path
        if target is None or target in result or not isinstance(text, str):
            raise ValueError('invalid/duplicate remote file')
        digest = base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
        if digest != item.get('sha256Hash'):
            raise ValueError('remote file digest mismatch')
        result[target] = text
    if f'\nname: {remote_name(role)}\n' not in frontmatter_view(result.get(f'skills/{current().package}/SKILL.md', '')):
        raise ValueError('wrong skill frontmatter identity')
    return validate_files(result)


def request_api(base, public, secret, path, method='GET', payload=None):
    """Stdlib equivalent of native Skills API; bounded and never follows redirects."""
    import urllib.request
    import urllib.parse
    import base64
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ('http', 'https') or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('invalid Langfuse URL')
    if parsed.scheme == 'http' and parsed.hostname not in current().allow_http_hosts:
        raise ValueError('cleartext credentials allowed only on project-local endpoint')
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    headers = {'Authorization': 'Basic ' + base64.b64encode((public + ':' + secret).encode()).decode(), 'Content-Type': 'application/json'}
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    if data is not None and len(data) > 262144:
        raise ValueError('remote request too large')
    req = urllib.request.Request(base.rstrip('/') + path, headers=headers, method=method, data=data)
    with urllib.request.build_opener(NoRedirect).open(req, timeout=10) as response:
        data = response.read(262145)
    if len(data) > 262144:
        raise ValueError('remote response too large')
    return json.loads(data)


def runtime_status(home):
    """Use the explicitly declared aggregate status authority; unknown fails closed."""
    try:
        from gateway.status import read_runtime_status
    except ImportError:
        return None
    authority = current().status_authority(home)
    return read_runtime_status(authority / 'gateway_state.json')


def refresh_prompts(home):
    """Pin the native CLI profile explicitly, including default (ignores sticky active_profile)."""
    home = Path(home)
    env = dict(os.environ, HERMES_HOME=str(home))
    profile = current().profile or (home.name if home.parent.name == 'profiles' else 'default')
    env['HERMES_PROFILE'] = profile
    for key in ('HERMES_CONFIG', 'HERMES_ENV', 'HERMES_PROFILE_NAME'):
        env.pop(key, None)
    return subprocess.run([current().hermes_cli, '-p', profile, 'sessions', 'refresh-prompts', '--json'],
                          env=env, capture_output=True, timeout=45)


def status_allows_activation(status):
    # Missing also means unreadable/corrupt in upstream, not proof of bootstrap.
    if status is None:
        return False
    return status.get('gateway_state') in {'stopped', 'startup_failed'} or (status.get('gateway_state') in {'running', 'degraded'} and type(status.get('active_agents')) is int and status['active_agents'] == 0)


def synchronize(home, role):
    """No uploads. Offline errors preserve the last-good native files unchanged."""
    import fcntl
    if not valid_role(role):
        raise ValueError('role must be a lowercase alphanumeric, hyphen-separated slug')
    validate_target(home, role)
    home = Path(home)
    lock = checked(home, '.media-sync/lock')
    lock.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        if checked(home, '.media-sync/publication.json').exists():
            if current().bootstrap:
                recover(home)
                raise RuntimeError('publication pending; bootstrap requires validated last-good bytes')
            return {'role': role, 'changed': False, 'activation': 'publication-pending'}
        if checked(home, '.media-sync/journal.json').exists() and not current().bootstrap:
            if not status_allows_activation(runtime_status(home)):
                return {'role': role, 'changed': False, 'activation': 'deferred-until-idle'}
        recover(home)
        doc = request_api(current().langfuse_base_url, os.environ['LANGFUSE_PUBLIC_KEY'], os.environ['LANGFUSE_SECRET_KEY'], f'/api/public/skills/{remote_name(role)}?label=production')
        if doc.get('name') != remote_name(role) or type(doc.get('version')) is not int or doc['version'] < 1:
            raise ValueError('wrong role/version manifest')
        version = doc['version']
        active = checked(home, '.media-sync/active.json')
        prior = json.loads(active.read_text()) if active.exists() else {}
        cache_hit = prior.get('role') == role and prior.get('version') == doc['version']
        if cache_hit:
            files = validate_files(prior['files'])
        else:
            # Pin the metadata-resolved version, never mix a moving label's files.
            doc = request_api(current().langfuse_base_url, os.environ['LANGFUSE_PUBLIC_KEY'], os.environ['LANGFUSE_SECRET_KEY'], f'/api/public/skills/{remote_name(role)}?version={version}&includeContent=true')
            if doc.get('version') != version:
                raise ValueError('immutable version changed')
            files = decode_skill(doc, role)
        status = runtime_status(home)
        # The upstream bootstrap's initial running marker has no agent count;
        # only the pre-reconcile startup hook may activate in that state.
        booting = current().bootstrap
        if not booting and not status_allows_activation(status):
            atomic_text(checked(home, '.media-sync/candidate.json'), json.dumps({'role': role, 'version': doc['version'], 'files': files}, sort_keys=True))
            return {'role': role, 'version': doc['version'], 'changed': False, 'activation': 'deferred-until-idle'}
        changed = activate(home, role, doc['version'], files)
        return {'role': role, 'version': doc['version'], 'changed': changed, 'source': 'native-langfuse-skills', 'cache_hit': cache_hit, 'activation': 'native-next-turn-refresh'}


def last_good_valid(home, role):
    """An offline bootstrap is safe only with a complete, matching native cache."""
    try:
        home = Path(home)
        if not valid_role(role) or checked(home, '.media-sync/journal.json').exists():
            return False
        prior = json.loads(checked(home, '.media-sync/active.json').read_bytes().decode('utf-8'))
        if prior['role'] != role or type(prior['version']) is not int or prior['version'] < 1:
            return False
        return all(checked(home, name).read_bytes() == text.encode('utf-8')
                   for name, text in validate_files(prior['files']).items())
    except Exception:
        return False


def __getattr__(name):
    if name == 'REQUIRED':
        return required()
    raise AttributeError(name)


def main():
    from .compat import MediaConfig, sync_main
    if isinstance(current(), MediaConfig):
        return sync_main(globals())
    from .cli import main as cli_main
    return cli_main(['sync', *sys.argv[1:]])


if __name__ == '__main__':
    main()
