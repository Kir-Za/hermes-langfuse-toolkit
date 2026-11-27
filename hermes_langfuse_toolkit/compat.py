"""Opt-in legacy adapter. Generic code never infers deployment paths or environments."""
import os
import sys
from pathlib import Path
from .config import current, using, _CURRENT


class MediaConfig:
    package = 'media-role'
    role = None  # Legacy low-level functions validate their explicit role argument.
    profile = None
    home = None
    hermes_cli = 'hermes'
    bundled_skills = Path('/opt/hermes/skills')
    allow_http_hosts = ('127.0.0.1', 'localhost', 'langfuse-web')

    @property
    def status_home(self):
        root = os.environ.get('MEDIA_SYNC_STATUS_HOME')
        return Path(root) if root is not None else None

    def status_authority(self, home):
        """Keep the original shared-gateway authority guard exactly, opt-in only."""
        from .sync import valid_role
        home = Path(home)
        root = os.environ.get('MEDIA_SYNC_STATUS_HOME')
        if root is not None:
            if os.environ.get('MEDIA_GATEWAY') != '1' or root != '/opt/data':
                raise ValueError('invalid shared gateway status authority')
            if home != Path(root) and not (home.parent == Path(root) / 'profiles' and valid_role(home.name)):
                raise ValueError('home outside managed gateway')
            home = Path(root)
        return home

    @property
    def langfuse_base_url(self):
        return os.environ['LANGFUSE_BASE_URL']

    @property
    def bootstrap(self):
        return os.environ.get('MEDIA_SYNC_BOOTSTRAP') == '1'


def media_context():
    return using(MediaConfig())


def enable_media():
    """For a dedicated legacy process only; prefer scoped media_context in tests."""
    _CURRENT.set(MediaConfig())


def export_legacy(namespace, kind):
    """Populate a legacy shim's *own* globals, preserving importlib monkeypatches.

    A sys.modules alias alone does not cover detached module_from_spec loaders.
    Execute only this installed distribution's trusted module bytes, never caller paths.
    """
    if kind not in {'sync', 'reconcile'}:
        raise ValueError('invalid legacy module')
    enable_media()
    from importlib.resources import files
    import importlib
    from importlib.machinery import ModuleSpec
    namespace['__package__'] = 'hermes_langfuse_toolkit'
    namespace['__spec__'] = ModuleSpec('hermes_langfuse_toolkit._legacy_' + kind, loader=None)
    source = files('hermes_langfuse_toolkit').joinpath(kind + '.py')
    # The shim may be __main__; avoid invoking its main until rebinding is done.
    name = namespace['__name__']
    namespace['__name__'] = '_legacy_' + kind
    exec(compile(source.read_text(encoding='utf-8'), str(source), 'exec'), namespace)
    namespace['__name__'] = name
    if kind == 'reconcile':
        namespace['sync'] = importlib.import_module('sync')
    if name == '__main__':
        namespace['main']()


def sync_main(module):
    import argparse
    import json
    import time
    parser = argparse.ArgumentParser()
    parser.add_argument('--daemon', action='store_true')
    args = parser.parse_args()
    while True:
        home = os.environ.get('HERMES_HOME', '/opt/data')
        role = os.environ.get('MEDIA_ROLE')
        try:
            print(json.dumps(module['synchronize'](home, role)), flush=True)
        except Exception as exc:
            booting = current().bootstrap
            valid = module['last_good_valid'](home, role)
            print(json.dumps({'status': 'startup-blocked' if booting and not valid else 'offline-or-rejected',
                              'error_type': type(exc).__name__, 'last_good': 'validated' if valid else 'unverified'}), flush=True)
            if booting:
                raise SystemExit(0 if valid else 1)
            if not args.daemon:
                raise SystemExit(1)
        if not args.daemon:
            return
        time.sleep(max(10, min(3600, int(os.environ.get('MEDIA_SYNC_INTERVAL', '60')))))


def reconcile_main(module):
    import argparse
    import json
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=('check', 'auto', 'push', 'pull'), default='auto')
    args = parser.parse_args()
    role = os.environ.get('MEDIA_ROLE')
    try:
        result = module['reconcile'](os.environ.get('HERMES_HOME', '/opt/data'), role, args.mode)
    except Exception as exc:
        result = module['empty_result'](role if module['sync'].valid_role(role) else None, 'error')
        result['error_type'] = type(exc).__name__
        if isinstance(exc, module['UnsupportedSkill']):
            result['excluded'] = exc.paths
    result['mode'] = args.mode
    print(json.dumps(result, sort_keys=True), flush=True)
    raise SystemExit(0 if result['action'] in {'noop', 'adopt', 'push', 'pull'} else 1)
