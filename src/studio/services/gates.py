"""Gate listing, review payloads, preview, approve, and reject services (§H, §J, T-UIG-01..05)."""

from __future__ import annotations

import json
from typing import Any

from studio.domain.enums import GateKind, Profile
from studio.domain.errors import StudioError
from studio.pipeline.checklist import normalize_checklist
from studio.pipeline.dag import Dag
from studio.pipeline.engine import Engine
from studio.pipeline.gates import GateService, ShotRejection
from studio.pipeline.panel import gate_panel, keyframe_reject_cost
from studio.pipeline.specs import production_specs
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    CostPreview,
    GatePanelView,
    GateView,
    make_confirm_token,
)
from studio.services.errors import NotFound, PolicyRefused, StaleSnapshot, map_domain_error

_STAGE_LABELS: dict[str, str] = {
    "demo_script": "Script",
    "shot_plan": "Script",
    "metadata_safety": "Metadata & safety",
    "s8a_character_sheets": "Character sheets",
    "s9_animatic": "Animatic",
    "s12_render_qc": "Final render",
}

_TEXT_STAGES = frozenset({"bible_upsert", "narration_script", "shot_plan", "metadata_safety"})


def stage_label_for(stage: str) -> str:
    return _STAGE_LABELS.get(stage, stage)


def _dag_for_run(svc: Services, run_id: str) -> Dag:
    with svc.read.connect() as conn:
        s4p = conn.execute(
            "SELECT 1 FROM stage_runs WHERE run_id = ? AND stage = 's4p_media_preflight' LIMIT 1",
            (run_id,),
        ).fetchone()
        s14 = conn.execute(
            "SELECT 1 FROM stage_runs WHERE run_id = ? AND stage = 's14_bible_proposals' LIMIT 1",
            (run_id,),
        ).fetchone()
    if s4p is None and s14 is None:
        from studio.demo.stages import demo_specs

        return Dag(demo_specs())
    return Dag(production_specs())


def _panel_to_view(raw: dict[str, Any] | None) -> GatePanelView | None:
    if not raw:
        return None
    spend = raw.get("spend") or {}
    caps = raw.get("caps") or {}
    ep_cap = caps.get("episode") or {}
    m_cap = caps.get("month") or {}
    proj = raw.get("clip_projection") or {}
    est_musd = int(proj.get("with_retries_musd") or proj.get("first_pass_musd") or 0)
    by_cap = spend.get("by_capability") or {}
    return GatePanelView(
        spent_musd=int(spend.get("total_musd") or 0),
        reserved_musd=int(ep_cap.get("held_musd") or 0),
        estimate_musd=est_musd,
        estimate_by_bucket={str(k): int(v) for k, v in by_cap.items()},
        episode_cap_musd=int(ep_cap["cap_musd"]) if ep_cap.get("cap_musd") is not None else None,
        episode_remaining_musd=(
            int(ep_cap["remaining_musd"]) if ep_cap.get("remaining_musd") is not None else None
        ),
        month_cap_musd=int(m_cap["cap_musd"]) if m_cap.get("cap_musd") is not None else None,
        month_remaining_musd=(
            int(m_cap["remaining_musd"]) if m_cap.get("remaining_musd") is not None else None
        ),
        verdict=str(raw.get("verdict") or "unknown"),
        raw=raw,
    )


def _live_panel_dict(svc: Services, gate_id: str, run_id: str) -> dict[str, Any]:
    dag = _dag_for_run(svc, run_id)
    engine = Engine(
        db=svc.write.db,
        repos=svc.write.repos,
        dag=dag,
        clock=svc.clock,
        config=svc.config,
        ids=svc.ids,
        llm_subset_only=False,
    )
    return gate_panel(engine.context_for(run_id), gate_id)


def list_gates(
    svc: Services,
    *,
    status: str | None = "pending",
    run_id: str | None = None,
    ascending: bool = False,
) -> list[GateView]:
    with svc.read.connect() as conn:
        sql = (
            "SELECT g.*, pr.episode_id FROM approval_gates g "
            "JOIN pipeline_runs pr ON pr.id = g.run_id "
        )
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("g.status = ?")
            params.append(status)
        if run_id is not None:
            clauses.append("g.run_id = ?")
            params.append(run_id)
        if clauses:
            sql += "WHERE " + " AND ".join(clauses) + " "
        sql += (
            "ORDER BY g.created_at, g.id"
            if ascending
            else "ORDER BY g.created_at DESC, g.rowid DESC"
        )
        rows = conn.execute(sql, params).fetchall()

    out: list[GateView] = []
    for r in rows:
        presented = json.loads(str(r["presented_json"])) if r["presented_json"] else None
        out.append(
            GateView(
                id=str(r["id"]),
                run_id=str(r["run_id"]),
                episode_id=str(r["episode_id"] or ""),
                gate=str(r["gate"]),
                stage_label=f"{stage_label_for(str(r['stage']))} · round {int(r['round'])}",
                round=int(r["round"]),
                status=str(r["status"]),
                snapshot_hash=str(r["snapshot_hash"]),
                created_at=str(r["created_at"]),
                decided_at=str(r["decided_at"]) if r["decided_at"] else None,
                decided_by=None,
                note=str(r["note"]) if r["note"] else None,
                presented_panel=_panel_to_view(presented),
                live_panel=None,
                payload={"stage": str(r["stage"])},
            )
        )
    return out


def gate_history(svc: Services, *, run_id: str) -> list[GateView]:
    return list_gates(svc, status=None, run_id=run_id)


def _gate_payload(svc: Services, gate_row: Any, episode_id: str) -> dict[str, Any]:
    stage = str(gate_row["stage"])
    gate = str(gate_row["gate"])
    with svc.read.connect() as conn:
        scenes = [
            dict(r)
            for r in conn.execute(
                "SELECT sc.id, sc.track_id, sc.scene_no, sc.shot_from, sc.shot_to, "
                "sc.music_mood, sc.intensity "
                "FROM scenes sc JOIN tracks t ON t.id = sc.track_id "
                "WHERE t.episode_id = ? ORDER BY sc.scene_no",
                (episode_id,),
            ).fetchall()
        ]
        deliverables = [
            dict(r)
            for r in conn.execute(
                "SELECT d.id, d.track_id, d.language, d.channel_id, "
                "d.metadata_json, d.safety_status "
                "FROM deliverables d JOIN tracks t ON t.id = d.track_id "
                "WHERE t.episode_id = ? ORDER BY d.language",
                (episode_id,),
            ).fetchall()
        ]
        sheets = [
            dict(r)
            for r in conn.execute(
                "SELECT cs.* FROM character_sheets cs "
                "JOIN characters c ON c.id = cs.character_id "
                "WHERE c.series_id = (SELECT series_id FROM episodes WHERE id = ?) "
                "ORDER BY cs.created_at",
                (episode_id,),
            ).fetchall()
        ]
    return {
        "stage": stage,
        "gate": gate,
        "scenes": scenes,
        "deliverables": deliverables,
        "sheets": sheets,
    }


def get_gate(svc: Services, gate_id: str) -> GateView:
    with svc.read.connect() as conn:
        r = conn.execute(
            "SELECT g.*, pr.episode_id FROM approval_gates g "
            "JOIN pipeline_runs pr ON pr.id = g.run_id WHERE g.id = ?",
            (gate_id,),
        ).fetchone()
    if r is None:
        raise NotFound(f"unknown gate {gate_id}")
    presented_raw = json.loads(str(r["presented_json"])) if r["presented_json"] else None
    live_raw = _live_panel_dict(svc, gate_id, str(r["run_id"]))
    presented_view = _panel_to_view(presented_raw)
    live_view = _panel_to_view(live_raw)

    drift: list[str] = []
    if presented_view is not None and live_view is not None:
        for attr in ("spent_musd", "estimate_musd", "episode_remaining_musd", "verdict"):
            if getattr(presented_view, attr) != getattr(live_view, attr):
                drift.append(attr)

    ep_id = str(r["episode_id"] or "")
    return GateView(
        id=str(r["id"]),
        run_id=str(r["run_id"]),
        episode_id=ep_id,
        gate=str(r["gate"]),
        stage_label=f"{stage_label_for(str(r['stage']))} · round {int(r['round'])}",
        round=int(r["round"]),
        status=str(r["status"]),
        snapshot_hash=str(r["snapshot_hash"]),
        created_at=str(r["created_at"]),
        decided_at=str(r["decided_at"]) if r["decided_at"] else None,
        decided_by=None,
        note=str(r["note"]) if r["note"] else None,
        presented_panel=presented_view,
        live_panel=live_view,
        drift_fields=tuple(drift),
        payload=_gate_payload(svc, r, ep_id),
    )


def decision_preview(
    svc: Services,
    *,
    gate_id: str,
    decision: str = "approve",
    shot_ids: list[str] | None = None,
    all_shots: bool = False,
) -> CostPreview:
    """Preview expected spend released on approve or re-paid on reject (§H, T-UIG-03)."""
    gate = svc.write.repos.gates.get(gate_id)
    if gate is None:
        raise NotFound(f"unknown gate {gate_id}")
    run = svc.write.repos.pipeline.get_run(gate.run_id)
    if run is None:
        raise NotFound(f"unknown run {gate.run_id}")

    est_musd = 0
    buckets: dict[str, int] = {}
    details: dict[str, Any] = {"gate": gate.gate, "stage": gate.stage, "decision": decision}
    verdict = "ok"

    if decision == "reject" and (shot_ids or all_shots):
        dag = _dag_for_run(svc, gate.run_id)
        engine = Engine(
            db=svc.write.db,
            repos=svc.write.repos,
            dag=dag,
            clock=svc.clock,
            config=svc.config,
            ids=svc.ids,
            llm_subset_only=False,
        )
        ctx = engine.context_for(gate.run_id)
        if all_shots and run.episode_id:
            tracks = svc.write.repos.content.list_tracks(run.episode_id)
            targets = [s.id for t in tracks for s in svc.write.repos.content.shots_for_track(t.id)]
        else:
            targets = list(shot_ids or [])
        cost = keyframe_reject_cost(ctx, targets)
        est_musd = int(cost.get("with_retries_musd") or cost.get("first_pass_musd") or 0)
        buckets = {"keyframes": est_musd}
        details["shots"] = cost.get("shots") or []
        details["first_pass_musd"] = int(cost.get("first_pass_musd") or 0)
    elif decision == "approve":
        live = _live_panel_dict(svc, gate_id, gate.run_id)
        verdict = str(live.get("verdict") or "ok")
        if gate.gate == GateKind.G2_KEYFRAMES.value:
            proj = live.get("clip_projection") or {}
            est_musd = int(proj.get("with_retries_musd") or proj.get("first_pass_musd") or 0)
            buckets = {"video": est_musd}
        else:
            est_musd = 0

    threshold = round(float(svc.settings.ui.typed_confirm_above_usd) * 1_000_000)
    needs_typed = est_musd > threshold
    phrase = f"{decision} {gate_id}" if needs_typed else None
    snap = gate.snapshot_hash or ""
    token = make_confirm_token(
        action=f"gate_{decision}",
        subject_kind="gate",
        subject_id=gate_id,
        estimate_musd=est_musd,
        snapshot_hash=snap,
    )
    return CostPreview(
        action=f"gate_{decision}",
        subject_kind="gate",
        subject_id=gate_id,
        estimate_musd=est_musd,
        confirm_token=token,
        requires_typed_confirm=needs_typed,
        typed_phrase=phrase,
        snapshot_hash=snap,
        buckets=buckets,
        details=details,
        verdict=verdict,
    )


def approve_gate(
    svc: Services,
    ctx: ActionContext,
    *,
    gate_id: str,
    snapshot_hash_shown: str | None = None,
    note: str | None = None,
    checklist: dict[str, object] | None = None,
    ack_over_cap: bool = False,
    preview: CostPreview | None = None,
) -> ActionResult:
    """Approve a pending gate after checking snapshot freshness and G3 checklist."""
    gate = svc.write.repos.gates.get(gate_id)
    if gate is None:
        raise NotFound(f"unknown gate {gate_id}")
    if gate.status != "pending":
        raise PolicyRefused(f"gate {gate_id} is {gate.status!r}, expected 'pending'")
    cur_snap = gate.snapshot_hash or ""
    if snapshot_hash_shown is not None and snapshot_hash_shown != cur_snap:
        raise StaleSnapshot(
            f"gate {gate_id} snapshot changed (shown {snapshot_hash_shown[:12]}, "
            f"current {cur_snap[:12]})",
            remediation="Refresh the gate review page so you inspect the latest snapshot.",
        )

    run = svc.write.repos.pipeline.get_run(gate.run_id)
    profile = run.profile if run is not None else Profile.FINAL.value

    if gate.gate == GateKind.G3_FINAL_CUT.value:
        if gate.stage != "s12_render_qc":
            raise PolicyRefused(
                f"gate {gate_id} has kind G3_FINAL_CUT on non-render stage {gate.stage!r}; "
                "cannot unlock export",
                remediation="Only s12_render_qc G3 rounds authorize export.",
            )
        try:
            normalize_checklist(checklist, profile=profile, auto=False)
        except StudioError as exc:
            raise map_domain_error(exc) from exc

    active_preview = preview
    if (
        active_preview is not None
        and active_preview.verdict == "over_remaining_cap"
        and not ack_over_cap
    ):
        raise PolicyRefused(
            "gate projection is over remaining budget cap; explicit acknowledgment required",
            remediation=(
                "Acknowledge the over-cap warning or raise the budget cap before approving."
            ),
        )

    def _run() -> dict[str, Any]:
        dag = _dag_for_run(svc, gate.run_id)
        service = GateService(svc.write.db, svc.write.repos, svc.clock, dag, svc.ids)
        try:
            decided = service.approve(gate_id, note, checklist=checklist)
        except StudioError as exc:
            raise map_domain_error(exc) from exc
        return {
            "gate_id": decided.id,
            "run_id": decided.run_id,
            "stage": decided.stage,
            "gate": decided.gate,
            "status": decided.status,
            "is_text_gate": decided.stage in _TEXT_STAGES,
        }

    return execute_action(
        svc,
        ctx=ctx,
        action="gate_approve",
        subject_kind="gate",
        subject_id=gate_id,
        preview=active_preview,
        paid=bool(active_preview and active_preview.estimate_musd > 0),
        naturally_idempotent_free=not bool(active_preview and active_preview.estimate_musd > 0),
        payload={"gate_id": gate_id, "snapshot_hash": gate.snapshot_hash, "note": note},
        fn=_run,
    )


def reject_gate(
    svc: Services,
    ctx: ActionContext,
    *,
    gate_id: str,
    snapshot_hash_shown: str | None = None,
    note: str | None = None,
    shot_ids: list[str] | None = None,
    sheet_ids: list[str] | None = None,
    edited_prompt: str | None = None,
    deliverable_id: str | None = None,
    preview: CostPreview | None = None,
) -> ActionResult:
    """Reject items at a pending gate with stale-snapshot binding (T-ACT-04, T-UIG-03)."""
    gate = svc.write.repos.gates.get(gate_id)
    if gate is None:
        raise NotFound(f"unknown gate {gate_id}")
    if gate.status != "pending":
        raise PolicyRefused(f"gate {gate_id} is {gate.status!r}, expected 'pending'")
    cur_snap = gate.snapshot_hash or ""
    if snapshot_hash_shown is not None and snapshot_hash_shown != cur_snap:
        raise StaleSnapshot(
            f"gate {gate_id} snapshot changed (shown {snapshot_hash_shown[:12]}, "
            f"current {cur_snap[:12]})",
            remediation="Refresh the gate review page before rejecting.",
        )

    rejections = [
        ShotRejection(shot_id=sid, edited_prompt=edited_prompt)
        for sid in [*(shot_ids or []), *(sheet_ids or [])]
    ]
    if not rejections and deliverable_id is None:
        raise PolicyRefused("reject_gate requires shot_ids, sheet_ids, or deliverable_id")
    if deliverable_id is not None:
        if gate.gate != GateKind.G3_FINAL_CUT.value:
            raise PolicyRefused("deliverable rejection only applies to G3_FINAL_CUT")
        if not (note or "").strip():
            raise PolicyRefused("G3 render rejection requires a non-empty reason")

    def _run() -> dict[str, Any]:
        dag = _dag_for_run(svc, gate.run_id)
        service = GateService(svc.write.db, svc.write.repos, svc.clock, dag, svc.ids)
        try:
            decided = service.request_changes(
                gate_id, note, rejections, deliverable_id=deliverable_id
            )
        except StudioError as exc:
            raise map_domain_error(exc) from exc
        return {
            "gate_id": decided.id,
            "run_id": decided.run_id,
            "stage": decided.stage,
            "status": decided.status,
            "is_text_gate": decided.stage in _TEXT_STAGES,
        }

    is_paid = bool(rejections) and deliverable_id is None
    active_preview = preview
    if is_paid and active_preview is None:
        active_preview = decision_preview(
            svc,
            gate_id=gate_id,
            decision="reject",
            shot_ids=shot_ids,
        )
    return execute_action(
        svc,
        ctx=ctx,
        action="gate_reject",
        subject_kind="gate",
        subject_id=gate_id,
        preview=active_preview,
        paid=is_paid,
        naturally_idempotent_free=not is_paid,
        payload={
            "gate_id": gate_id,
            "snapshot_hash": gate.snapshot_hash,
            "note": note,
            "shot_ids": list(shot_ids or []),
            "sheet_ids": list(sheet_ids or []),
            "deliverable_id": deliverable_id,
        },
        fn=_run,
    )
