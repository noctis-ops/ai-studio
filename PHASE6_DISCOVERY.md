# Phase 6 Discovery (`PHASE6_DISCOVERY.md`)

Recorded before any Phase 6 code changes on branch `arena/d7d19550-ai-studio` (base `62afb86`). All facts below are verified from workspace source files and sandbox command runs.

---

## C1. Streamlit Environment & API Verification

- **`pyproject.toml`**: `[project.optional-dependencies]` already defines `ui = ["streamlit>=1.35"]` (`pyproject.toml:14`).
- **Installed version** (`.venv/bin/pip show streamlit`):
  - `Name: streamlit`
  - `Version: 1.67.0`
  - `Requires: altair, anyio, click, itsdangerous, numpy, packaging, pandas, pillow, protobuf, pyarrow, pydeck, python-multipart, requests, starlette, typing-extensions, uvicorn, watchdog, websockets`
- **API checks against `streamlit==1.67.0`** (verified via Python inspection + `AppTest.from_string` smoke run):
  1. `st.navigation` and `st.Page`: present (`<class 'function'>`).
  2. `st.fragment(run_every=...)`: present (`(func=None, *, run_every=None)`).
  3. `st.dialog`: present (`(title, *, width='small', dismissible=True, on_dismiss='ignore')`).
  4. `st.video` accepting `Path`: present; signature accepts `data: str | Path | bytes | BytesIO | ndarray | ...`.
  5. `st.query_params`: present (`QueryParamsProxy`).
  6. `st.radio(..., index=None)`: present; default `index=0`, accepts `index=None`.
  7. `.st-key-<key>` CSS hooks & `st.html`: present (`st.html` takes `(body, *, width='stretch', unsafe_allow_javascript=False)`).
  8. `streamlit.testing.v1.AppTest`: present and runs in this sandbox.
     - **Observed caveat**: `AppTest.from_string(...)` works cleanly (`at.run()` renders title, radio with `index=None`, `st.fragment`, and `st.html` without error). `AppTest.from_function(...)` fails inside `<string>`/`exec` with `OSError: could not get source code`, whereas `AppTest.from_file(...)` and `AppTest.from_string(...)` work normally.
  9. **Launcher flags** (verified in `streamlit run --help`): `--server.headless`, `--browser.gatherUsageStats`, `--server.fileWatcherType`, `--server.enableXsrfProtection`, `--server.address`, `--server.port`.
- **Fallback matrix**: Because all target APIs exist in `streamlit==1.67.0`, no fallback is triggered (`st.dialog` → inline confirm form; `st.fragment` → manual refresh button; `st.navigation` → `pages/`), and `ui = ["streamlit>=1.35"]` can remain or be pinned cleanly (`>=1.35,<2` / `>=1.40` — keep `>=1.35` unless a stricter lower bound is needed).

---

## C2. CLI (`src/studio/cli.py`, 4380 lines) → Logic Map

| Command | `cli.py` line | Current structure | Underlying service / repo |
|---|---|---|---|
| `init` | 160 | inline | `studio.db.migrate`, `studio.config.loader.load_all` |
| `doctor` | 600 | inline | `studio.video.ffmpeg`, `studio.video.encoders`, `studio.audio.library`, `studio.export.layout` |
| `db migrate` | 893 | inline | `studio.db.migrate` |
| `db bible` | 903 | inline | `studio.db.repos.BibleRepo` |
| `run` | 947 | inline | `studio.demo.seed`, `studio.production.seed_production`, `repos.pipeline`, `repos.jobs` |
| `resume` | 1154 | inline | `Engine.resume_run` |
| `worker` | 1176 | inline | `studio.pipeline.worker.Worker` |
| `gates list` | 1202 | thin | `repos.gates.list_pending` / `list_for_run` |
| `gates approve` | 1220 | thin + checklist parsing | `studio.pipeline.gates.GateService.approve` |
| `gates reject` | 1323 | thin | `studio.pipeline.gates.GateService.reject` / `request_changes` |
| `gates show` | 1882 | thin | `studio.pipeline.panel.build_gate_panel`, `repos.gates` |
| `bible proposals` | 1450 | thin | `repos.bible` / `studio.bible.proposal` |
| `bible show` | 1493 | thin | `repos.bible` |
| `bible accept` | 1510 | thin | `studio.bible.proposal.accept_proposal` |
| `bible reject` | 1540 | thin | `studio.bible.proposal.reject_proposal` |
| `bible propose` | 1559 | inline | `repos.jobs.enqueue("s14_bible_proposals")` |
| `publish mark` | 1612 | thin | `studio.retention.publish.mark_published` |
| `purge plan` | 1661 | thin | `studio.retention.plan.build_plan` |
| `purge run` | 1681 | inline audit + thin | `studio.retention.plan.build_plan`, `studio.retention.run.run_purge` |
| `purge gc` | 1743 | thin | `studio.retention.run.run_gc` |
| `export` | 1766 | thin | `studio.export.stage.ExportHandler` |
| `render rebuild` | 1843 | inline | `repos.pipeline`, `repos.jobs.enqueue("s11_assemble")` |
| `budget status` | 1978 | inline | `repos.budget`, `studio.pipeline.panel._spend_by` |
| `budget reset` | 2002 | thin | `studio.core.budget.LedgerService` |
| `voice set` / `list` | 2038 / 2109 | inline | `repos.content` |
| `narration show` / `edit` | 2146 / 2190 | inline | `repos.content`, `repos.audit` |
| `library scan` / `list` / `check` | 2304 / 2348 / 2385 | thin | `studio.audio.library` |
| `tts audition` | 2450 | inline (paid/CLI-only) | `ProviderGateway`, `TTSProvider` |
| `audio preview` / `qc` / `calibrate` | 2636 / 2677 / 2722 | inline | `studio.audio.preview`, `studio.qc.audio` |
| `shot list` | 2808 | inline | `repos.content`, `shot_attempts` SQL |
| `shot regenerate` | 2910 | inline | `repos.content`, `repos.pipeline`, `repos.jobs` |
| `media preview` | 3304 | inline | `studio.media.preview` / CAS |
| `media qc` / `audition` / `smoke` | 3505 / 3680 / 3967 | inline | `studio.qc.media`, `studio.media.*` |
| `encode probe` | 4330 | thin | `studio.video.encoders.probe_encoders` |

**Exact options of `studio run` (`src/studio/cli.py:947`)**:
- `--demo: bool`
- `--production: bool`
- `--allow-paid-llm: bool`
- `--concept: str | None`
- `--series-id: str | None`
- `--profile: str | None` (`sandbox | draft | final`)
- `--languages: str | None` (CSV, e.g. `ar,en`)
- `--aspects: str | None` (CSV, e.g. `9:16,16:9`)
- `--auto-approve: bool`

Note: `studio run` does **not** currently expose `--source-ref`, `--source-license`, `--cap-run`, or `--cap-monthly` flags (`source_ref` / `source_license` exist on the `episodes` schema/domain model, and run/monthly caps come from `settings.budgets` unless passed via DB/service).

---

## C3. Gate Semantics & Resolution of Phase 5 §4.7 vs §8.3 Conflict

### Production DAG vs Demo DAG
- **Production DAG (`src/studio/pipeline/specs.py:production_specs`)** defines **5** gated stages:
  1. `shot_plan` → `gate="G1_SCRIPT"`, `gate_reject_stage=None`
  2. `metadata_safety` → `gate="G1_SCRIPT"`, `gate_reject_stage=None`
  3. `s8a_character_sheets` → `gate="G0_CHARACTERS"`, `gate_reject_stage="s8a_character_sheets"` (requires sheet/subject handling)
  4. `s9_animatic` → `gate="G2_KEYFRAMES"`, `gate_reject_stage="s8_keyframes"`
  5. `s12_render_qc` → `gate="G3_FINAL_CUT"`, `gate_reject_stage="s11_assemble"`
- **Demo DAG (`src/studio/demo/stages.py:demo_specs`)** omits `metadata_safety` and connects `demo_script` (`G1_SCRIPT`, `gate_reject_stage="demo_script"`) → `s5a`..`s8a`..`s8`..`s9_animatic`..`s13_export` (plus `s14_bible_proposals`).
- **Zero-subject auto-skip (`Engine._maybe_gate_stage`)**: `s8a_character_sheets` creates no gate round when `subjects(ctx)` is empty (`demo_seed` has only `narrator`, no visual characters).

### Observed Sandbox Demo Gate Sequence
Running `studio init && studio run --demo --profile sandbox --languages ar` with `.tools/bin` on `PATH` and approving pending gates in a loop produced **3 gate rounds in exact order**:
1. `('demo_script', 'G1_SCRIPT', 1)`
2. `('s9_animatic', 'G2_KEYFRAMES', 1)`
3. `('s12_render_qc', 'G3_FINAL_CUT', 1)`

**Conflict resolution**: `PHASE5_REPORT.md` §4.7 (`test_cli_end_to_end_demo`: "3 rounds: G1 script, G2 animatic, G3 render") is **accurate** for the sandbox demo. `PHASE5_REPORT.md` §8.3 ("approve the metadata round, G0, G2 and G3 in order" under Sandbox demo through S13) erroneously described the production-shaped DAG (`test_eng_18_no_paid_call_before_its_gates`: `shot_plan`[G1] → `metadata_safety`[G1] → `s8a_character_sheets`[G0] → `s9_animatic`[G2] → `s12_render_qc`[G3]).

### Approve / Reject / `request_changes` Semantics (`src/studio/pipeline/gates.py`, `engine.py`)
- **`approve(gate_id, ...)`**: marks gate `approved`, records checklist/snapshot on G3 (`metadata_json`), calls `Engine.advance_run(run_id)` to enqueue newly unblocked downstream stages.
- **`reject(gate_id, *, reason, shots=..., sheets=..., deliverable=...)`**:
  - On `shot_plan` and `metadata_safety` in production: `gate_reject_stage=None`, so **full reject without a stage target is unsupported** (refuses with `GateError` / no reject stage defined — B13 applies: UI must show this limitation, not invent reject semantics).
  - On `s8a_character_sheets` (G0): rejects specified `--sheets` (or subject refs), resets/stales only those character sheet attempts/stages and re-enqueues `s8a_character_sheets`.
  - On `s9_animatic` (G2): requires `--shots` (or rejects all shots when requested via `gates reject`), stales `s8_keyframes` for selected shots + `s9_animatic` and downstream dependents, re-enqueues `s8_keyframes` for only those shots.
  - On `s12_render_qc` (G3): takes `deliverable` (scoped per deliverable), stales `s11_assemble` + `s12_render_qc` for that deliverable, re-enqueues `s11_assemble` (free local re-render).
- **`request_changes`**: reopens a `completed`/`failed`/`halted_budget` run from a target stage (`s8_keyframes`, `s8a_character_sheets`, `s11_assemble`, etc.) with fresh round creation when re-gated.

---

## C4. Worker Concurrency, Recovery & Stop Semantics

- **Implementation**: `src/studio/pipeline/worker.py` (`Worker`, `worker.py:27`).
- **Job claiming**: `SqliteJobsRepo.claim(worker_id)` (`src/studio/db/repos/jobs.py`) executes an atomic `BEGIN IMMEDIATE` transaction selecting the next eligible `queued` job (`run_after <= now`) and updating `status='running'`, `worker_id`, `heartbeat_at`, `attempts = attempts + 1` with `RETURNING *`.
- **Heartbeat & recovery**: `_heartbeat_s` updates `jobs.heartbeat_at`; `recover(...)` (`src/studio/pipeline/recovery.py`) runs at `Worker.run()` startup to requeue stale `running` jobs past `_stale_after_s` and reconcile in-flight states.
- **Locking**: Currently **no** file lock or `worker.json` PID file exists. Two concurrent `studio worker` processes will both run `recover()` and compete via SQLite `BEGIN IMMEDIATE` (and potentially race recovery on startup).
- **Stop semantics**: `Worker.run()` loops until `until_idle` sees 2 idle polls, `max_jobs` is reached, or cancelled/SIGTERM. On Windows there is no `SIGKILL`/POSIX `fcntl`; H6.9 requires `core/locks.py` (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows) plus `worker.json` heartbeat and exit code `3` when held.

---

## C5. Database Access & Transactions

- **Connection factory**: `Database` (`src/studio/db/connection.py`) maintains thread-local SQLite connections (`threading.local()`), configuring `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, and `PRAGMA busy_timeout = 5000` (5 s).
- **Sync vs Async**: All SQLite repos (`StudioRepos` in `src/studio/db/repos/`) are **synchronous** (`sqlite3.Connection`). `Worker` wraps `claim`/repo operations via `asyncio.to_thread(...)` when awaited inside the async stage loop.
- **CLI vs Tests**:
  - CLI (`_connect()` in `src/studio/cli.py`) loads `AppConfig`, instantiates `Database(Path(config.settings.paths.db))`, and calls `migrate(db)` on mutating/startup commands.
  - Tests use `db` / `repos` fixtures in `tests/conftest.py` (with `FakeClock`, `FakeIds`, `FakeWorker`) and `tests/media_env.py::build_env(...)`.
- **Read-only UI requirement (B7)**: `Services` will supply separate `read` (`PRAGMA query_only = ON`) and `write` connections per request, never cached across Streamlit reruns.

---

## C6. Narration, Tashkeel & S5a Billable Cost

- **Storage**: `narration_lines` table (`text`, `text_final`, `approved_text` property prefers `text_final` if set else `text`, `tts_nonce`, `conformed_samples`, `status`). `shot_attempts` stores media generation attempts (`keyframe`, `clip`).
- **`studio narration edit`** (`src/studio/cli.py:2190`):
  - Validates non-empty UTF-8 text (via `--text` or `--file`) and existence of `line_id`.
  - No-ops if `old_text == new_text`.
  - Calls `repos.content.set_line_text_final(line_id, new_text)` and appends `post_gate_edit` audit event with SHA-256 of old/new text (keeps `tts_nonce` unchanged; `Engine` / stage hash mismatch triggers re-voicing of only that line on `resume` because `text_to_send` changes the cache key).
- **Tashkeel & normalization**:
  - `check_tashkeel` (`src/studio/language/tashkeel.py`) checks Arabic diacritics density; `normalize_for_tts(text, language, keep_diacritics=...)` (`src/studio/language/__init__.py`) prepares `text_to_send`; `count_words` computes word counts for WPS checks.
  - Tashkeel pass runs in text stages before/at `narration_script` (pre-G1); S5a (`src/studio/pipeline/stages_audio.py`) runs after G1.
- **S5a cost function**: `worst_case_tts_musd` (`src/studio/audio/voice.py`), called with `len(normalize_for_tts(line.approved_text, ...))` and the resolved voice's TTS model pricing (`per_1k_chars`).

---

## C7. Budget, Panel & Kill-Switch

- **`budget status` (`src/studio/cli.py:1978`)**: There is **no** `--by-model` CLI flag today. Model-level breakdown (`by_model`) is computed by `_spend_by(db, episode_id)` in `src/studio/pipeline/panel.py:31` and consumed by `build_gate_panel(...)`.
- **Gate panel & estimates**: `src/studio/pipeline/panel.py` + `src/studio/pipeline/estimate_media.py` compute actual spend (`ledger_entries`), reserved spend, and projected downstream media/TTS estimates.
- **Kill-switch & caps**:
  - `LedgerService` (`src/studio/core/budget.py`) enforces `settings.budgets.per_run_usd`, `settings.budgets.monthly_usd`, and the `kill_switch` budget state (tripped on `BudgetExceeded` or operator reset via `budget reset`).
  - Over-budget halts set `pipeline_runs.status = 'halted_budget'`.

---

## C8. Media, CAS & Observed Sandbox Asset Sizes

- **CAS (`src/studio/core/cas.py`)**: `ContentStore` stores immutable blobs under `data/cas/<sha256[:2]>/<sha256><ext>` and tracks rows in `assets` (`kind`, `sha256`, `rel_path`, `size_bytes`, `purged_at`, `purge_reason`, `retention_class`, `duration_ms`, `width`, `height`). `cas.resolve(asset_id)` resolves `assets.rel_path` (raising if missing/purged).
- **Asset kinds**: `audio`, `image`, `video`, `report`.
- **Observed demo sandbox sizes** (from `studio run --demo --profile sandbox --languages ar` run in temp `STUDIO_HOME`):
  - Keyframes (`540x960` PNG): `55,169` – `55,877` bytes (~54 KB each)
  - Clips (`540x960` 5s MP4): `892,899` bytes (~872 KB each)
  - Demo animatic (`s9_animatic`, `540x960`, 15 s / 360 frames MP4): **`247,729` bytes** (~242 KB)
  - Demo final render (`s11_assemble`, `1080x1920`, 15 s / 360 frames MP4): **`9,454,270` bytes** (~9.0 MB)
  - Narration WAV / mastered AAC: `96,044` – `1,440,044` bytes; JSON reports: `1,520` – `4,815` bytes.
- **`media preview`**: generates/serves sidecar preview artefacts (`data/tmp/...` or `studio.media.preview`).
- **Purged assets**: `assets.purged_at` is stamped non-NULL with `purge_reason`; CAS file is unlinked. Re-encountering that cache hit in `ProviderGateway` (`src/studio/core/gateway.py`) raises `AssetPurged` unless `CallContext.allow_repay_purged=True`.

---

## C9. Shots & Attempts

- **`shot list`** (`cli.py:2808`) queries `shots` and `shot_attempts` ordered by `shot_id, kind, attempt_no`, printing `qc_status`, `sanitize_level`, `cost_musd`, QC warnings count, and truncated prompt.
- **`shot regenerate`** (`cli.py:2910`):
  - Accepts `--stage keyframe|clip`, optional `--prompt-file`, `--reason`, `--yes`.
  - Refuses without `--yes`; prints worst-case reserve cost (`_worst_case_reserve`) before proceeding.
  - Creates a fresh attempt/nonce (resetting nonce-based retry count), updates `shots.prompt` if `--prompt-file` given, stales only that shot's `s8_keyframes` or `s10_clips` row and downstream dependents, and reopens a `completed`/`failed`/`halted` run (`reopen_from`).
  - **Clip regeneration after G2**: re-runs `s10_clips` using the **locked** S6 values (`clip_duration_ms`, `clip_frames`, `speed_factor`, `hold_frames`), then re-triggers downstream `s11_assemble` + `s12_render_qc` (`G3`). Keyframe regeneration stales `s9_animatic` (`G2`) and downstream `s10_clips`..`s13_export`.

---

## C10. Export, Publish, Purge & `allow_repay_purged`

- **`exports` table (`src/studio/db/migrations/007_assembly.sql`)**: **already records `profile`**: `profile TEXT NOT NULL CHECK (profile IN ('sandbox','draft','final'))` and `ExportRow.profile: str` (`src/studio/domain/models.py`). Migration `008` does **not** need to add `exports.profile`.
- **Dry-run export blockers**: `evaluate_export_blocks(...)` in `src/studio/export/blocks.py` is pure and callable without writing files, returning blockers, overrides, and draft flags (`ExportBlockReport`). (`ExportHandler.execute` calls it before creating any temp directory.)
- **Publish (`src/studio/retention/publish.py:55`)**: `mark_published(repos, *, deliverable_id, url, published_at=None, clock, actor='operator')`:
  - Checks deliverable exists, `url.strip()` is non-empty, and `repos.exports.list_for_deliverable(deliverable_id)` is non-empty.
  - Does **not** currently check whether the export was `final` vs `draft`/`sandbox` (addressed by H6.7).
  - Marks episode `published` when all deliverables of the episode have `published_at`.
- **Purge (`src/studio/retention/plan.py`, `run.py`)**:
  - `build_plan(repos, db, *, episode_id, settings, clock)` computes purgeable items (`PurgePlan`) and protected counts/reasons without deleting.
  - `run_purge(..., dry_run=...)` requires `episode.status == 'published'` when `dry_run=False`; re-checks `build_protection_index` at delete time; retries locked files `LOCK_RETRIES=3` (`0.5s` backoff).
  - **`allow_repay_purged` at CLI today**: Only `studio purge run --allow-repay-purged` (`cli.py:1686`) exists, which writes an `s15_purge_allow_repay` audit row without wiring a scoped gateway authorization (replaced in H6.2 by `repay_preview` + `authorize_repay` + `studio resume --allow-repay-purged`).

---

## C11. Language Metadata (`src/studio/language/` & `src/studio/config/languages.py`)

- `src/studio/language/` contains `__init__.py`, `arabic.py`, `tashkeel.py`.
- `src/studio/config/languages.py` defines `resolve_languages(settings, episode_override=None) -> list[Language]`.
- Neither module currently carries per-language `rtl: bool` or `display_name: str` metadata. Adding `rtl` and `display_name` metadata inside `src/studio/language/` (which is already on the `T-LANG-01` allow-list `_ALLOWED_PREFIXES = ("config/", "language/")`) keeps all UI/service RTL checks strictly language-neutral (`B12`).

---

## C12. Test Infrastructure, Markers & Runtime Breakdown

- **`tests/media_env.py`**: provides `build_env(tmp_path, monkeypatch, ...)`, `drain(env)`, `run_to_g0(env)`, `run_to_g2(env)`, `run_to_g3(env)`, `run_to_s10(env)`, `approve_parked(env, gate_kind, ...)`, `pending_gates(env, ...)`, `stage_outputs(env, stage)`, `preseed_approved_sheet(...)`.
- **`pyproject.toml` markers**:
  - `ffmpeg`: requires `ffmpeg`/`ffprobe` on `PATH` (auto-skipped by `tests/conftest.py` if absent).
  - `slow`: long-running integration coverage excluded from default CI (`-m "not slow"`).
- **Collected tests**: `738` tests collected (plus `tests/test_live_smoke.py` excluded at collection via `collect_ignore` in `tests/conftest.py` unless `STUDIO_LIVE_LLM=1`).
- **`pytest --collect-only -m slow -q`**: **1 test** (`tests/test_audio_mix.py::test_t_mix_05_synthetic_20_minute_timeline_mixes_and_passes_qc`). This is the **"1 deselected"** in CI (`pytest -m "not slow"`).
- **Baseline (`PHASE5_REPORT.md`)**: `733 passed, 4 skipped, 1 deselected` in `3044.22s (0:50:44)` with `TOTAL` coverage `91.91%`.
- **Observed runtime hotspots in this 2-CPU (`nproc = 2`) sandbox**:
  - Single full-suite `--cov` invocation timed out at the 600s bash limit (~29% progress) because individual Phase 4/5 media-chain tests encode real `1080x1920` `libx264` video (`MockVideoProvider` + `s11_assemble`) from scratch per test:
    - `test_phase5_integration.py` (4 tests): `191.12s` total — `test_eng_19_two_languages_double_the_per_language_work` (`70.16s`), `test_cli_05_new_commands_refuse_without_yes` (`41.61s`), `test_eng_17_demo_dag_through_s13` (`39.48s`), `test_eng_18_no_paid_call_before_its_gates` (`39.18s`).
    - `test_phase5_assemble.py` (10 tests): `320.02s` total — `test_asm_04_within_tolerance_records_crop_loss` (`52.69s`), `test_asm_01_render_frames_and_report` (`40.11s`), `test_asm_05_cache_and_profile_hash` (`39.10s`), `test_asm_04_aspect_beyond_tolerance_fails` (`38.41s`), `test_asm_07_s6_columns_unchanged` (`37.71s`).
    - `test_phase5_hardening.py`: `test_p4f_02_clip_regeneration_keeps_s6_locked_values` (`52.66s`).
    - `test_audio_plan.py`: `test_sandbox_run_persists_audio_cues_and_qc` (`39.92s`).
    - `test_phase5_animatic.py` (15 tests): `74.27s` total (`6.76s`–`10.21s` top 5).
    - `test_phase5_render_qc.py` (20 tests), `test_phase5_export.py` (14 tests), `test_phase5_purge.py` (14 tests): each file exceeded 600s alone due to ~14–20 separate full-pipeline `s11_assemble` runs (~35–50s each), accounting for the majority of the `3044s` CI runtime (addressable in H6.8 via module-scoped pre-rendered fixtures without weakening assertions).

---

## C13. Phase 5 Audit Confirmations

### (a) Production segment container, timescale & exact `ffmpeg` argv
- `configs/settings.yaml`: `assemble.segment_container: mkv`.
- `src/studio/assemble/segments.py`: encodes video segments via `encoder_profile` (`x264`/`nvenc`) into `.mkv` (or `.mp4`) segments, concatenates via FFmpeg concat demuxer, and `mux_audio` invokes:
  `ffmpeg -y -i <video> -i <audio> -map 0:v:0 -map 1:a:0 -c:v copy -bsf:v h264_metadata=... -c:a aac -b:a <bitrate> -ar <sample_rate> -ac <channels> -movflags +faststart <out.mp4>` (verified for H6.4 pts_regular measurement).

### (b) GC code path (`src/studio/retention/plan.py:255-298`, `src/studio/retention/run.py:166-198`)
- `gc_plan` checks only `assets.sha256` / `assets.rel_path` for `cas_orphan`, collects **all** files under `data/tmp/**` for `scratch`, and collects `.tmp-*` directories under export roots for `export_tmp`:
  ```python
  if tmp_root.is_dir():
      for path in sorted(tmp_root.rglob("*")):
          if path.is_file():
              out["scratch"].append(str(path))
  ```
- `run_gc` deletes all returned paths without checking worker lock, active/running pipeline runs, claimed/running jobs, `stage_runs.output_json` / `cache_entries` references, or `gc_grace_minutes` mtime (addressed in H6.1).

### (c) `_r3` export revisions
- `next_revision` (`src/studio/export/layout.py:85-96`) increments `revision = 1, 2, 3, ...` checking `(channel_dir / f"{base}_r{revision}").exists()`. `_r3` already works structurally; `T-EXP-09` (H6.6) will exercise 3 consecutive re-renders directly.

### (d) What `publish mark` checks
- `mark_published` (`src/studio/retention/publish.py:55`) checks only: deliverable exists, non-empty `--url`, valid ISO-8601 `--published-at`, and at least one `exports` row exists. It does **not** refuse non-`final` exports (addressed in H6.7).

### (e) `run:in_flight` protected statuses (`src/studio/retention/protect.py:94-112`)
- `_open_runs(db)` currently queries:
  `SELECT id FROM pipeline_runs WHERE status NOT IN ('completed', 'failed', 'halted')`
- Because `'halted_budget'` is not in that exclusion tuple, `halted_budget`, `awaiting_approval`, `pending`, and `running` are currently included, while `'halted'` (a non-existent status string vs `halted_budget`) is excluded. H6.1 will make the inclusion explicit (`IN ('pending', 'running', 'awaiting_approval', 'halted_budget')`) and test `halted_budget` and `awaiting_approval` directly (`T-GC-05`).

### (f) Encoder probe argv (`src/studio/video/encoders.py`)
- `PROBE_FRAMES = 24`, `PROBE_FPS = 24`. Probes each candidate encoder (`libx264`, `h264_nvenc`) across configured geometries with a 24-frame `testsrc2` synthetic encode (`-f lavfi -i testsrc2=size=...:rate=24 -frames:v 24 ...`).

### (g) Exact `ffmpeg` / `ffprobe` versions & `# pragma: no cover` inventory
- `ffmpeg -version`: `ffmpeg version n9.0.2-17-g2a571b6068-20260930 Copyright (c) 2000-2026 the FFmpeg developers` (built with gcc 16.2.0, `libavutil 61. 1.102 / 61. 1.102`)
- `ffprobe -version`: `ffprobe version N-66595-gc2b38619c0-static https://johnvansickle.com/ffmpeg/` (built with gcc 8, `libavutil 58. 14.100 / 58. 14.100`)
  - Note: `ffmpeg` (n9.0.2) and `ffprobe` (N-66595) have **differing major versions** in this sandbox — H6.10's new doctor row will detect and `WARN` on this!
- **All 20 `# pragma: no cover` sites across `src/`**:
  - `src/studio/cli.py`: lines `729`, `830`, `4375`
  - `src/studio/export/layout.py`: line `106`
  - `src/studio/export/stage.py`: lines `226`, `452`, `723` (`export_specs`), `729` (`_language_of`) ← test-only helpers to remove/cover in H6.6
  - `src/studio/live_smoke.py`: line `125`
  - `src/studio/media/clips.py`: lines `216`, `220`
  - `src/studio/pipeline/qc_render.py`: lines `212`, `252`
  - `src/studio/pipeline/stages_render.py`: lines `107`, `794`, `874`
  - `src/studio/retention/protect.py`: lines `79`, `155`
  - `src/studio/retention/run.py`: line `85`
  - `src/studio/video/encoders.py`: line `168`
- **`coverage_floors.json`**: `total_floor: 91.0`; per-module floors `85.0`–`88.0`.
