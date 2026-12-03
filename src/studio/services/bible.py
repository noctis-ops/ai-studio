"""Series Bible viewing, structural diff, and proposal review services (§H, §M)."""

from __future__ import annotations

import json
from typing import Any

from studio.bible.apply import apply_proposal
from studio.bible.schema import validate_proposal
from studio.config.prompts import load_prompt
from studio.domain.series_bible import BibleContent
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    BibleVersionView,
    CostPreview,
    ProposalView,
    make_confirm_token,
)
from studio.services.errors import NotFound, PolicyRefused, StaleSnapshot
from studio.services.redact import redact_text


def list_series(svc: Services) -> list[dict[str, Any]]:
    """List known series with latest bible version metadata."""
    with svc.read.connect() as conn:
        rows = conn.execute(
            "SELECT s.id, s.name, s.slug, s.created_at, "
            "COALESCE((SELECT MAX(sb.version) FROM series_bible sb "
            "WHERE sb.series_id = s.id), 0) AS latest_version "
            "FROM series s ORDER BY s.created_at DESC, s.id"
        ).fetchall()
    return [
        {
            "id": str(r["id"]),
            "name": str(r["name"]),
            "slug": str(r["slug"]),
            "latest_version": int(r["latest_version"] or 0),
        }
        for r in rows
    ]


def versions(svc: Services, series_id: str) -> list[BibleVersionView]:
    """List all bible versions for a series, newest first."""
    with svc.read.connect() as conn:
        rows = conn.execute(
            "SELECT sb.series_id, sb.version, sb.content_sha256, sb.content_json, "
            "sb.created_by, sb.created_at, COALESCE(s.name, sb.series_id) AS series_name "
            "FROM series_bible sb LEFT JOIN series s ON s.id = sb.series_id "
            "WHERE sb.series_id = ? ORDER BY sb.version DESC",
            (series_id,),
        ).fetchall()
    out: list[BibleVersionView] = []
    for r in rows:
        content = json.loads(str(r["content_json"] or "{}"))
        title = str(content.get("title") or r["series_name"] or r["series_id"])
        out.append(
            BibleVersionView(
                series_id=str(r["series_id"]),
                version=int(r["version"]),
                sha256=str(r["content_sha256"]),
                title=title,
                created_by=str(r["created_by"]),
                created_at=str(r["created_at"]),
                content=content,
            )
        )
    return out


def bible_view(svc: Services, series_id: str, *, version: int | None = None) -> BibleVersionView:
    """Return one bible version (default latest) for a series."""
    with svc.read.connect() as conn:
        if version is not None:
            row = conn.execute(
                "SELECT sb.series_id, sb.version, sb.content_sha256, sb.content_json, "
                "sb.created_by, sb.created_at, COALESCE(s.name, sb.series_id) AS series_name "
                "FROM series_bible sb LEFT JOIN series s ON s.id = sb.series_id "
                "WHERE sb.series_id = ? AND sb.version = ?",
                (series_id, version),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT sb.series_id, sb.version, sb.content_sha256, sb.content_json, "
                "sb.created_by, sb.created_at, COALESCE(s.name, sb.series_id) AS series_name "
                "FROM series_bible sb LEFT JOIN series s ON s.id = sb.series_id "
                "WHERE sb.series_id = ? ORDER BY sb.version DESC LIMIT 1",
                (series_id,),
            ).fetchone()
    if row is None:
        raise NotFound(f"no series bible found for {series_id}")
    content = json.loads(str(row["content_json"] or "{}"))
    title = str(content.get("title") or row["series_name"] or row["series_id"])
    return BibleVersionView(
        series_id=str(row["series_id"]),
        version=int(row["version"]),
        sha256=str(row["content_sha256"]),
        title=title,
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
        content=content,
    )


def diff(svc: Services, series_id: str, v1: int, v2: int) -> dict[str, Any]:
    """Compute a structural diff between two bible versions."""
    left = bible_view(svc, series_id, version=v1)
    right = bible_view(svc, series_id, version=v2)
    lc = left.content
    rc = right.content

    l_chars = {str(c.get("name")): c for c in (lc.get("characters") or []) if isinstance(c, dict)}
    r_chars = {str(c.get("name")): c for c in (rc.get("characters") or []) if isinstance(c, dict)}
    added_chars = sorted(set(r_chars) - set(l_chars))
    removed_chars = sorted(set(l_chars) - set(r_chars))
    changed_chars = sorted(
        name
        for name in (set(l_chars) & set(r_chars))
        if l_chars[name] != r_chars[name]
    )

    return {
        "series_id": series_id,
        "v1": v1,
        "v2": v2,
        "added_characters": added_chars,
        "removed_characters": removed_chars,
        "changed_characters": changed_chars,
        "world_changed": (lc.get("world") or "") != (rc.get("world") or ""),
        "world_before": str(lc.get("world") or ""),
        "world_after": str(rc.get("world") or ""),
        "continuity_changed": (
            (lc.get("continuity_notes") or "") != (rc.get("continuity_notes") or "")
        ),
        "continuity_before": str(lc.get("continuity_notes") or ""),
        "continuity_after": str(rc.get("continuity_notes") or ""),
    }


def _extract_facts(
    payload: dict[str, Any], scene_texts: dict[str, str]
) -> tuple[dict[str, Any], ...]:
    facts: list[dict[str, Any]] = []
    for fact_type, items in payload.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            ev_list = []
            for ev in item.get("evidence") or []:
                if isinstance(ev, dict):
                    sid = str(ev.get("scene_id") or "")
                    ev_list.append(
                        {
                            "scene_id": sid,
                            "quote": str(ev.get("quote") or ""),
                            "scene_text": scene_texts.get(sid, ""),
                        }
                    )
            facts.append(
                {
                    "type": str(fact_type),
                    "item": item,
                    "evidence": ev_list,
                }
            )
    return tuple(facts)


_CUR_VER_SQL = (
    "COALESCE((SELECT MAX(version) FROM series_bible sb "
    "WHERE sb.series_id = bp.series_id), 0) AS cur_ver "
)


def proposals(
    svc: Services,
    *,
    episode_id: str | None = None,
    status: str | None = None,
) -> list[ProposalView]:
    with svc.read.connect() as conn:
        base_sql = (
            "SELECT bp.id, bp.series_id, bp.episode_id, bp.base_bible_version, "
            "bp.status, bp.proposal_json, bp.created_at, "
            + _CUR_VER_SQL
            + "FROM bible_proposals bp "
        )
        if episode_id is not None and status is not None:
            rows = conn.execute(
                base_sql
                + "WHERE bp.episode_id = ? AND bp.status = ? "
                "ORDER BY bp.created_at DESC, bp.rowid DESC",
                (episode_id, status),
            ).fetchall()
        elif episode_id is not None:
            rows = conn.execute(
                base_sql + "WHERE bp.episode_id = ? ORDER BY bp.created_at DESC, bp.rowid DESC",
                (episode_id,),
            ).fetchall()
        elif status is not None:
            rows = conn.execute(
                base_sql + "WHERE bp.status = ? ORDER BY bp.created_at DESC, bp.rowid DESC",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                base_sql + "ORDER BY bp.created_at DESC, bp.rowid DESC"
            ).fetchall()

    out: list[ProposalView] = []
    for r in rows:
        payload = json.loads(str(r["proposal_json"] or "{}"))
        cur_ver = int(r["cur_ver"] or 0)
        base_ver = int(r["base_bible_version"])
        row_status = str(r["status"])
        is_stale = row_status == "stale" or (row_status == "pending" and cur_ver != base_ver)
        out.append(
            ProposalView(
                id=str(r["id"]),
                series_id=str(r["series_id"]),
                episode_id=str(r["episode_id"]),
                base_bible_version=base_ver,
                current_bible_version=cur_ver,
                status="stale" if is_stale and row_status == "pending" else row_status,
                stale=is_stale,
                facts=_extract_facts(payload, {}),
                created_at=str(r["created_at"]),
            )
        )
    return out


def proposal(svc: Services, proposal_id: str) -> ProposalView:
    """Return one proposal with evidence scene_ids resolved to scene text (§M)."""
    with svc.read.connect() as conn:
        row = conn.execute(
            "SELECT bp.id, bp.series_id, bp.episode_id, bp.base_bible_version, "
            "bp.status, bp.proposal_json, bp.created_at, "
            + _CUR_VER_SQL
            + "FROM bible_proposals bp WHERE bp.id = ?",
            (proposal_id,),
        ).fetchone()
        if row is None:
            raise NotFound(f"unknown proposal {proposal_id}")
        scene_rows = conn.execute(
            """
            SELECT sc.id, sc.scene_no, sc.shot_from, sc.shot_to, sc.music_mood
            FROM scenes sc
            JOIN tracks t ON t.id = sc.track_id
            WHERE t.episode_id = ?
            ORDER BY sc.scene_no
            """,
            (row["episode_id"],),
        ).fetchall()
        shot_rows = conn.execute(
            """
            SELECT sh.id, sh.shot_no, sh.prompt
            FROM shots sh
            JOIN tracks t ON t.id = sh.track_id
            WHERE t.episode_id = ?
            ORDER BY sh.shot_no
            """,
            (row["episode_id"],),
        ).fetchall()
    shot_map = {int(sh["shot_no"]): str(sh["prompt"]) for sh in shot_rows}
    scene_texts: dict[str, str] = {}
    for s in scene_rows:
        s_from = int(s["shot_from"])
        s_to = int(s["shot_to"])
        snippets = [
            f"Shot {n}: {shot_map[n]}" for n in range(s_from, s_to + 1) if n in shot_map
        ]
        scene_texts[str(s["id"])] = (
            f"Scene {s['scene_no']} (shots {s_from}..{s_to}, mood={s['music_mood']}):\n"
            + "\n".join(snippets)
        )
    for sh in shot_rows:
        scene_texts[str(sh["id"])] = f"Shot {sh['shot_no']}: {sh['prompt']}"
    payload = json.loads(str(row["proposal_json"] or "{}"))
    cur_ver = int(row["cur_ver"] or 0)
    base_ver = int(row["base_bible_version"])
    row_status = str(row["status"])
    is_stale = row_status == "stale" or (row_status == "pending" and cur_ver != base_ver)
    return ProposalView(
        id=str(row["id"]),
        series_id=str(row["series_id"]),
        episode_id=str(row["episode_id"]),
        base_bible_version=base_ver,
        current_bible_version=cur_ver,
        status="stale" if is_stale and row_status == "pending" else row_status,
        stale=is_stale,
        facts=_extract_facts(payload, scene_texts),
        created_at=str(row["created_at"]),
    )


def accept(
    svc: Services,
    ctx: ActionContext,
    *,
    proposal_id: str,
    note: str = "",
) -> ActionResult:
    """Apply a pending bible proposal as a new bible version; refuses stale base."""
    row = svc.write.repos.proposals.get(proposal_id)
    if row is None:
        raise NotFound(f"unknown proposal {proposal_id}")
    if row.status != "pending":
        raise PolicyRefused(f"proposal {proposal_id} is {row.status!r}, expected 'pending'")

    latest = svc.write.repos.bible.latest(row.series_id)
    if latest is None:
        raise NotFound(f"series {row.series_id} has no bible")
    if latest.version != row.base_bible_version:
        svc.write.repos.proposals.decide(proposal_id, status="stale")
        svc.write.repos.audit.append(
            actor=ctx.actor,
            entity=f"bible_proposal:{proposal_id}",
            event="bible_proposal_stale",
            payload={
                "proposal_id": proposal_id,
                "base_bible_version": row.base_bible_version,
                "current_bible_version": latest.version,
            },
        )
        raise StaleSnapshot(
            f"proposal {proposal_id} is stale: based on bible v{row.base_bible_version}, "
            f"but current is v{latest.version}",
            remediation="Regenerate the proposal against the current Series Bible version.",
        )

    def _run() -> dict[str, Any]:
        payload = json.loads(row.proposal_json)
        content = BibleContent.model_validate_json(latest.content_json)
        known_ids: set[str] = set()
        for track in svc.write.repos.content.list_tracks(row.episode_id):
            known_ids.update(s.id for s in svc.write.repos.content.list_scenes(track.id))
            known_ids.update(sh.id for sh in svc.write.repos.content.shots_for_track(track.id))
        update = validate_proposal(
            payload,
            known_ids=known_ids,
            character_names=[c.name for c in content.characters],
            max_facts=int(svc.settings.bible.proposals.max_facts),
        )
        next_content = apply_proposal(content, update)
        actor_label = f"{ctx.actor}:{note[:80]}" if note else ctx.actor
        created_row, created = svc.write.repos.bible.create_version(
            latest.series_id, next_content, created_by=actor_label
        )
        svc.write.repos.proposals.decide(proposal_id, status="accepted")
        svc.write.repos.audit.append(
            actor=actor_label,
            entity=f"bible_proposal:{proposal_id}",
            event="bible_proposal_accepted",
            payload={
                "proposal_id": proposal_id,
                "series_id": latest.series_id,
                "version": created_row.version,
                "created": created,
                "note": note,
            },
        )
        return {
            "proposal_id": proposal_id,
            "series_id": latest.series_id,
            "version": created_row.version,
            "created": created,
        }

    return execute_action(
        svc,
        ctx=ctx,
        action="bible_proposal_accept",
        subject_kind="bible_proposal",
        subject_id=proposal_id,
        naturally_idempotent_free=True,
        payload={"proposal_id": proposal_id, "note": note},
        fn=_run,
    )


def reject(
    svc: Services,
    ctx: ActionContext,
    *,
    proposal_id: str,
    reason: str = "",
) -> ActionResult:
    row = svc.write.repos.proposals.get(proposal_id)
    if row is None:
        raise NotFound(f"unknown proposal {proposal_id}")
    if row.status != "pending":
        raise PolicyRefused(f"proposal {proposal_id} is {row.status!r}, expected 'pending'")

    def _run() -> dict[str, Any]:
        svc.write.repos.proposals.decide(proposal_id, status="rejected")
        svc.write.repos.audit.append(
            actor=ctx.actor,
            entity=f"bible_proposal:{proposal_id}",
            event="bible_proposal_rejected",
            payload={"proposal_id": proposal_id, "reason": redact_text(reason, home=svc.home)},
        )
        return {"proposal_id": proposal_id, "status": "rejected"}

    return execute_action(
        svc,
        ctx=ctx,
        action="bible_proposal_reject",
        subject_kind="bible_proposal",
        subject_id=proposal_id,
        naturally_idempotent_free=True,
        payload={"proposal_id": proposal_id, "reason": reason},
        fn=_run,
    )


def propose_preview(svc: Services, *, episode_id: str) -> CostPreview:
    """Zero-side-effect cost preview for proposing a bible update (T-SVC-02)."""
    episode = svc.write.repos.content.get_episode(episode_id)
    if episode is None:
        raise NotFound(f"unknown episode {episode_id}")
    runs = [r for r in svc.write.repos.pipeline.list_runs() if r.episode_id == episode_id]
    profile_name = runs[-1].profile if runs else "draft"
    role = str(svc.settings.bible.proposals.model_role)
    resolved = svc.config.registry.resolve_profile(profile_name)
    model_key = resolved.model_keys.get(role) or "llm.creative"
    entry = svc.config.registry.models.get(model_key)

    from studio.config.registry import Per1mTokens

    prompt_text, _ = load_prompt("bible_update", home=svc.home)
    tracks = svc.write.repos.content.list_tracks(episode_id)
    shot_chars = sum(
        len(sh.prompt)
        for tr in tracks
        for sh in svc.write.repos.content.shots_for_track(tr.id)
    )
    est_in_tokens = int(
        (len(prompt_text) + shot_chars + 4000)
        * float(svc.settings.pricing.llm_tokens_per_char_worst_case)
    )
    est_out_tokens = 2000
    est_musd = 0
    if entry is not None and not entry.simulated and isinstance(entry.pricing, Per1mTokens):
        in_cost = (est_in_tokens / 1_000_000) * float(entry.pricing.in_usd)
        out_cost = (est_out_tokens / 1_000_000) * float(entry.pricing.out_usd)
        est_musd = round((in_cost + out_cost) * 1_000_000)

    threshold = round(float(svc.settings.ui.typed_confirm_above_usd) * 1_000_000)
    needs_typed = est_musd > threshold
    phrase = f"propose {episode_id}" if needs_typed else None
    latest = svc.write.repos.bible.latest(episode.series_id)
    snap = str(latest.version if latest else 0)
    token = make_confirm_token(
        action="bible_propose",
        subject_kind="episode",
        subject_id=episode_id,
        estimate_musd=est_musd,
        snapshot_hash=snap,
    )
    return CostPreview(
        action="bible_propose",
        subject_kind="episode",
        subject_id=episode_id,
        estimate_musd=est_musd,
        confirm_token=token,
        requires_typed_confirm=needs_typed,
        typed_phrase=phrase,
        snapshot_hash=snap,
        buckets={"llm": est_musd},
        details={"model_key": model_key, "base_bible_version": latest.version if latest else 0},
    )


def propose(
    svc: Services,
    ctx: ActionContext,
    *,
    episode_id: str,
    preview: CostPreview | None = None,
    regenerate: bool = True,
) -> ActionResult:
    """Enqueue a paid bible proposal regeneration on the worker (T-SVC-02)."""
    active_preview = preview or propose_preview(svc, episode_id=episode_id)
    runs = [r for r in svc.write.repos.pipeline.list_runs() if r.episode_id == episode_id]
    if not runs:
        raise PolicyRefused(f"episode {episode_id} has no run; create a run first")
    run_id = runs[-1].id

    def _run() -> dict[str, Any]:
        s14_rows = svc.write.repos.pipeline.list_stage_runs(
            run_id, stage="s14_bible_proposals"
        )
        if s14_rows:
            last = s14_rows[-1]
            if last.status in ("succeeded", "failed"):
                svc.write.repos.pipeline.set_stage_run(
                    last.id, status="pending", clear_input_hash=True
                )
        svc.write.repos.jobs.enqueue(
            kind="advance_run",
            payload={"run_id": run_id, "regenerate_bible_proposal": regenerate},
            dedupe_key=f"advance:{run_id}",
        )
        return {"episode_id": episode_id, "run_id": run_id, "enqueued": True}

    return execute_action(
        svc,
        ctx=ctx,
        action="bible_propose",
        subject_kind="episode",
        subject_id=episode_id,
        preview=active_preview,
        paid=True,
        payload={"episode_id": episode_id, "run_id": run_id, "regenerate": regenerate},
        fn=_run,
    )
