"""Explicit deployment policy; credentials stay in the process environment."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import urlsplit

_CURRENT = ContextVar('hermes_langfuse_toolkit_config', default=None)
SLUG = r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*'


@dataclass(frozen=True)
class Config:
    role: str
    profile: str
    home: Path
    package: str
    langfuse_base_url: str
    status_home: Path
    bundled_skills: Path | None = None
    hermes_cli: str = 'hermes'
    bootstrap: bool = False
    allow_http_hosts: tuple[str, ...] = ('localhost', '127.0.0.1')

    def __post_init__(self):
        for key in ('role', 'profile', 'package'):
            value = getattr(self, key)
            if not isinstance(value, str) or not re.fullmatch(SLUG, value) or len(value) > 48:
                raise ValueError('invalid configuration identity')
        if len(self.package + '-' + self.role) > 64:
            raise ValueError('remote package identity too long')
        for key in ('home', 'status_home', 'bundled_skills'):
            value = getattr(self, key)
            if value is None and key != 'bundled_skills':
                raise ValueError('explicit configuration paths required')
            if value is not None:
                path = Path(value)
                if not path.is_absolute() or '..' in path.parts:
                    raise ValueError('configuration paths must be absolute')
                object.__setattr__(self, key, path)
        # Match pinned Hermes resolve_profile_env: an exported profile-shaped
        # HERMES_HOME names its grandparent root; otherwise it names the root.
        env_home = Path(str(self.home).strip())
        root = env_home.parent.parent if env_home.parent.name == 'profiles' else env_home
        resolved = root if self.profile == 'default' else root / 'profiles' / self.profile
        if resolved != self.home:
            raise ValueError('profile does not resolve to configured home')
        parsed = urlsplit(self.langfuse_base_url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or
                parsed.password or parsed.query or parsed.fragment):
            raise ValueError('invalid configuration Langfuse URL')
        if parsed.scheme == 'http' and parsed.hostname not in self.allow_http_hosts:
            raise ValueError('cleartext configuration endpoint is not explicitly allowed')
        if type(self.bootstrap) is not bool or not isinstance(self.hermes_cli, str) or not self.hermes_cli:
            raise ValueError('invalid configuration runtime')

    def status_authority(self, home):
        return self.status_home

    @property
    def remote_name(self):
        return self.package + '-' + self.role


def current():
    config = _CURRENT.get()
    if config is None:
        raise ValueError('explicit toolkit configuration required')
    return config


@contextmanager
def using(config):
    """Scope configuration without changing global environment or other profiles."""
    token = _CURRENT.set(config)
    try:
        yield config
    finally:
        _CURRENT.reset(token)


def required():
    return {'SOUL.md', 'memories/USER.md', 'memories/MEMORY.md',
            f'skills/{current().package}/SKILL.md'}


def remote_name(role):
    return current().package + '-' + role


def validate_target(home, role):
    config = current()
    if config.role is not None and (role != config.role or Path(home) != config.home):
        raise ValueError('target differs from explicit configuration')
