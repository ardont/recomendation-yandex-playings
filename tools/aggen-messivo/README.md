# Codex bridge — safe local deployment (staging copy for ardont/aggen-messivo)

This folder is staged in the hackathon repository because the GitHub App returned 403 when creating a branch in ardont/aggen-messivo. Copy codex-bridge/ into that repo after granting access or locally. The existing remote-swarm-mcp/index.js accepts arbitrary commands and uses shell-interpolated SSH fallback, without an auth header for its HTTP daemon; do not expose/enable it in Codex by default. Some legacy control-center files referenced in SWARM_QUICKSTART.md are absent from Git tree. Preserve existing tools but isolate them, not depend on them for submission.

## Architecture
Codex is the supervisor and owns code edits, Git, evidence, approval and final acceptance. The bridge offers three MCP tools: swarm_status (local budget only), delegate_analysis (scout/review/design, text-only advisory, no tools/autonomous code execution), worker_job (fixed head/status/tests/smoke on a preconfigured trusted SSH checkout; tests/smoke require expected full commit SHA and clean checkout). One model request and one worker job at a time per process, not global across processes. Cache in memory, max 20 uncached calls by default, prompt char limit, response max tokens, usage if reported, no automatic retries. No claim of guaranteed savings or external model availability. Do not forward full repo, credentials or sensitive/raw review text. Output is untrusted advice, verify against source and tests; no commands executed from model text. The old broad remote MCP is not required.

## Secure connectivity
Rotate the previously pasted key in OmniRoute. Do not put a real key or private IP into public GitHub, shell history, chat, logs, or config committed to Git. Use dedicated limited key and budget. Public HTTP transmits credentials in clear text; bridge rejects non-loopback HTTP. Use a valid HTTPS reverse proxy or an SSH tunnel to an already trusted server. Example with configured host alias and host-key verification:
```bash
ssh -N -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=yes -L 127.0.0.1:20128:127.0.0.1:20128 YOUR_TRUSTED_SERVER_ALIAS
```
Keep tunnel open in a separate terminal. This assumes OmniRoute reachable on the server's localhost:20128; verify actual bind and SSH access first. Tailscale is also an option; do not use public HTTP directly. The bridge's base URL must end /v1. Never disable TLS verification.

## Install on laptop
Clone aggen-messivo, review files, npm ci (existing lockfile includes MCP SDK), copy codex-bridge/ from tools/aggen-messivo/ in the kit. Do not overwrite local configs. Run:
```bash
node --check codex-bridge/core.mjs
node --check codex-bridge/server.mjs
node --test codex-bridge/core.test.mjs
```
Tests mock upstream, not live API or SSH. Optional existing worker: provision non-root account with no secrets/sudo and pinned reviewed project checkout; SSH host alias/known_hosts configured manually. Ensure python3 environment includes test deps. Never run untrusted repository code on privileged worker. A worker timeout may leave remote task running; verify before retrying.

Set environment privately in the process launching Codex (env.example lists names). Example shell:
```bash
export OMNIROUTE_BASE_URL=http://127.0.0.1:20128/v1
read -rs -p "New OmniRoute key: " OMNIROUTE_API_KEY; echo
export OMNIROUTE_API_KEY
```
For desktop GUI, arrange these env vars in its local launch environment or a user-only wrapper loading a chmod 600 file outside Git; do not put value into MCP config. On Windows use equivalent OS secret storage. Copy ONLY the [mcp_servers.aggen_bridge] section from codex.example.toml to existing ~/.codex/config.toml, substitute absolute path. Codex shares configuration across CLI/IDE/app depending on local executor; verify `codex mcp list` and restart the local client. Official docs: https://learn.chatgpt.com/docs/extend/mcp. ChatGPT web cannot use arbitrary local stdio MCP from this conversation. OpenAI model unchanged; external models called as tools. If remote worker not configured, local-only works.

## Smoke acceptance
1. Call swarm_status: configured, budget, roles; no network.
2. With newly rotated key and secure URL, one delegate_analysis(role=scout, task="Reply OK", share_approved=true), no project/private data. Then one review call Hydrogen. Record status/latency/usage without keys. No visible content is failure, 429 no auto retry. If route fails, use Codex/local tools; no switching to unapproved providers.
3. Optional worker head/status after user approval, compare pinned SHA. Tests/smoke require clean checkout at exact SHA, user confirmation. Check output and exit status; no auto merge/push.
4. For project work: local script -> concise evidence -> optionally scout -> implement in Codex -> local/worker tests -> one Hydrogen review on selected non-sensitive excerpt -> fix and re-run tests -> PR. Never use LLM to download or iterate over entire catalog, use code.
5. Reconcile documentation and live UI; avoid repeated context, run existing Graphify offline if useful. No recursive delegation, no full repo indexing by external model.

This is a newly written staging implementation; live key/route, actual MCP handshake and worker access must be checked on the laptop. No credentials in this folder.

## Optional local config installer
Requires Python 3.11+ and Node 22+. Uses Node --env-file to support desktop launches without inherited environment. The installer does not read or print the API key. It defaults to dry-run, refuses existing incompatible aggen_bridge entries, creates a private blank env template outside Git, backs up config with mode 0600 on POSIX, and appends only the MCP stanza.

```bash
python3 codex-bridge/install_config.py
python3 codex-bridge/install_config.py --apply
# Open ~/.config/aggen-messivo/bridge.env locally; fill newly rotated key and secure URL.
# Restart Codex, then codex mcp list.
```
On Windows configure owner-only ACLs for the secret file and backup; POSIX mode alone does not enforce Windows ACLs. If your Node does not support --env-file, use manual env_vars method above. Do not have a model print or read the secret file.