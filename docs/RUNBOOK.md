# AI Studio Operator Runbook

This runbook documents the day-to-day / weekly operator workflow using the local
Streamlit workbench (`studio ui`) and the CLI (`studio`), plus deterministic
recovery steps for every error or gate refusal.

---

## 1. Pre-flight & Weekly Startup

1. Set `STUDIO_HOME` to the workspace holding `configs/` and `data/` (default: current directory).
2. Run preflight checks once before opening the UI:

```bash
studio init           # idempotent: creates directories and applies migrations 001..008
studio doctor         # checks ffmpeg/ffprobe, registry confirmation, budgets, presets, retention windows
```

3. Launch the workbench:

```bash
studio ui             # binds 127.0.0.1:8501 and spawns one managed `studio worker`
```

Or run the worker in a separate terminal (recommended when debugging worker logs):

```bash
studio worker
studio ui --no-worker
```

> Only one worker may hold `<STUDIO_HOME>/data/worker.lock` at a time. A second
> `studio worker` exits immediately with **exit code 3**.

---

## 2. Weekly Episode Workflow (Inbox → Review → Export → Publish → Purge)

### Step A: Start or inspect a run
* Open **Episodes** → **New episode** (or **Inbox** for active work).
* Choose **Profile** (`sandbox`, `draft`, `final`), **Mode** (`demo` or `production`),
  **Series**, **Title/Concept**, **Languages** (`ar`, `en`, or both), and **Aspects** (`9:16`, `16:9`).
* Paid modes/profiles require explicit confirmation when the estimated episode cost
  exceeds `ui.typed_confirm_above_usd` (typed confirmation phrase).

### Step B: Gate review sequence (strict order)
Every episode pauses in **Inbox** (`awaiting_approval`) in fixed order:

1. **`G1_SCRIPT` (Script round)** — Review generated Arabic/English narration and
   shot plan on **Review**.
   * **Narration edits** before S5: edit `text_final` in the RTL editor, inspect the
     impact preview (estimated TTS cost delta equals S5a's estimator), and save with
     optimistic concurrency (`expected_updated_at`). Bidi control characters
     (`U+202A..U+202E`, `U+2066..U+2069`, `U+200E/F`) are rejected.
2. **`G1_SCRIPT` (Metadata safety round)** — Approve title/description/safety tags.
   *(Never unlocks export; export always checks a `s12_render_qc`-backed `G3_FINAL_CUT` round.)*
3. **`G0_CHARACTERS`** *(only created if S8a generated sheets)* — Inspect character sheets.
4. **`G2_KEYFRAMES` (on `s9_animatic`)** — Watch the silent S9 animatic MP4 and inspect
   individual keyframes.
   * To re-roll specific shots: **Reject shots** (`shots 3,7`) or **Regenerate** only
     affected subjects after inspecting the estimated cost preview.
5. **`G3_FINAL_CUT` (on `s12_render_qc`, per deliverable/language)** —
   * Review the assembled MP4 render and the S12 QC checklist (`pts_regular`,
     `frame_count`, `duration`, `av_sync`, `blackdetect`, `freezedetect`, `loudness`).
   * In `final`, all 5 operator checklist items must be completed manually (`auto_fill`
     and incomplete checklists are refused).

> **Note:** Approving any gate when the worker is stopped still persists the decision
> and enqueues `advance_run`; the **Worker stopped** banner reminds you to start
> `studio worker` (or relaunch without `--no-worker`).

### Step C: Post-S5 narration edits
* Editing a narration line after `s5_tts` has run requires **re-pay confirmation**
  (and marks only the edited line + downstream audio/render stages for re-run on resume).

### Step D: Export, Publish, Retention, and GC
1. **Export** (free): on **Episodes → Export**, click **Export now** once `G3_FINAL_CUT`
   is approved for the current `render_sha256`. Outputs go to
   `exports/<series>/<episode>/<lang>/` (re-renders append `_r2`, `_r3`, … and preserve
   earlier directories).
   * Commercial-use override (when a model is unverified in `final`) requires a written
     reason (≥ 20 chars) and the typed phrase `override commercial use` (audited).
   * **Rebuild render** re-runs S11/S12 from CAS for free and requires a fresh `G3_FINAL_CUT` approval.
2. **Publish mark**: enter the external `http://` or `https://` URL (never fetched, ≤ 2048 chars,
   no whitespace), UTC timestamp, and typed confirmation. Non-final exports are refused
   unless explicitly overridden with a reason. Publishing **closes the episode to paid
   stages** (`EpisodeClosed`); free re-exports remain allowed.
3. **Retention Purge**: inspect **Purge plan** (classes, byte totals, rules, and
   protected assets), then confirm with the episode-ID prefix. Unpublished episodes
   are refused. If any file is locked by an open media player, close the player and re-run.
4. **System → Run GC**: removes expired CAS orphans (older than grace window), scratch
   files, and stale `.tmp-*` export directories. Refuses to run while a worker lock is
   held or any run is `running` / has `claimed` jobs.

---

## 3. Error → Action Table

| Error / Symptom | Meaning | Operator Action |
|---|---|---|
| `studio worker` exits with **code 3** (`Worker locked`) | Another worker already holds `data/worker.lock` for this `STUDIO_HOME`. | Stop the duplicate worker or inspect **System → Worker status** (`worker.json`). Do not delete `worker.lock` while the PID is alive. |
| `studio ui` refuses to start (`Pending migrations`) | SQLite schema is behind `src/studio/db/migrations/`. | Run `studio db migrate` (or `studio init`), then restart `studio ui`. |
| `studio ui` refuses `--host 0.0.0.0` | Non-loopback bind blocked without explicit opt-in. | Use default `127.0.0.1` + SSH tunnel if remote, or pass `--unauthenticated-ok-i-know` intentionally. |
| `BudgetExceeded` / run `halted_budget` | Episode or monthly cap reached before a provider call. | Inspect **Budget**, adjust cap in `configs/settings.yaml` if authorized, then run **Resume** (`studio resume <run_id>`). |
| `KillSwitchTripped` | Budget kill switch tripped for scope (`episode` / `month` / `global`). | Reset on **Budget** (requires typed phrase `reset <scope> <ref>`) or `studio budget reset`, then resume the run. |
| `AssetPurged` on cache hit | Stage needs an intermediate asset already deleted by retention purge. | Open **Pipeline** tab (or CLI): preview **Authorize repay**, type confirmation to grant one-shot authorization, then **Resume** (`studio resume <run_id> --allow-repay-purged --stage <stage> --yes`). |
| `CostChanged` / stale `confirm_token` | Underlying shot/line state changed after cost preview was generated. | Refresh the preview in the UI/CLI and re-confirm with the new quote and token. |
| `StaleSnapshot` / gate snapshot mismatch | Target assets or render SHA changed since the gate round was opened. | Refresh **Review** so the latest `snapshot_hash` loads, inspect the updated asset, and submit again. |
| `ConfirmationRequired` | Action cost exceeds threshold or is destructive (`purge`, `override`, `repay`). | Enter the exact required typed phrase shown in the confirmation panel. |
| `CommercialUseNotVerified` | `final` profile blocks models with `commercial_use_verified: false`. | Confirm/update `configs/model_registry.yaml`, or use the audited `override commercial use` flow (≥ 20-char reason) when authorized. |
| `EpisodeClosed` | Paid stage attempted on a `published` episode. | Expected safeguard. Free stages (e.g. `studio export`) still work; start a new episode/run for new paid generation. |
| `Oversize inline video` banner | Video exceeds `ui.inline_video_max_mb` (default 100 MB). | Play the file locally from the shown `STUDIO_HOME`-relative path (`studio media preview` or OS media player). |
| `Proposal is stale` on Series Bible | `base_bible_version` moved before proposal was accepted. | **Reject** the stale proposal and trigger a paid **Regenerate proposal** against the current bible version. |
| `Bidi control characters rejected` / `Optimistic conflict` | Narration edit contained forbidden bidi overrides or was modified concurrently. | Reload the narration line, remove invisible bidi/zero-width marks, and save again. |
| `pts_regular` failure on S12 QC | Segment timescales mismatched or non-monotonic packet PTS. | Rebuild render (`studio render rebuild <run_id>`); verify `assemble.video_track_timescale: 90000` in `configs/settings.yaml`. |
