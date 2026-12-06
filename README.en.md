# Flow Draft

Turn a customer-refund approval goal into a dependency-aware, versioned workflow that can be simulated before publishing.

`0.2.0` is a complete local workbench rather than a single-page draft. It does not connect to a real refund or payment system, and local rules are never presented as model output.

## What it does

- Dashboard with flow, published-version, snapshot and high-risk counts.
- Create and revise flows: one start, one end, roles, dependencies, SLA and node kinds. Duplicate names, missing dependencies, cycles and multiple entry/exit points are blocked before saving.
- Pre-publish checks for approval depth, finance ownership, critical path and refund ceiling.
- Simulation plan in topological order with cumulative SLA; paste real or synthetic `PASS`/`FAIL` lines to store evidence.
- Immutable version snapshots on publish; revise and publish a new version while keeping old snapshots readable.
- Four capabilities: judge, explain, generate and observe. Local deterministic rules by default; BYOK shows a full send preview and only calls the endpoint after explicit confirmation.
- JSON export of flows, versions and runs without API keys, ciphertext or pending requests.

## Run

```bash
python -m pip install -e .
python -m app.cli serve --port 8080
```

Open <http://127.0.0.1:8080>. SQLite defaults to `data/app.db`; override with `--db` or `APP_DB`.

## BYOK boundaries

- Keys are encrypted with AES-GCM; the default key file is `.byok.key` beside the database.
- `FLOW_DRAFT_SECRET_KEY` may provide a 32-byte base64/hex key instead.
- The page only shows `••••` plus the last four characters; export never includes the key.
- A send preview binds endpoint, model, key fingerprint, timeout and output ceiling; no network request happens before confirmation.
- Pending confirmations expire in 10 minutes; an already-running upstream request cannot be forcibly stopped.
- Timeout 1–60 seconds, output 64–4000 tokens, daily 1–200 calls. Failures are recorded and fall back to local rules.

## Verification

CI runs domain, store, AI parsing and synthetic HTTP server tests on Python 3.10/3.12. A separate `ui-evidence` job captures 1280/768/390/360 screenshots with Chromium and uploads the artifact.

There are no real users, refund systems or real model keys here. BYOK evidence covers a synthetic OpenAI-compatible endpoint only; it is not commercial acceptance.

Author: 小米 · GitHub @wushiyi105-jpg · 17612850106
