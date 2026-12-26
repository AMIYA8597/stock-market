# PROGRESS LOG

## Session: 2026-10-11
- **Date**: 2026-10-11
- **Phase**: Phase 1 — Finish auth / environments / E2E (GATE 1 REACHED)
- **Branch / PR**: `phase/1-auth-envs-e2e` / PR #27 (https://github.com/AMIYA8597/stock-market/pull/27)
- **What changed**:
  - Part 1 rules permanent: Created `CLAUDE.md` with standing rules verbatim, `docs/ROADMAP.md` with phase checklists, and `docs/PROGRESS.md` session tracking log.
  - Verified and audited `register/page.tsx`, `login/page.tsx`, `middleware.ts`, `onboarding/page.tsx`, and `@supabase/ssr` chunking/storage internals.
  - Enhanced `apps/web/e2e/helpers/session.ts` to use `@supabase/ssr`'s native `createChunks` and `stringToBase64URL` functions with `sb-<project-ref>-auth-token` and mock `**/auth/v1/user`.
  - Verified `auth.spec.ts` covers full set of real UI flows (registration token path, login_required path with password-step notice, OTP path with verify, password mismatch and weak password errors, two-step login happy path, unknown email, incorrect password, 403 unverified, 429 lockout, unauthenticated redirect).
  - Verified `onboarding.spec.ts` uses `injectSession` helper.
  - Verified `playwright.smoke.config.ts` (hits `SMOKE_TARGET_URL`, no local webServer, retries 1) and `smoke.yml` (exits 0 with notice when `SMOKE_TEST_EMAIL`/`SMOKE_TEST_PASSWORD` not set).
  - Verified untracking of `apps/web/playwright-report/` and `apps/web/test-results/` via `.gitignore`.
  - Executed full local E2E suite with CI environment and `--retries=0`: 17 passed (1.5m), 0 failed.
  - Executed smoke config listing: exactly 2 tests in 1 file.
  - Verified Honesty Guard passed.
  - Verified PR #27 was merged into `main`, backend deploy to Cloud Run succeeded, and post-deploy smoke workflow completed cleanly with expected notice.
- **Commands run + result summary**:
  - `git switch main; git pull --ff-only` (up to date)
  - `git switch phase/1-auth-envs-e2e; git pull --ff-only` (up to date)
  - `git config user.email` -> `chowdhuryamiya41@gmail.com`
  - `git config user.name` -> `AMIYA8597`
  - `pnpm --filter @neuroquant/web run type-check` -> 0 errors (clean)
  - `pnpm --filter @neuroquant/web exec playwright test --retries=0` (with CI env) -> `17 passed (1.5m)`
  - `pnpm --filter @neuroquant/web exec playwright test --config playwright.smoke.config.ts --list` -> `Listing tests: 2 tests in 1 file`
  - `python scripts/honesty_guard.py` -> `Honesty Guard Passed!`
  - `gh pr view 27` -> `state: MERGED`
  - `gh run view 38112331646` -> Post-deploy smoke `completed success`
- **Open issues**:
  - None for Phase 1.
- **Next step**:
  - Phase 2: Monorepo and repo hygiene (turborepo pipelines for backend wrapping uv, docker-compose.dev.yml, repo cleanup of root/backend scripts, Dependabot, CODEOWNERS, PR template, Node 20 bumps).

## Session: 2026-10-11 (cont.)
- **Date**: 2026-10-11
- **Phase**: Phase 2 — Monorepo and repo hygiene (GATE 2 REACHED)
- **Branch / PR**: `phase/2-monorepo-hygiene`
- **What changed**:
  - Added `backend/package.json` with scripts wrapping `uv run` (dev, lint, typecheck, test).
  - Added `backend` to `pnpm-workspace.yaml`; added `typecheck` turbo pipeline in `turbo.json`.
  - Added `typecheck` script alias to `apps/web`, `packages/types`, `packages/ui` package.json files.
  - Root `package.json`: added `typecheck` and updated `test` to use turbo.
  - Deleted 27 one-off scripts from root and backend (fix_*.py, append_*.py, patch_e2e.py, etc.).
  - Moved 17 stale markdown reports + PHASE_REPORTS/ to `archive/`.
  - Rewrote `LOCAL_SETUP.md` for pnpm + uv + docker-compose workflow.
  - Added `.github/CODEOWNERS`, `.github/dependabot.yml`, `.github/pull_request_template.md`.
  - Bumped GitHub Actions: setup-uv v2→v4, pnpm/action-setup v3→v4, google-github-actions/auth v2→v3, setup-gcloud v2→v3.
- **Commands run + result summary**:
  - `uv run ruff check .` -> All checks passed
  - `uv run mypy app/` -> Success: no issues found in 172 source files
  - `uv run pytest tests/` -> all passed
  - `pnpm --filter @neuroquant/web run type-check` -> 0 errors
  - `pnpm build` -> 5 successful, 5 total
  - `python scripts/honesty_guard.py` -> Honesty Guard Passed!
  - `pnpm typecheck` -> 4 packages, all passed (17.8s)
  - `pnpm dev` -> starts backend :8000 + web :3000
  - `alembic check` -> skipped (Docker not running locally; CI tests this)
- **Open issues**:
  - Docker Desktop not running locally, so `alembic check` was not run. CI will cover this.
  - `safety.test.ts` regex failure is pre-existing (Phase 3 fix).
- **Next step**:
  - User to configure GitHub branch-protection on main (see PR description for recommended settings).
  - Phase 3: Every page, 10 kinds of testing.


## Session: 2026-12-05 → 2026-12-07
- **Phase**: Production repair (email, terminal), before the LinkedIn launch post
- **PRs (all squash-merged, every check green, deploy + smoke green)**:
  - #75 https://github.com/AMIYA8597/stock-market/pull/75 — Resend OTP provider + SendGrid fallback; removed the fake `neuroquant990@gmail.com` sender; anonymous `/auth/upstox/status` returns 401 again.
  - #76 https://github.com/AMIYA8597/stock-market/pull/76 — Gmail SMTP (App Password) as the first OTP provider. Order: SMTP → Resend → SendGrid.
  - #77 https://github.com/AMIYA8597/stock-market/pull/77 — batch yfinance prewarm for `/market/quotes`; WebSocket connect race fix; `is_test_mode` import fix (3 places); labelled empty/loading/error states on Pricing.
- **Root causes found**:
  - Signup broken: SendGrid trial ended 2026-11-28 → 401 on every OTP. Resend's test sender only delivers to the account owner (403 for everyone else).
  - Terminal prices blank: 50-symbol quotes took ~39 s (per-symbol, throttled yfinance) vs a 15 s frontend timeout.
  - Console `WebSocket ... Still in CONNECTING`: duplicate sockets from overlapping async `connect()` calls.
- **Measured in production this session**:
  - Signup: `POST /auth/register` 201 → `POST /auth/verify-signup-otp` 200 (2026-12-07 10:29–10:30 UTC), no OTP delivery errors.
  - `/market/quotes` (50 symbols): ~39 s before #77 → 6.1 s cold / 1.5 s cached after; 49/50 priced (TATAMOTORS.NS has no Yahoo data).
  - After #77, terminal: 1 ticket request (was 2), no console errors from the new bundle.
  - `/health`: db ok, schema at head, Redis on the intended in-memory fallback.
- **Local CI at last push**: ruff clean · mypy 159 files clean · pytest 397 passed · Playwright 19 passed · guard passed · type-check + build passed. `alembic check` NOT run locally (Docker Desktop can't start: WSL update blocked by the sideloading policy; MSI install pending); CI runs it.
- **Secrets added by the owner**: `CLOUDRUN_RESEND_API_KEY`, `CLOUDRUN_SMTP_USERNAME`, `CLOUDRUN_SMTP_PASSWORD`. The Resend key and the Gmail App Password appeared in chat/screenshots → the owner should rotate both.
- **Open issues (next session, in order)**:
  1. **AI/ML latency**: `/signals/bulk` (50 symbols) took 24.8 s; `/signals/{sym}` and `/predictions/{sym}` were aborted at the 15 s client timeout → the terminal overlay "Loading terminal feed…" never clears and every signal shows NEUTRAL 0%. Profile and batch/cache like #77.
  2. **Honesty**: the terminal banner hard-codes "Out-of-Sample CPCV Verified … cost-adjusted historical Sharpe ratios" regardless of actual model state. Show it only when backed by a real validation result, otherwise label it.
  3. Price discrepancy: earlier a production quote returned RELIANCE 1369.5 (change 24.7) while Yahoo showed 1339.0 / prev close 1341.6 — likely a stale `canonical_db` snapshot or the IndianStockAPI fallback. Investigate the source priority/freshness.
  4. TATAMOTORS: Yahoo has no data after the demerger; confirm the correct new tickers before changing the universe (don't guess).
  5. NSE provider reports `down`; sector heatmap is empty (`sectors: {EQ: []}`).
  6. `/api/v1/ready` returns 503 because it requires Redis, which production intentionally doesn't run (unused, but inconsistent with `/readiness`).
  7. `/api/v1/websocket_url/ws_url` (debug) returns `ws://localhost:8000` in production.
  8. ESLint has no flat config (`next lint` / ESLint 10 fails) — lint is not part of CI.
  9. Old `CLOUDRUN_SENDGRID_*` secrets hold a dead key + fake sender; delete them.
  10. Owner's uncommitted WIP (Upstox/realtime UI edits) is in `git stash` as "wip upstox/realtime (2)"; its `realtime.ts` changes now conflict with #77 and need rebasing by hand.
  11. Then: full security pass (auth on all 118 paths, rate limits, CORS, headers) and mobile/desktop UI pass on every logged-in page.
  12. LinkedIn launch post: production upstox is OFF (`UPSTOX_ENABLED=false`, data via yfinance, quotes marked DELAYED), so don't claim live Upstox data. Draft text, screenshots, link https://neuroquant-sm.vercel.app; ask the owner for final permission before clicking Post.

## Session: 2026-12-07 (afternoon) — AI/ML signals latency
- **PRs (all squash-merged, every check green, deploy + smoke green)**:
  - #79 https://github.com/AMIYA8597/stock-market/pull/79 — shared, shielded prediction task per symbol (timeouts no longer cancel the work); one batched yfinance download for 2y daily history; 11 s `/signals/bulk` budget; `fallback_reason` (`computing`/`no_data`/`unavailable`) shown in the watchlist and signal panel; terminal re-polls while computing; removed the fake "Request Model Training" button.
  - #80 https://github.com/AMIYA8597/stock-market/pull/80 — terminal banner no longer claims "Out-of-Sample CPCV Verified … Sharpe" (no API exposes such a result).
  - #81 https://github.com/AMIYA8597/stock-market/pull/81 — prediction core runs in a 2-worker spawn process pool (`PREDICTION_PROCESS_WORKERS`, off under pytest); HMM EM vectorised with identical results.
  - #82 https://github.com/AMIYA8597/stock-market/pull/82 — None-valued model fields no longer 500 the whole `/signals/bulk`.
- **Root causes found**:
  - Every bulk symbol hit its 4 s timeout, which cancelled the computation, so the prediction cache was never filled.
  - GIL-bound pandas/HMM work on threads starved the event loop, so 10–11 s deadlines fired after 35–42 s.
  - `StudentTHMM.fit` was 17.1 of 23.4 s of one prediction (local cProfile); it always runs 500 EM iterations because its convergence check never triggers.
  - `float(None)` on `gnn.spillover_risk` in `IntelligenceService.get_signal`.
- **Measured this session**:
  - Production before (Cloud Run logs): `/signals/bulk` 21.1–24.6 s, `/signals/RELIANCE` 15.5–29.5 s.
  - Production after #82 (browser pane, test account): `/signals/bulk` 200 in 12.1–13.1 s; overlay clears; 5 real signals + 45 labelled `computing`; UI matches the API.
  - Local: HMM fit 10.7–10.9 s → 3.0 s (max abs diff ≤ 7.5e-15); one prediction core 20.3 s → 8.7–9.0 s; worst event-loop lag 0.017 s with 4 predictions in the pool; worker RSS ~246 MB.
- **Local CI at last push**: ruff clean · mypy 159 files clean · pytest 406 passed · Playwright 20 passed · guard passed · type-check + build passed (#79/#80). `alembic check` only in CI (Docker Desktop unavailable).
- **Owner decisions**: keep Cloud Run CPU throttling on (cost). Consequence: `computing` signals fill only while requests are active.
- **Open issues (next session, in order)**:
  1. The 5 real signals were all NEUTRAL with confidence 0.0 — check whether that is the honest ensemble output or a confidence bug.
  2. Frontend client timeouts: `/predictions/{sym}` 4 s and `/signals/{sym}` 6 s (`apps/web/src/lib/intelligence-api.ts`) abort before the backend's 8–10 s deadlines. `POST /predictions/forecast` measured 11.3–17.3 s.
  3. HMM `max_iter=500`/`tol` never converges — modelling decision for the owner.
  4. `backend/.env` holds the PRODUCTION Supabase `DATABASE_URL`; local runs must override it (owner to switch it to docker-compose).
  5. Then items 3–12 of the previous session's list (price discrepancy, TATAMOTORS, NSE/heatmap, `/ready` Redis, debug `/ws_url`, ESLint, old SendGrid secrets, stash, security + UI pass, LinkedIn post).

## Session: 2026-12-25 (morning) — first full-repo audit
- **PR**: #87 https://github.com/AMIYA8597/stock-market/pull/87 — squash-merged 2026-12-25 06:46 UTC as `bd672ff`, every check green. `main` requires linear history, so `gh pr merge <n> --merge` (CLAUDE.md) is refused with "Merge commits are not allowed on this repository"; PRs here are squash-merged.
- **Fixed** (regression tests: `backend/tests/unit/test_audit_security_fixes.py`, `test_audit_correctness_fixes.py`, `test_audit_paper_cancel.py`):
  - Payments: test-mode intents could be confirmed in production without a payment signature; confirm did not check the intent's organization; `/payments/history` had no organization filter and raised on every call (it ordered by a column that does not exist); webhook redeliveries returned 500. Production now refuses to create an intent without real Razorpay keys (503).
  - WebSocket tickets were signed with a public fallback key, so anyone could mint one for any user id. The key is now `WS_TICKET_SECRET`, else `SUPABASE_JWT_SECRET`; production with neither refuses tickets.
  - Registration orphan cleanup could delete confirmed Supabase accounts. Rate limiting compared per-instance monotonic clocks and failed open on Redis errors. `/ai/train` needed no sign-in (now org admin). `ENVIRONMENT` is normalised before production checks; JWKS fetches are cached; a short email local part no longer rejects valid passwords.
  - Paper trading: realized P&L subtracted slippage twice; cancelling a limit BUY never released its reserved cash; FILLED orders could be cancelled and the owner check was optional; concurrent price ticks could fill one order twice (now `FOR UPDATE SKIP LOCKED`). Sortino uses the target downside deviation; CAGR uses n−1 periods.
  - Infra: there was no `.dockerignore`, so env files and local databases were copied into images; the image defaulted to `ENVIRONMENT=development`; the web image ran as root; the deploy never passed `RAZORPAY_WEBHOOK_SECRET`. e2e: backend readiness wait 60 s → 180 s, plus a route warm-up (`apps/web/e2e/global-setup.ts`).
- **Local CI at last push (`2e85d30`, same tree as `bd672ff`)**: ruff clean · mypy 159 files clean · pytest unit 392 passed · alembic upgrade/check/downgrade/upgrade passed on a local Postgres database · DB integration tests 2 passed · honesty guard passed · type-check, Vitest (2 files) and build passed · Playwright 21 passed from a cold dev server.
- **Deploy (2026-12-25)**: Cloud Run revision `neuroquant-api-00124-mfr` took all traffic; CI on `main` and Vercel green.
- **Smoke tests are not running**: the post-deploy smoke runs for #87 and #90 skipped their test step ("SMOKE_TEST_EMAIL or SMOKE_TEST_PASSWORD not set"), and neither secret exists, so a green smoke run currently only means the workflow started.
- **Production (2026-12-26, GET only)**: `/liveness` 200 in 0.43 s; `/health` 200 in 3.15 s with `status: degraded` (Redis on the intended in-memory fallback), db ok, schema at head `c0698f36e21e`.
- **Production config gaps** (deploy log "Optional secrets not set" and `gh secret list`): `WS_TICKET_SECRET`, `SUPABASE_JWT_SECRET` and `RAZORPAY_WEBHOOK_SECRET` are unset. From the code, WebSocket ticket requests therefore return 503 in production and Razorpay webhooks are refused (not measured: both need a signed-in or signed request).
- **Still open from this audit (checked on `main` at `f473c89`)**:
  1. ~~The Razorpay webhook looks subscriptions up by subscription id (`payments.py:260`), but confirm stores the order id in `provider_subscription_id` (`payments.py:457`), so webhook state changes never find the subscription.~~ — fixed in PR #92 (see the 2026-12-26 entry): order events are matched through the intent's order id instead.
  2. `POST /ai/predict` is anonymous (rate-limited only).
  3. 39 `except Exception:` blocks in `backend/app` whose body is just `pass`.
  4. Found in this audit and not in the #88–#90 fix lists: model artifacts are loaded with pickle; the OTP attempt counter is not atomic; forgot-password and register return 503 only for existing accounts when email delivery fails (reveals which emails have accounts); `ensure_personal_organization` can race; a rotated JWKS key is picked up only after the 1 h cache expires.
- **Owner actions**:
  1. Add the GitHub secret `CLOUDRUN_WS_TICKET_SECRET` (a random string of at least 32 characters); it takes effect at the next backend deploy.
  2. Add `CLOUDRUN_RAZORPAY_WEBHOOK_SECRET` with the webhook secret configured in the Razorpay dashboard.
  3. Create a dedicated production test account and add `SMOKE_TEST_EMAIL` / `SMOKE_TEST_PASSWORD`, so the smoke workflow actually runs.
  4. Change CLAUDE.md's merge step to `--squash`, or turn off "Require linear history" on `main`.
- **Local notes**: `alembic upgrade head` fails on the local `testdb` (it has an unrelated `users` table and no `alembic_version`); this session used a fresh local database `nq_audit_verify` (safe to drop). `apps/web/.env.local` points Supabase at the real project, so run local e2e with CI's placeholder env. With several sessions running, the 7.8 GB machine ran out of memory (0.1 GB RAM and 0.3 GB commit free; `gh` crashed with "out of memory allocating heap arena map"), so run heavy suites one session at a time.

## Session: 2026-12-25 — second full-repo audit
- **Branch / PR**: `fix/full-repo-audit-2` (link in the PR list; follows #87).
- **Fixed (each has a regression test in `backend/tests/unit/test_audit2_*.py`)**:
  - Authz: `/backtest/status|results/{job_id}` returned any user's job (now owner-scoped, 404 otherwise). `PATCH /admin/users/{id}/role` let an ADMIN make anyone OWNER or demote the OWNER, and change their own role. Invitations accepted any role string. `POST /market/instruments/sync-upstox` was anonymous (now org admin).
  - Upstox OAuth: no `state` (anyone could replace the server-wide broker session); `login-url` was anonymous; `/auth/upstox/status` showed the operator's broker profile to every user (now admins only).
  - `/ws/backtest-progress` crashed on every connection (imported a `BACKTEST_PROGRESS` that did not exist) and sent a fabricated `equity_value`. Backtests ran synchronously on the API event loop (froze all requests); now `asyncio.to_thread` with thread-safe progress.
  - Fire-and-forget `asyncio.create_task` (could be GC'd mid-run) → `app/core/background.spawn`; stale-cache refreshes deduped with `spawn_once` (was one upstream fetch per request while stale).
  - Alerts: web form created `RSI_OB` (never evaluated) or `PRICE_ABOVE ₹5` (fires instantly); UI offered volume/pattern/AI/cooldown options that do not exist; triggers wrote no AlertEvent/notification (history always empty); production evaluator ignored PERCENT_UP/DOWN. Now one shared rule module, API validation, AlertEvent + Notification on trigger, honest form. Terminal alerts pane appended the POST response as a row.
  - Portfolio risk metrics: Sortino used std of losing days; beta mixed ddof (n/(n−1) bias) and invented 1.0 on a flat benchmark; Treynor/IR hard-coded 0. Screener RSI was Cutler's (not Wilder's) and read 100 on a flat series.
  - WebSocket manager double-decremented the per-IP counter (freeing other connections' slots); IP map never shrank.
  - `/readiness` returned 200 when the DB was down; `/api/v1/ready` was a permanent 503 in production (Redis intentionally unset); debug `/ws_url` returned `ws://localhost`.
  - Dashboard performance chart leaked its chart + resize listener and never redrew on new data.
  - `/market/instruments/status` loaded every instrument row to count them.
- **Local CI**: ruff clean · mypy 161 files clean · pytest 478 passed · honesty guard passed · type-check + build passed · Playwright 21 passed. `alembic check` NOT run (Docker Desktop still unavailable); CI runs it. Tests were run with DATABASE_URL/MIGRATIONS_DATABASE_URL/INGEST_DATABASE_URL overridden to local SQLite because `backend/.env` still holds the production Supabase URL.
- **Not fixed / open**:
  1. `backend/.env` still points at production Supabase (owner to switch it to docker-compose).
  2. ~~Fabricated flat benchmark in `/portfolio/performance`~~ — fixed in the follow-up PR (`fix/performance-benchmark-honesty`): null benchmark + `benchmark_available`, weekdays only, benchmark-relative risk metrics null, UI labelled. Same PR: risk-metric Decimals were JSON strings so the dashboard Sharpe/Sortino/Beta tiles always showed `--`; the client now converts them. Local: pytest 483 passed, Playwright 21 passed (needed `NODE_OPTIONS=--max-old-space-size=3072`: with <1 GB free RAM the dev server hit heap OOM).
  3. ~~Organization invitations have no accept flow~~ — fixed in PR #90: `POST /organizations/invitations/accept` (email must match; unknown and other people's codes both 404), admin list/revoke, case-insensitive emails, expired invites no longer block new ones. The code is still returned once to the inviting admin on purpose: no outbound mail is configured, so this is the only way to deliver it (only its SHA-256 is stored, response says `email_sent: false`). No web UI for invitations yet.
  4. ~~Alert evaluation reads the latest QuoteSnapshot without a freshness bound~~ — fixed in PR #90: the older of fetch time and provider timestamp must be within 15 min. Consequence: an alert whose threshold is already met by the closing price fires at the next session's first fresh quote, not overnight. Local: pytest 495 passed, Playwright 21 passed.
  5. Items 3–12 of the 2026-12-05 list still stand (price discrepancy, TATAMOTORS, NSE/heatmap, ESLint, old SendGrid secrets, stash, UI pass, LinkedIn post).

## Session: 2026-12-26 — Razorpay webhook order matching
- **Branch / PR**: `fix/razorpay-webhook-subscription-matching` / #92 https://github.com/AMIYA8597/stock-market/pull/92. Open, waiting for the owner's approval to merge.
- **Fixed** (regression tests: `backend/tests/unit/test_razorpay_order_webhook.py`, 21 tests, all of which fail against `main`'s `payments.py`):
  - The webhook only handled `subscription.*` events, but checkout creates one-time Razorpay Orders, so no real payment event changed anything. `order.paid` / `payment.captured` now find the `intent.created` row by `payload->>'provider_order_id'` (locked `FOR UPDATE`) and activate that intent's organization through `_activate_intent`, the helper `/confirm` now uses too. The amount and currency must match the intent. Authorized-only payments, test-mode intents, unknown orders and a second capture on a paid order grant nothing; the event row records why.
  - Dedupe used `payload["id"]`, which Razorpay bodies do not have. It now uses the `x-razorpay-event-id` header, trusted only after the signature verifies.
  - `/confirm` after the webhook returned 409, shown as "Payment verification failed". It now returns the same success for the same payment.
  - `IntentPayload.method` was required, but the web never sends it, so web checkouts got a 422. It is now optional. The order currency is pinned to INR; before, the client chose it while the amount is the plan's rupee price in paise.
  - No migration. `provider_subscription_id` keeps the order that created the subscription. The #92 description has a SQL query that lists order events received before the deploy and stored as `pending` (customers who may have paid without being upgraded). They are not replayed automatically.
- **Local CI at push (`ef77fef`)**: ruff clean · mypy 161 files clean · pytest 516 passed · alembic upgrade/check/downgrade/upgrade passed on the local `nq_audit_verify` · honesty guard passed · type-check and Vitest (2 files) passed · `pnpm build --force` 5/5 tasks · Playwright 21 passed (`--retries=0`). The webhook was also run once against the local Postgres: the lookup SQL uses `->>` with `FOR UPDATE`, activation worked and the redelivery came back `duplicate`.
- **Local notes**: a worktree venv cannot be built, because the uv cache wheels for `lime` and `upstox-python-sdk` give "Access is denied", even to `icacls`. Checks ran with the main checkout's venv against the worktree code. Turbo's cache is shared across worktrees, so a real build needs `pnpm build --force`.
- **Owner actions** (in addition to the 2026-12-25 list):
  1. Approve merging #92 once every check is green.
  2. After the deploy, run the query from the #92 description on production. Resend the listed events from the Razorpay dashboard for intents still `pending` or `failed`.
  3. In the Razorpay dashboard, subscribe the webhook to `order.paid` (optionally `payment.captured`) and add the same secret as `CLOUDRUN_RAZORPAY_WEBHOOK_SECRET`.
- **Not handled (owner decisions)**: refunds and disputes do not cancel a plan; `payment.failed` is ignored; plans never expire (nothing sets `current_period_end`); there is no index on the JSON order id (production table size not measured).
