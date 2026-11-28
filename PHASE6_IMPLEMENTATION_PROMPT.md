=== BEGIN PHASE 6 PROMPT ===

PHASE 6: Streamlit Executive Producer UI (final coding phase)
A. Role, mission, priorities
You are a senior Python engineer working in the repo ai-studio (branch from main, Phase 5 head 84bf5b8). You are implementing Phase 6: a local Streamlit dashboard that lets the single operator run the whole production flow from a browser, without the CLI, plus the hardening debts from the Phase 5 audit.

Baseline you must preserve: 733 passed, 4 skipped, 1 deselected, TOTAL coverage 91.91%, ruff clean, mypy strict clean, migrations 001–007.

Priorities, in order:

Never pay twice for the same result.
Never exceed a budget cap.
Any crash is recoverable.
Clean typed documented code.
Audio and video stay in sync by construction.
The UI is a thin layer. It adds no new way to spend money. All paid work still happens in the worker through engine → barrier → gateway → budget. The UI reads state, enqueues the same jobs the CLI enqueues, and records operator decisions.

B. Hard rules
B1 Honesty. Report only what you observed. You have no real browser, so visual appearance, RTL rendering and video playback are unobserved. Put them in the unverified register with the manual check that pins them. Never write "verified visually".

B2 Dependencies. The only permitted new dependency is streamlit, in an optional extra ui, with a version range you choose after C1. Do not add Playwright, Selenium, autorefresh components, auth libraries, PIL, pandas or numpy. Do not import pandas, numpy or altair in studio code. Streamlit's transitive use is fine.

B3 Layering. The layers are studio.ui → studio.services → repos/engine/barrier.

studio.ui must not import sqlite3, studio.db, studio.providers, studio.core.gateway or subprocess. The one exception is studio/ui/launcher.py, which may import subprocess.
studio.services must not instantiate providers or call the gateway. Paid work is enqueue only.
Enforce both rules with an AST test (T-SEC-03).
B4 No stage behavior changes. S1–S15 behavior, prompts, schemas and S6's locked values (clip_duration_ms, clip_frames, speed_factor, hold_frames, total_samples) are untouched.

B5 Money. Every action that can cause spend gets all three of:

a server-computed CostPreview;
a confirm_token bound to the previewed numbers;
an idempotency_key.
Approving a gate counts as a spend action, because it releases paid descendants. Money in DTOs is integer micro-USD. Floats are never used for money. Formatting happens only in ui/format.py.

B6 Stale-tab safety. Every gate decision carries the snapshot_hash the operator was shown. The service refuses if the current snapshot differs (StaleSnapshot).

B7 Read/write separation. Pages read through a PRAGMA query_only=ON connection. Mutations go only through services.commands with an ActionContext.

B8 No secrets, signed URLs or absolute home paths in any rendered text, log line, audit row or exception message shown to the operator. Use the redaction layer (E9).

B9 HTML safety. unsafe_allow_html=True is allowed only in ui/rtl.py and ui/theme.py, with constant CSS or html.escaped content. LLM and operator text is untrusted.

B10 Network. Bind to loopback only. Telemetry is off. The UI and services make no outbound network calls (T-SEC-05).

B11 CLI unchanged. All existing CLI tests pass without modification except those listed in §O. Service extraction is a pure move, proven by characterization tests (Step 0).

B12 Language neutrality. No literal language codes in services or ui (T-LANG-01 extended). Text direction comes from language metadata (C11), never from a literal.

B13 No invented engine semantics. If the engine has no operation for a gate-kind reject, the UI shows only what exists, states the limitation, and you record it as a Decision and a Known limitation. Do not add semantics silently.

B14 No auto-approve in final. The UI never exposes auto_approve for the final profile. Sandbox/draft follow the existing policy.

B15 Service-level enforcement. Checklist completeness (G3), confirmations and cost tokens are enforced in services, not only in widgets.

B16 No operator-typed filesystem paths. The UI never takes a path from the operator. Media is addressed by sha through media_ref. Deletion happens only in the retention service.

B17 Deviations. Every Phase 1–5 change beyond §O is reported with the old line, the new line and the reason.

B18 Determinism. Tests are offline and deterministic. Real ffmpeg is allowed where Phase 5 already uses it.

B19 Streamlit API facts come from my memory and are ⚠. C1 verifies each one against the installed version. Use the specified fallback for any API that is absent.

B20 No long-running work in the Streamlit process. Nothing that takes more than about 1 s runs in a script rerun. Heavy work is a worker job or a bounded local ffmpeg call behind an explicit button.

C. Discovery (before any code) → PHASE6_DISCOVERY.md, committed first and embedded verbatim in the report
Answer from source and from running things. Where the prompt and the code disagree, the code wins and you fail closed.

C1 Streamlit. Is it installed, and what are the pyproject extras? Print pip show streamlit. For each API, check that it exists in the installed version: st.navigation/st.Page, st.fragment(run_every=), st.dialog, st.video with a path, st.query_params, st.radio(index=None), .st-key-<key> CSS class hooks, streamlit.testing.v1.AppTest. Run a 10-line AppTest smoke in this sandbox and report whether AppTest works here. Record the fallback chosen for each missing API (dialog → inline confirm form; fragment → manual refresh button; navigation → pages/).
C2 CLI → logic map. For every command the UI needs, give the file:line and whether the logic is inline in cli.py or already in a service/repo. The commands are: run, resume, gates list/show/approve/reject, shot list/regenerate, narration show/edit, budget status/reset, bible …, export, render rebuild, publish mark, purge plan/run/gc, doctor, encode probe, media preview. List the exact options of run (series, concept, source_ref/license, languages, aspects, profile, caps, --allow-paid-llm, demo).
C3 Gate semantics. For G1 on shot_plan, G1 on metadata_safety, G0, G2 and G3: what do approve, reject and request_changes do in the engine? What do they enqueue? Which subject filters exist (shots, sheets, deliverable)? Resolve the §8.3 vs §4.7 conflict from Phase 5: run the sandbox demo and list the gates actually created, in order, for the demo and for the production-shaped run.
C4 Worker. How are jobs claimed (atomic?), what is the heartbeat, is there any lock or pid file, what happens with two workers, and what are the stop semantics (including Windows)?
C5 DB access. Connection factory, thread affinity, WAL/busy_timeout, sync vs async repos, how the CLI opens connections, and how tests do.
C6 Narration. What narration edit does: validations, what it invalidates, where text/text_final live, where the tashkeel pass sits relative to G1 and S5a, and the exact function S5a uses to compute billable characters and cost.
C7 Budget. The functions behind budget status --by-model, the gate panel and estimates, kill-switch trip/reset, and where per-run and monthly caps are read.
C8 Media. cas.resolve, asset kinds, the sizes of the demo animatic and render, what media preview generates, and how a purged asset is represented.
C9 Shots. shot list/regenerate internals, the attempt model, any regeneration caps, and regeneration semantics for keyframes vs clips after G2.
C10 Export/publish/purge. Function signatures and the errors raised. Does the exports row record the profile? Is the S13 block computation callable as a dry run? Where does allow_repay_purged come from at the CLI today?
C11 Language metadata. The contents of language/. Is there per-language direction or display-name metadata? If not, where do you add rtl: bool and display_name (inside the allow-listed language/ or config/)?
C12 Test infra. The helpers in tests/media_env.py and how they run a worker to a park. Run pytest --durations=30 -m "not slow" and report the slowest 30. Run pytest --collect-only -m slow -q and resolve what the "1 deselected" is. Report the markers in use.
C13 Phase 5 audit confirmations.
(a) The production segment container, timescale flags and exact ffmpeg argv.
(b) The GC code path, with the relevant lines quoted.
(c) Whether _r3 works.
(d) What publish mark checks.
(e) Exactly which statuses run:in_flight protects, and halted_budget specifically.
(f) The probe argv (frames and geometries).
(g) The ffmpeg -version and ffprobe -version lines.
D. Hardening (Steps 0–1, before any UI code)
H6.0 Evidence debts.
Quote real ruff check src tests and mypy output in the report.
Resolve the "1 deselected" question.
Add scripts/check_test_ids.py plus tests/mandatory_test_ids.json, listing all mandatory IDs of Phases 5 and 6. The script fails if an ID is not present in a test function name or docstring (T-XXX-NN). Wire it into CI (T-TID-01).
Where Phase 5 IDs are missing or only cited by file, add the ID to the existing test's docstring. Do not weaken or move tests.
H6.1 GC and purge safety (A1).
purge gc refuses (GcRefused) if the worker lock is held, if any pipeline_runs.status='running', or if any job is claimed or running.
A CAS orphan is deletable only if it has no assets row, no reference in any stage_runs.output_json or cache_entries, and an mtime older than retention.gc_grace_minutes (default 60 ⚠ uncalibrated).
data/tmp/** entries are deletable only if older than the grace period and not under a render dir of an in-flight run.
Re-check at deletion time. GC must be idempotent and crash-resumable.
run:in_flight protection must include awaiting_approval, pending, running and halted_budget. If C13(e) shows otherwise, fix it.
Tests:
T-GC-01: an orphan younger than grace is kept.
T-GC-02: a held worker lock blocks GC.
T-GC-03: a render dir of an in-flight run is kept.
T-GC-04: crash mid-GC, then re-run, is idempotent.
T-GC-05: halted_budget and awaiting_approval runs' assets are protected from purge.
H6.2 Repay-purged flow (A8).
AssetPurged carries {sha, kind, stage, subject, estimated_repay_musd}.
Remove the purge-time --allow-repay-purged semantics (s15_purge_allow_repay). Report this as a Deviation.
Add services.retention.repay_preview(...), which returns a CostPreview.
Add authorize_repay(...), which writes a one-shot, cache-key-scoped, audited authorization row. It is stored in operator_actions with consumed_at, and it is consumed by the next gateway call for exactly that cache key.
The gateway derives allow_repay_purged only from an unconsumed authorization matching the key.
CLI: studio resume <run> --allow-repay-purged --stage S [--subject X] --yes, with the cost shown.
Published or archived episodes stay EpisodeClosed.
Tests:
T-PUR-08: scoped. Another purged key is still blocked.
T-PUR-09: one-shot, and audited.
T-PUR-10: a preview is shown, and no provider call occurs before authorization.
H6.3 Coverage debts (A4).
pipeline/qc_render.py ≥ 88%.
providers/factory.py, db/migrate.py and providers/openai_llm.py ≥ 85%. For migrate.py, cover the failure and rollback paths and the partially-applied-database detection.
Add floor rules for all four to coverage_floors.json.
Add studio.services and studio.ui to the --cov roots, with floors: services/* ≥ 90%, UI helper modules (rtl, redact, format, media, theme) ≥ 90%, UI pages ≥ 75%.
Measure and report studio.cli coverage after extraction. No gate yet, but the report must show the number.
No # pragma: no cover to reach any number.
H6.4 Render timing proof (A2).
(a) Report the production segment container and exact argv (C13a).
(b) Join 12 segments of mixed lengths, including a 1-frame and a 5-frame one, using the production path. Then ffprobe the per-packet pts_time and report min and max Δ, the monotonic count, and the count of Δ deviating more than 1/fps by more than 1 ms.
(c) If the production configuration is not regular, fix it. Pin one explicit timebase for all segments (an explicit -video_track_timescale for mp4, or a container whose timebase divides 1/24 exactly, for example 90 kHz mpegts ⚠). Re-measure.
(d) Add S12 check pts_regular: fail on non-monotonic PTS. Warn if the max |Δ − 1/fps| exceeds qc.render.pts_jitter_ms. Set the default from your observed production jitter plus margin, and report the observed value.
(e) T-QCR-04: a purpose-built render that mixes timescales (reproducing the run-D failure) fails pts_regular, and the production render passes it.
(f) T-RTM-01: the production join stays within bound (real ffmpeg, Windows CI included).
(g) Do not add a silent re-encode fallback. Failure stays a failed stage with a clear message.
H6.5 Restore the A6 property. Add an integration test, T-PRE-01. The cap covers text and S14 cost but not the media estimate. The expected result is halted_budget at s4p with zero paid media calls, and the audit message contains expected media spend. Keep the helper-level test.
H6.6 Pragma and test hygiene (A9).
T-EXP-09: three consecutive re-renders produce _r2 and _r3, the old dirs are intact, and nothing is overwritten.
Move the two test-only accessors out of src/ or cover them, then remove their pragmas.
T-RET-01: after S10, a raw clip is keep_n_days, and a retention-upgrade failure writes an audit row (WARN) and is not silent.
H6.7 Publish guard and documentation (A7, A13).
If exports does not record the profile, add it in migration 008.
publish mark refuses non-final exports unless --allow-non-final --reason … is given (audited). T-PUB-01.
Add the S14 placement to the Deviations (a G1-ancestry side branch, with a paid reservation before s4p). Correct T-BIB-04's description.
H6.8 CI runtime. Report the slowest 30 tests. Remove obvious waste, such as repeated demo runs that can use module-scoped fixtures, without changing any assertion. Goal: the non-slow suite ≤ 25 min on Linux with coverage ⚠. Report the outcome. Do not weaken tests, and do not drop floors. Mark a test slow only if cheaper tests keep its module above floor.
H6.9 Worker single-instance lock (also used by H6.1).
core/locks.py provides a stdlib file lock: fcntl.flock on POSIX, msvcrt.locking on Windows ⚠.
studio worker takes data/locks/worker.lock non-blocking. If it fails, it exits with code 3 and a clear message. After acquiring, it writes worker.json (pid, started_at, version) and heartbeats it.
services.system.worker_status() probes with try-lock and reports running|stopped.
T-WRK-01: a second acquirer fails while the first is alive (subprocess), and the lock is acquirable after the first is killed.
T-WRK-02: worker status from a probe.
T-WRK-03: the stale worker.json of a dead pid is not reported as running.
H6.10 Doctor.
Add a row that prints both ffmpeg and ffprobe versions, with WARN if the majors differ.
The NVENC row shows the first ffmpeg error line, not the tail.
studio encode probe --verbose prints the argv and the full redacted stderr.
Fix the report-count typo. T-DOC-01.
E. Architecture decisions
E1 Layers.
studio/services/ is the application layer, with sync functions that return frozen dataclass DTOs.
A Services facade is built per request, with svc.read (a query-only connection) and svc.write (read-write). Never cache a DB handle across Streamlit reruns, and never put one in session_state.
Async engine calls go through services/_runtime.py::run_coro. It uses asyncio.run if no loop is running in the thread, otherwise a helper thread.
cli.py becomes a thin printer over services. Extraction is a pure move.
E2 Processes.
studio ui is a launcher: it checks that migrations are current (it refuses if not, and does not auto-migrate), checks that streamlit imports (otherwise it prints pip install -e ".[ui]"), then starts the worker as a child process (unless --no-worker) and then Streamlit.
It passes the loopback address and these flags: --server.headless true, --browser.gatherUsageStats false, file watching off, XSRF on ⚠.
It refuses a non-loopback host unless --unauthenticated-ok-i-know is given.
On exit it sends SIGTERM to the worker, waits 10 s, then kills it. Recovery already handles a killed worker. On Windows, use the closest equivalent ⚠.
Never start the worker from inside a Streamlit script, because reruns would duplicate it.
The worker logs to data/logs/worker.log, and the UI logs to data/logs/ui.log (rotating, redacted).
E3 DB.
A fresh connection per rerun action, opened and closed in a with, in WAL mode with busy_timeout.
Read pages use query_only=ON. T-SVC-04 proves that a write attempt on svc.read raises.
E4 DTOs and errors.
DTOs: RunView, GateView, GatePanelView, CostPreview, ShotView, AttemptView, BudgetView, ExportView, ProposalView, PurgePlanView, DoctorRow, MediaRef.
Errors: ServiceError ← NotFound, Conflict, StaleSnapshot, CostChanged, ConfirmationRequired, PolicyRefused, InDoubt.
The UI maps errors to a message plus a remediation. It never shows a raw traceback; it logs it (redacted) with a short error id.
E5 Commands: preview → confirm → execute.
Every write takes ActionContext(idempotency_key, confirm_token, typed_confirmation|None).
confirm_token is a hash of (action, subject, estimate_musd, snapshot). Remaining caps are excluded so the token is stable. On mismatch the service raises CostChanged. The gateway reserve remains the hard cap.
Above ui.typed_confirm_above_usd (⚠ uncalibrated, default 5.00), the operator must also type a phrase. The service checks it.
Replaying an idempotency_key returns the stored result without re-execution. A started row with no result means in_doubt: paid actions are never re-run automatically and the UI shows the details. Naturally idempotent free actions may re-run.
Every command writes an audit row ui_<action> with a sanitized payload.
E6 Stale-tab binding (B6). Reject and approve take (gate_id, snapshot_hash_shown). The service compares with the current gate and raises StaleSnapshot.
E7 Refresh. Only the Inbox status strip and the run-progress panel auto-refresh, via st.fragment(run_every=…) (ui.refresh_s, default 3). Never auto-refresh a page that holds an editor, a form or a video. Fallback if fragments are absent: a manual "Refresh" button.
E8 Media serving.
services.media.media_ref(sha) resolves via cas.resolve. It verifies the resolved path is inside data/cas (path traversal) and that the file is live. A purged asset returns a placeholder with the reason, never an exception.
The UI plays video with st.video(path) up to ui.inline_video_max_mb (default 250 ⚠ uncalibrated). Above that it shows the sha, the size and the STUDIO_HOME-relative path.
It does not offer a proxy in v1. Record this as a Known limitation.
Whether Streamlit buffers large files in memory is unverified. Put it in the register.
E9 Redaction (services/redact.py, applied at the service boundary for any text from provider_calls, audit payloads, errors and doctor).
Mask the exact values of every *_KEY/*_TOKEN/*_SECRET env var (length ≥ 8) and every .env value.
Mask URL query strings, and any URL containing signature, token or key parameters.
Replace absolute home and STUDIO_HOME prefixes with $STUDIO_HOME or ~.
Never display remote_handle_json raw.
T-SEC-01 plants secrets in each source.
E10 RTL and HTML (ui/rtl.py).
One constant CSS block, injected once. It targets the editor containers by key class (.st-key-<key>, or fallback) with direction: rtl; unicode-bidi: plaintext; text-align: start.
Dynamic previews are <div dir="auto"> with html.escaped content.
The per-line direction toggle (auto/rtl/ltr) is the fallback when CSS hooks are absent.
Keys are generated only from ULIDs and [A-Za-z0-9_].
E11 Session state holds only ids, form drafts and idempotency keys. Never DB handles, providers or large blobs. Every confirm dialog generates a new idempotency_key when it opens.
E12 Language. Languages, aspects and defaults come from settings and ctx.languages. Direction and display name come from C11 metadata.
F. Config (all ⚠ uncalibrated unless stated)
YAML

ui:
  host: 127.0.0.1          # non-loopback refused by the launcher
  port: 8501
  refresh_s: 3
  inline_video_max_mb: 250
  table_page_size: 50
  typed_confirm_above_usd: 5.00
retention:
  gc_grace_minutes: 60
qc:
  render:
    pts_jitter_ms: <set from H6.4 measurement>
The UI never writes YAML. Config changes stay manual (see Decisions).

G. Migration 008_ui.sql
operator_actions:
id
idempotency_key UNIQUE
action
subject_kind
subject_id
payload_json (CHECK json_valid)
result_json
status (CHECK in started|succeeded|failed)
consumed_at (used by repay authorizations)
created_at
finished_at
exports.profile, if C10 shows it is missing.
Enumerate every CHECK touched by new values. Lesson from 006: SQLite cannot widen a CHECK without a table rebuild.
T-MIG-02: chain 001→008 over a seeded 004 database, foreign_key_check clean, and data preserved.
H. Service catalogue
Names are suggestions. Record changes as a Decision.

Module	Functions (read unless marked W)
runs	list_runs, get_run (stage rows, jobs, errors), create_run_preview / start_run W (mirrors studio run, including --allow-paid-llm as an explicit acknowledgment), resume_run W
gates	list_gates(status), get_gate (kind, stage label, round, snapshot, frozen presented panel, live panel, per-kind payload), decision_preview, approve_gate W, reject_gate W (subjects: shots, sheets, deliverable; reason), gate_history
narration	get_narration, preview_edits (changed lines, billable-char and cost delta using S5a's own function, stale stages), save_edits W (optimistic concurrency per line)
shots	list_shots, attempt_history, regenerate_preview, regenerate W
budget	budget_view, by_model, ledger(page), potential_orphans, killswitch_status, killswitch_trip W, killswitch_reset W (confirm)
media	media_ref, animatic_view, render_view, qc_view
export	export_preflight (dry run of S13 blocks and flags, from export/blocks.py), export_run W (override requires reason and typed phrase), list_exports, render_rebuild W
bible	bible_view, versions, diff, proposals, proposal, accept W, reject W, propose_preview / propose W
retention	publish_mark W, purge_plan, purge_run W, gc_plan, gc_run W, repay_preview, authorize_repay W
system	doctor_rows, worker_status, encoder_probe(refresh), config_summary (redacted, read-only)
I. Pages
Navigation order: Inbox, Episodes, Review, Budget, Series Bible, System. Gate deep links use st.query_params (fallback: session_state). Controls use text labels as well as color, and status is never conveyed by color alone.

Inbox ("Needs you").
Pending gates across runs, labelled by stage name and round ("Script · round 1", "Metadata & safety · round 1", "Character sheets", "Animatic", "Final render"). Never by kind alone (A14).
Failed runs with a Resume button. halted_budget runs. potential_orphan calls.
Worker status with a banner "worker stopped: approved work will not run". Kill-switch state. Budget summary (monthly used/remaining, in $).
The status strip auto-refreshes (E7).
Episodes.
List: title (RTL-safe), series, status, run status, languages, aspects, spent/cap, updated, paginated.
New episode form. Fields are exactly studio run's inputs (C2). The source_ref/source_license fields appear when "adaptation" is chosen. Profile is sandbox|draft|final. The final profile is hidden or disabled with a reason when registry checks fail (the same checks as the CLI). A paid-LLM acknowledgment checkbox appears with the S1–S4 estimate (CostPreview).
Detail tabs: Pipeline (stage table, jobs, errors with remediation) · Script (scenes, shot plan, metadata) · Narration (editor, K) · Shots (attempts, regenerate) · Costs · Export & Publish · Retention.
Review (a gate, by gate_id). The page header shows the stage label, the round, the run and the frozen presented gate panel next to the live panel, with drift highlighted. Per-kind bodies are in J. Approve and reject sit in a confirm step.
Budget.
Monthly and episode caps (used/remaining) and a by-model table.
A ledger of provider_calls: status, cost, cache-hit flag, redacted.
potential_orphan rows are listed prominently ("possible double charge, check the provider dashboard").
Kill-switch trip (always allowed) and reset (confirm).
Series Bible. See §M.
System.
doctor_rows (read-only), worker status, encoder probe with a free "re-probe" button, and a redacted config summary.
GC plan and run (with H6.1 refusals shown).
A "CLI-only operations" help panel: tts audition, media audition|smoke, audio calibrate, library scan, voice set (see Decisions).
J. Gate bodies
All gate decisions run through services.gates. Show the frozen presented panel and the live panel (estimate by bucket, spent, remaining caps, ok|over_remaining_cap). When the verdict is over_remaining_cap, approval needs an explicit acknowledgment. The approve preview text says what spend the approval releases.

G1 Script (shot_plan). Scenes, shot plan per track and aspect, and narration per language (RTL-aware). A link to the narration editor. Approve. A reject or request-changes action exists only if C3 shows the engine has one (B13).
G1 Metadata & safety (metadata_safety). Title, description and tags per deliverable, safety and issues[] prominently. A UX-only checkbox "I have read N flagged issues" is required when safety == flagged. Document it as a UX guard, not policy.
G0 Character sheets. One panel per character and role with the candidate images and any approved row. Per-sheet reject with a reason (the _request_changes_sheets path), with a regeneration CostPreview. Gate approve. Sheet refinement beyond what the engine supports is out of scope (B13).
G2 Animatic.
Video player for the animatic, the shot table with keyframe images, and the S6 timing.
Select shots and reject with a reason: the preview shows the exact re-pay for those keyframes, and the same path as gates reject --shots. A reject-all shows the total cost.
Approve shows the clip projection from the panel.
G3 Final render (a tab per deliverable).
Player, and the S12 report: one row per check with PASS/WARN/FAIL text, details and advice.
export_preflight: "If you approve now, S13 would …" with the final-profile blocks and the draft flags. This is a dry run (C10).
Checklist form: reviewed_full_render, audience_made_for_kids (a radio with no default), ai_disclosure (default true), third_party_ip_confirmed, licenses_confirmed. Approve is disabled until the form is complete, and the service enforces it again (B15). In draft with auto-approve, the checklist is auto-marked per Phase 5.
Reject takes a deliverable and a reason, and re-runs S11 (free). A re-render creates a new snapshot and a new round.
reviewed_full_render is an attestation. The UI cannot verify playback. Say so in the limitations.
K. Narration editor (RTL)
Editable text_final per line, per language, showing the original text beside it (diff-style). Lines are grouped by scene and shot.
A dir="auto" read-only preview, a per-line direction toggle, a diacritics ratio, and billable characters (len(text_to_send) through S5a's function).
Save is a form. Each line carries a version (hash of the stored value). If a line changed in the meantime, the service raises Conflict for that line and the form shows a merge hint.
Impact preview before save. It shows the changed lines, the TTS re-pay (uncached lines only), and the stale stages. If S5 already succeeded for an edited line, show the re-pay in the confirm step (preview + token). If S5 has not run, show "no spend yet" and the estimate delta.
Validation (service level). Reject bidi embedding/override/isolate controls (U+202A–202E, U+2066–2069) with a clear message. Warn on zero-width characters and tatweel. Never normalize silently. Whether NFC normalization is wanted is a Decision for you to report.
The editor is available while a G1 round is pending or at any time before S5 spends, and afterwards with the warning above.
L. Shots and attempts
A shot table: status, accepted attempt, QC, cost, model, attempt count.
Attempt history per shot (kind keyframe|clip, QC status, cost, model key, nonce, timestamps) with image or clip preview and a side-by-side comparison of two attempts.
Regenerate takes keyframe|clip, selected shots and a reason, previews the exact cost, then confirms. Show the attempt count and cost so far, with a warning at ≥ 3 attempts. Nothing is blocked.
Clip regeneration after G2 follows the engine's semantics (C9). Do not invent them.
M. Series Bible
A viewer for the current version: characters, locations, plot events, unresolved threads, continuity notes. Version list and a structural diff between two versions (services.bible.diff).
Proposals.
List and detail per proposal: facts grouped by type, and each fact's evidence scene ids resolved to scene text in an expander.
Accept or reject the whole proposal only. Accept bumps the bible version with audit. A proposal whose base version moved shows as stale, with Accept disabled and a paid "regenerate" action (preview, confirm).
Proposals are never auto-applied in any profile.
N. Export, publish, purge
Export tab.
Per deliverable: the exports rows, STUDIO_HOME-relative directory, file list with sha256, and the metadata.json content with redaction applied.
"Export now" appears only when G3 is approved for the current render sha. Re-exports create _rN.
The commercial-use override requires a reason (≥ 20 chars) plus a typed phrase. It is final-profile only and audited.
render_rebuild is free. Warn that a new render needs a new G3 round.
Publish.
A URL field accepts http or https only, with no whitespace and ≤ 2048 characters. It is never fetched.
A published-at timestamp defaults to now (UTC).
A typed confirmation names the episode. The copy states that this closes the episode to paid stages and enables purge.
H6.7 applies: non-final exports are refused unless explicitly allowed with a reason.
Retention.
Purge plan: classes, sizes, reasons, and the protected list.
Run: typed confirmation of the episode id prefix. It refuses an unpublished episode and shows progress. It reports locked files and tells the operator to close the player and re-run.
GC is on the System page.
When a stage fails with AssetPurged, the Pipeline tab shows the repay flow (H6.2): preview, authorization, then resume.
O. Authorized changes
Anything else needs a Deviation.

cli.py extraction to services, including the new commands ui and resume --allow-repay-purged.
studio worker lock behavior (H6.9) and exit code 3.
Gateway/CallContext allow_repay_purged derivation (H6.2), and removal of the purge-time flag.
S12 pts_regular and its config key. Segment timebase pinning (H6.4).
GC rules and run:in_flight protection (H6.1).
Migration 008.
publish mark guard.
Doctor rows and encode probe --verbose.
Test-only accessor moves and test additions.
Floors, CI and --cov roots.
Language metadata in language//config/ (rtl, display_name).
P. Tests (mandatory IDs; each must appear in a test function name or docstring)
Hardening:

T-TID-01
T-GC-01..05
T-PUR-08..10
T-COV-02
T-QCR-04
T-RTM-01
T-PRE-01
T-EXP-09
T-RET-01
T-PUB-01
T-DOC-01
T-MIG-02
T-WRK-01..03
Service layer:

T-SVC-01: characterization. Golden CLI output for every extracted command, recorded in Step 0 before extraction and identical after.
T-SVC-02: services never call providers or the gateway (spies). Paid actions only enqueue.
T-SVC-03: DTO money fields are ints.
T-SVC-04: svc.read rejects writes.
T-SVC-05: error mapping.
Actions:

T-ACT-01: idempotent replay.
T-ACT-02: an in-doubt paid action is never auto-re-run.
T-ACT-03: a token mismatch gives CostChanged.
T-ACT-04: a stale snapshot is refused on approve and on reject.
T-ACT-05: the typed confirmation above threshold is enforced by the service.
Gates and shots:

T-UIG-01: approve via service parks and releases correctly, and S10 makes zero calls before G2 approval.
T-UIG-02: G3 incomplete checklist refused in final, in the service.
T-UIG-03: reject of shots 3 and 7 shows the same cost as the CLI and re-pays only those.
T-UIG-04: approval with the worker stopped enqueues and the banner shows.
T-UIG-05: a non-render G3-kind round never unlocks export.
Narration:

T-NAR-01: optimistic conflict.
T-NAR-02: the impact preview equals S5a's cost function.
T-NAR-03: bidi controls are rejected.
T-NAR-04: the RTL CSS is constant, and previews are escaped.
T-NAR-05: an edit after S5 requires re-pay confirmation.
Media:

T-MED-01: traversal refused, and purged gives a placeholder.
T-MED-02: the oversize video path.
Security and process:

T-SEC-01: redaction of planted secrets (env, remote_handle_json, audit, errors, doctor).
T-SEC-02: AST, unsafe_allow_html allow-list.
T-SEC-03: AST layering.
T-SEC-04: the launcher refuses a non-loopback host.
T-SEC-05: no network (socket patched) in services and AppTest runs.
T-SEC-06: a page-text scan finds no planted secrets or absolute home paths.
T-LCH-01: launcher argv (loopback, headless, telemetry off), worker spawn and teardown with a fake Popen.
T-LCH-02: refuses when migrations are behind.
UI (AppTest):

T-UI-01: every page renders on an empty DB and on a seeded DB with no exceptions.
T-UI-02: Inbox content.
T-UI-03: Budget numbers equal budget status.
T-UI-04: episode detail tabs.
T-UI-05: Bible proposals accept, reject and stale.
T-UI-06: export override needs a typed phrase.
T-UI-07: purge needs typed confirmation.
T-UI-08: purge plan equals the CLI.
T-UI-09: Doctor rows equal the CLI.
T-UI-10: gate labels use stage names.
Integration:

T-UI-E2E-01: a scripted operator walk through services only (worker in-process): create the run, approve every gate in its true order, export, publish mark, purge plan.
T-UI-E2E-02: production-shaped, driven by services, with no paid call before its gates are approved.
T-UI-E2E-03: --languages ar,en shows both deliverables with per-deliverable G3 decisions, and image and video counts are unchanged.
Lint and CI:

T-LANG-01 extended to services and ui.
T-CI-03: the CI invocation, the new roots and floors, and the ID guard.
Q. Coverage and CI
TOTAL ≥ 91% with the new roots included.
Floors per H6.3.
The ruff and mypy --strict runs are clean, and you quote their output.
Windows CI runs the new real-ffmpeg tests and the lock tests.
The CI job installs .[ui]. Add AppTest tests to the same job unless you split by marker per H6.8.
R. Implementation order
One commit per step, with the suite green at each.

Stage A: foundation
0. Discovery, H6.0 and the characterization snapshots of CLI output (T-SVC-01 goldens).

H6.1–H6.10, with one commit per item.
Migration 008, core/locks.py and the worker lock, operator_actions, the services skeleton (errors, dto, runtime, db, actions, redact, media), and T-SVC/T-ACT/T-SEC-01.
Service extraction by area, in this order: gates, runs, shots, narration, budget, export/render, bible, retention, system/doctor. The CLI delegates, and the characterization tests stay green unchanged.
Launcher, app shell, navigation, theme/RTL helpers, and the read-only pages (Inbox, Episodes list and detail, Budget, System), plus the security lints. Write PHASE6A_CHECKPOINT.md.
Stage B: decisions
5. Review page: G1 script, G1 metadata, and the narration editor.
6. G0, shots and attempts, G2 with reject and regenerate.
7. G3 with the checklist, the QC view, export_preflight and render rebuild.
8. New episode form, resume, the run-action flows, and T-UI-E2E-01/02/03. Write PHASE6B_CHECKPOINT.md.

Stage C: lifecycle
9. Series Bible page and proposals.
10. Export, publish, retention, GC, the repay flow and the System actions.
11. Docs (README operator guide, docs/RUNBOOK.md with the weekly workflow and error→action table), doctor completion, CI wiring, floors, and the report.

If your session runs low, stop at a stage boundary and write a partial report. Never leave a half-wired page in the navigation.

S. Report format: PHASE6_REPORT.md
Discovery, embedded verbatim.
Tests by ID, with real tool output and function names.
Coverage: the exact CI output, a per-module table, the floors output, and the studio.cli number.
Deviations (old line, new line, reason).
Decisions on ambiguities, including the H6.4 measurement (table of PTS deltas for the production join).
Known limitations. Include the gate reject semantics that do not exist (B13), the playback attestation, and large video.
Unverified register: every Streamlit API from B19, RTL rendering, video playback and seeking, large-file memory behavior, Windows msvcrt locking, worker teardown on Windows, AppTest fidelity. Each row names the test or manual check that pins it.
Commands (Linux and Windows): pip install -e ".[ui]", studio ui, studio ui --no-worker plus studio worker, the verification block.
Files.
A manual acceptance checklist for the operator, with the screenshots I should ask for.
T. Decisions I made (overrule any)
The UI is read-only on config. YAML edits stay manual.
S14's G1 placement is accepted, with the documentation fix.
The launcher owns the worker, and a file lock enforces a single worker.
tts audition, media audition|smoke, audio calibrate, library scan and voice set stay CLI-only. They are paid or calibration tools, and a missing voice mapping is a setup task.
The purge-time repay flag is removed, replaced by a one-shot authorization.
Bible proposals are accepted or rejected as a whole.
The operator UI is English only. Arabic content is rendered RTL.
No run-cancel feature, because the engine has none.
=== END PHASE 6 PROMPT ===
