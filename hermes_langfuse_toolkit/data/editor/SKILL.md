---
name: hermes-langfuse-editor
description: Use when reviewing Hermes instruction bundles with Langfuse traces and explicit operator approval.
---

Keep trace analysis, proposed edits, remote promotion, and native activation separate. Use the complete official Langfuse skill and the operator-pinned CLI/MCP in this editor profile; never start a model from a worker startup hook.

1. Identify the explicit role/profile/home/package/status authority and current immutable version. Independent homes require native profile default; named homes must be exactly <root>/profiles/<profile>. Retrieve concrete failing traces with role/session IDs through the official integration; do not claim absent version attribution.
2. Prepare a full native-path JSON bundle outside the live worker home. Include unchanged managed files explicitly; optional omissions mean approved deletions. Never copy proposed bytes live before approval. Preserve UTF-8 bytes, line endings and native names. Do not optimize factual USER/MEMORY, read credentials or upload history.
3. Show the operator the diff and representative/regression results bound to the exact candidate. For the local route, run `hermes-langfuse candidate --config POLICY.json --bundle PRIVATE-DRAFT.json --output PRIVATE-NEW-REVIEW.json`; never call push/auto while only asked to analyze.
4. Obtain explicit approval for the exact printed candidate SHA256. Only when authorized invoke `hermes-langfuse push --config POLICY.json --candidate REVIEW.json --approve-sha256 DIGEST`. This command promotes and activates; it is not approval of a separate remote draft. Digest approval is optional trusted-operator workflow, not a security boundary: plain push/auto remain write-capable, so mandatory approval needs external permissions/credential separation.
5. If approvals are separate, use only installed/schema-verified official API operations or the Langfuse UI for remote immutable publication/promotion. Obtain separate activation approval, then invoke `pull` or explicit `apply --version N`. Never fabricate approve/draft endpoints. Local apply is one-shot, not a retained pin; durable rollback requires approved central production promotion because the timer normally restores production. Unexpected user labels such as staging require operator review; do not clear them automatically.
6. Verify immutable and production readbacks separately from local active bytes, native next-turn refresh and a real new-turn behavior check. Preserve existing state and backups. Busy/unknown means defer, not force. Lost-POST ambiguity means investigate, not duplicate upload.

See the installed toolkit README and docs/editor-workflow.md for command and bounded format contracts. Official skill metadata/assets are separate from the worker's restricted bundle collector.
