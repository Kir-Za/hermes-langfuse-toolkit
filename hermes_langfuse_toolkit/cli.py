"""Explicit JSON-configured CLI; no credential-file discovery or model calls."""
import argparse
from dataclasses import fields
import difflib
import hashlib
import json
import os
from pathlib import Path
import sys
from .config import Config, using
from . import sync, reconcile


def load_config(path):
    data = Path(path).read_bytes()
    if len(data) > 16384:
        raise ValueError('oversized configuration')
    values = json.loads(data)
    if not isinstance(values, dict) or set(values) - {field.name for field in fields(Config)}:
        raise ValueError('unknown configuration keys')
    return Config(**values)


def identity(config):
    return {key: str(getattr(config, key)) for key in ('role', 'profile', 'home', 'package', 'status_home', 'langfuse_base_url')}


def read_json(path, limit):
    with Path(path).open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('oversized JSON input')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=unique)


def candidate(config, output, *, bundle=None):
    # check takes the shared lock if present and never creates or recovers state.
    report = reconcile.reconcile(config.home, config.role, mode='check')
    if report['action'] in {'busy', 'publication-pending', 'recovery-required'}:
        return report
    report, base, central, files = reconcile.inspect(config.home, config.role)
    reviewed = read_json(bundle, sync.MAX_JOURNAL_BYTES) if bundle is not None else files
    sync.validate_files(reviewed)
    if f'\nname: {config.remote_name}\n' not in sync.frontmatter_view(reviewed[f'skills/{config.package}/SKILL.md']):
        raise ValueError('reviewed bundle identity mismatch')
    expected = reconcile.snapshot(config.home, set(files) | set(reviewed) | (set(base['files']) if base else set()))
    # A second read pins the review to the same observed comparison.
    again, next_base, next_central, next_files = reconcile.inspect(config.home, config.role)
    if ((report, base, central, files) != (again, next_base, next_central, next_files) or
            reconcile.snapshot(config.home, expected) != expected):
        raise ValueError('candidate changed while collecting')
    local = files
    files = reviewed
    before = central['files'] if central else {}
    diff = ''.join(''.join(difflib.unified_diff(before.get(name, '').splitlines(keepends=True),
                    files.get(name, '').splitlines(keepends=True), fromfile='remote/' + name,
                    tofile='candidate/' + name)) for name in sorted(set(before) | set(files)))
    manifest = {'schema': 2, 'target': identity(config), 'base_version': base['version'] if base else None,
                'remote': central, 'files': files, 'diff': diff, 'expected_local': local,
                'expected_snapshot': expected, 'expected_base': base}
    encoded = (json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if len(encoded) > sync.MAX_JOURNAL_BYTES:
        raise ValueError('oversized candidate')
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    return {'action': 'candidate', 'role': config.role, 'sha256': hashlib.sha256(encoded).hexdigest(),
            'output': str(output), 'base_version': manifest['base_version'],
            'remote_version': central['version'] if central else None}


def approved(config, path, digest):
    if not path or not digest or not sync.re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('candidate and exact approval SHA256 are both required')
    data = Path(path).read_bytes()
    if len(data) > sync.MAX_JOURNAL_BYTES or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('candidate approval digest mismatch')
    manifest = json.loads(data)
    if manifest.get('schema') not in (1, 2) or manifest.get('target') != identity(config):
        raise ValueError('candidate belongs to another target')
    sync.validate_files(manifest['files'])
    if manifest['schema'] == 2:
        reconcile.validate_publication_precondition(config.home, config.role, manifest)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('check', 'auto', 'push', 'pull', 'sync', 'apply', 'candidate'))
    parser.add_argument('--config', required=True, help='strict JSON file; all identities and homes explicit')
    parser.add_argument('--version', type=int, help='immutable version for apply; does not promote')
    parser.add_argument('--output', type=Path, help='new private candidate review file')
    parser.add_argument('--bundle', type=Path, help='full native-path JSON bundle outside the live home')
    parser.add_argument('--candidate', type=Path)
    parser.add_argument('--approve-sha256')
    args = parser.parse_args(argv)
    config = None
    try:
        config = load_config(args.config)
        if args.version is not None and args.command != 'apply':
            raise ValueError('version applies only to apply')
        if (args.candidate or args.approve_sha256) and args.command != 'push':
            raise ValueError('candidate approval applies only to push')
        if args.bundle and args.command != 'candidate':
            raise ValueError('bundle applies only to candidate')
        if args.output and args.command != 'candidate':
            raise ValueError('output applies only to candidate')
        with using(config):
            if args.command == 'sync':
                result = sync.synchronize(config.home, config.role)
            elif args.command == 'apply':
                result = reconcile.apply_version(config.home, config.role, args.version)
            elif args.command == 'candidate':
                if not args.output:
                    raise ValueError('candidate requires explicit output')
                result = candidate(config, args.output, bundle=args.bundle)
            else:
                approval = approved(config, args.candidate, args.approve_sha256) if args.candidate or args.approve_sha256 else None
                result = reconcile.reconcile(config.home, config.role, mode=args.command, approval=approval)
        success = (result.get('action') in {'noop', 'adopt', 'push', 'pull', 'apply', 'candidate'} or
                   result.get('activation') == 'native-next-turn-refresh')
    except Exception as exc:
        valid = False
        if config is not None:
            with using(config):
                valid = sync.last_good_valid(config.home, config.role)
        result = {'action': 'error', 'error_type': type(exc).__name__}
        if isinstance(exc, reconcile.UnsupportedSkill):
            result['excluded'] = exc.paths
        if args.command == 'sync':
            result.update(status='startup-blocked' if config and config.bootstrap and not valid else 'offline-or-rejected',
                          last_good='validated' if valid else 'unverified')
        success = bool(args.command == 'sync' and config and config.bootstrap and valid)
    print(json.dumps(result, sort_keys=True), flush=True)
    raise SystemExit(0 if success else 1)


if __name__ == '__main__':
    main()
