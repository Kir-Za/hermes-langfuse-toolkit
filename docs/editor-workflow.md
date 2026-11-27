# Separate agent editor, promotion and activation

## Roles and access

Use the official Langfuse Agent Skill + pinned CLI (`@langfuse/cli` 1.4.0 supplied by the consumer), or official Langfuse MCP, in a **separate editor profile**. The complete upstream skill, Markdown references and LICENSE are vendored unchanged at `hermes_langfuse_toolkit/data/langfuse`, pinned by `VENDORED.json` to commit `f0bcb13088b490c04b3f4870bace17f6d57b199c`. This data ships in the wheel; it is not automatically installed into a live Hermes home. Copy/install it only through an explicitly reviewed native skill deployment. Do not strip its metadata/references to fit the worker bundle collector.

Discover the selected CLI's actual commands with `--help` and its installed API schema. Do not invent draft/approval endpoints or assume Prompt Management operations handle Skills bundles. MCP is editor-to-Langfuse access, not a Langfuse-to-Hermes command channel. Trace collection uses the official Hermes telemetry integration separately, enabled per served profile; traces are not history backups.

## Executable external-draft and local-drift review route

1. Identify role/profile/package, candidate scope and concrete failing traces. Keep credentials, sessions and factual USER/MEMORY outside optimization. Use trace IDs, role/session attribution and exact bundle version when available; record missing attribution rather than inferring it. An independent target home uses native profile `default`; a named profile must target exactly `<root>/profiles/<profile>`. Invalid native home/profile mappings are rejected before mutation.
2. The editor or operator prepares a **full native-path JSON bundle outside the live worker home**, preserving exact text/CRLF and allowed skill names/paths. Retain unchanged managed file strings in that full bundle; optional omissions are explicit deletions, not implicit preservation. Run representative cases and regressions with the candidate identity attached to results. The toolkit never invokes an LLM itself.
3. Keep draft bytes out of the live worker home until approval. Run:

   ```sh
   hermes-langfuse check --config /reviewed/policy.json
   hermes-langfuse candidate --bundle /private/draft.json --output /private/review.json --config /reviewed/policy.json
   ```

   The candidate is a mode-0600 exact-byte JSON manifest plus remote-to-reviewed unified diff. It also records the separate pre-approval live snapshot and baseline, so reviewed content need not already exist live. Omitting `--bundle` still supports reviewing existing local drift. It may contain sensitive instructions: review locally, not in public logs. `candidate` creates no `.media-sync` state and cannot upload or activate. Existing output files are refused.
4. After human review of that exact manifest, explicitly approve its printed hash:

   ```sh
   hermes-langfuse push --candidate /private/review.json --approve-sha256 REVIEWED_DIGEST --config /reviewed/policy.json
   ```

   Digest, target, baseline and remote/local bytes are checked. This explicit command authorizes the existing publication/promotion **and local activation** transaction; it is not a new remote draft approval service. It waits for known idle and performs immutable/production readbacks. A changed review or divergent remote/live baseline requires investigation/new approval, not an automatic force retry. A recorded draft publication resumes with its original snapshot and the same approval (or ordinary reconciliation); a lost POST response without a recorded assigned version remains ambiguous and is never duplicated.

Digest approval is an optional trusted-operator workflow, not an independent enforcement boundary: plain `push` and `auto` still authorize writes. Enforce mandatory approvals outside the toolkit with appropriately separated credentials/permissions, not only instructions to the editor. If the target immutable version has unexpected user labels such as `staging`, publication stops with its receipt intact for operator review rather than erasing those labels.

## Separately approved remote-promotion route

When promotion approval and local activation approval must be separate, keep the editor's proposed Skills version unpromoted until the external approval is granted. Use the installed official CLI/MCP's **verified** API operations to publish/read immutable content and promote only after approval, or perform promotion through the Langfuse UI. The toolkit intentionally does not expose a made-up draft/approve API. Record the exact assigned immutable version, full integrity readback and approval evidence.

After remote promotion approval, obtain local activation approval separately and run:

```sh
hermes-langfuse pull --config /reviewed/policy.json
# Or an explicitly approved version selection/rollback, with no remote label change:
hermes-langfuse apply --version 12 --config /reviewed/policy.json
```

The `apply` command is a one-shot local selection, **not a retained pin**; an ordinary timer sync normally restores current production. A durable rollback first needs separately approved central production promotion through verified official tools/UI, then local pull/activation.

Activation and promotion are different outcomes. Confirm idle-state gate, committed native bytes/version, completed next-turn refresh and representative **new** model turns; do not rewrite history or past prompts. Record baseline/backup identity for rollback. Missing native readiness or a model acceptance gap must be reported, not replaced with synthetic success. `auto` can upload/promote local drift and must not be scheduled when that requires independent human approval; background download-only `sync` is the startup/timer primitive.
