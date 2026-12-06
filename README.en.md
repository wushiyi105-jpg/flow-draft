# Flow Draft

Turn a customer-refund approval goal into a dependency-aware, versioned workflow that can be simulated before publishing.

`0.4.0` adds per-request confirmations, explicit ports/adapters, versioned migrations and a mobile main-flow artifact on top of the local workbench. It does not connect to a real refund or payment system, and local rules are never presented as model output.

## What it does

- Dashboard with flow, published-version, snapshot and high-risk counts.
- Create and revise flows: one start, one end, roles, dependencies, SLA and node kinds. Duplicate names, missing dependencies, cycles and multiple entry/exit points are blocked before saving.
- Pre-publish checks for approval depth, finance ownership, critical path and refund ceiling.
- Simulation plan in topological order with cumulative SLA; paste real or synthetic `PASS`/`FAIL` lines. Unknown, missing or conflicting nodes never become passing evidence.
- Immutable version snapshots on publish; revise and publish a new version while keeping old snapshots readable.
- Four capabilities: judge, explain, generate and observe. Local deterministic rules by default; BYOK shows the complete message for every request and three digests; each follow-up tool request is confirmed separately.
- JSON export of flows, versions and runs without API keys, ciphertext or pending requests.

## Run

```bash
uv sync --locked --extra dev
uv run python -m app.cli serve --port 8080
```

Open <http://127.0.0.1:8080>. SQLite defaults to `data/app.db`; override with `--db` or `APP_DB`.

## BYOK boundaries

- Keys are encrypted with AES-GCM; the default key file is `.byok.key` beside the database.
- `FLOW_DRAFT_SECRET_KEY` may provide a 32-byte base64/hex key instead.
- The page only shows `••••` plus the last four characters; export never includes the key.
- The confirmation shows the complete current message, complete tool returns, authorized tool input, and flow/config/send SHA-256 digests; every follow-up request is confirmed separately and no network request happens before confirmation.
- Claim and finalize compare the flow version/digest, config/key fingerprint and send digest in transactions. Late responses never overwrite a revised flow.
- Models may use four read-only tools for at most 3 steps. For observe, the model must read the actual pasted text; its status claim is not evidence, which is recomputed locally. A tool return becomes part of the next pending message and is never sent implicitly inside one confirmation.
- Pending confirmations expire in 10 minutes; an already-running upstream request cannot be forcibly stopped.
- Timeout 1–60 seconds, output 64–4000 tokens, daily 1–200 calls. Failures are recorded and fall back to local rules.

## Verification

CI uses locked dependencies to run domain, store, AI tool-loop and synthetic HTTP tests on Python 3.10/3.12, uploads JUnit, builds a same-SHA wheel and installs it outside the source tree. A separate `ui-evidence` job captures 1280/768/390/360 screenshots, records actual pixels, control labelling and horizontal overflow.

There are no real users, refund systems or real model keys here. BYOK evidence covers a synthetic OpenAI-compatible endpoint only; it is not commercial acceptance. See `docs/ARCHITECTURE.md`, `docs/DELIVERY_STANDARD.md` and `docs/AI_CAPABILITIES.md`.

Author: 小米 · GitHub @wushiyi105-jpg · 17612850106
