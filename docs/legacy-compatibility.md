# Legacy consumer compatibility

Install the versioned wheel (verify its recorded SHA256 first) inside the existing native Hermes runtime. Wheel vendoring under the consumer's `hermes/vendor` retains a `./hermes` Docker context; no Git submodule, source-path dependency or container executor is required.

Replace the consumer's `hermes/sync.py` and `hermes/reconcile.py` with the respective two-line adapters in `examples/legacy-shims/`:

```python
from hermes_langfuse_toolkit.compat import export_legacy
export_legacy(globals(), 'sync')  # use 'reconcile' in reconcile.py
```

`export_legacy` executes only the installed distribution's trusted module resource into the adapter's own globals. This intentionally preserves **detached importlib module_from_spec monkeypatches** as well as ordinary imports; a simple sys.modules alias does not cover detached loaders. Reconcile binds the legacy sibling `sync` module, so patches to its atomic writer/API/refresh primitives still work. Leave fixed sibling path setup in the operator wrapper intact.

The adapters expose every existing public sync/reconcile helper and `main`; `sync.REQUIRED` resolves the package-aware required set. They preserve the existing `--daemon` sync and `--mode check|auto|push|pull` reconcile entrypoints and sanitized JSON/error exits.

Only the opt-in compatibility adapter reads `MEDIA_ROLE`, `HERMES_HOME` (legacy CLI default `/opt/data`), `MEDIA_SYNC_STATUS_HOME`, `MEDIA_SYNC_BOOTSTRAP`, `MEDIA_SYNC_INTERVAL`, and `LANGFUSE_BASE_URL`. It retains package `media-role`, default/named-profile inference, and the bundled catalog default `/opt/hermes/skills`. Public/secret keys remain process environment only. The opt-in shim preserves the original shared-status guard exactly: MEDIA_SYNC_STATUS_HOME must be the literal /opt/data, MEDIA_GATEWAY must be 1, and the target must be that root or an immediate profiles child with a valid role slug. Generic explicit Config has no such deployment-specific constraints; consumer inventory preflight still owns deployment topology validation. Without MEDIA_SYNC_STATUS_HOME, the operation's explicit home remains the status authority.

Keep the consumer's Compose/profile discovery, topology validation, secret provisioning, native installation, bootstrap lifecycle, source/hash preflight and domain seed content in that consumer. Do not replace `.media-sync` files. Existing state, package names, paths, baseline and publication receipts must remain byte-compatible. The distribution pins an upstream official Agent Skill for a separate editor; do not place it into the worker's bounded collected skill tree unless its complete metadata is independently supported.
