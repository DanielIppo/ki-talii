import json
import re
import calendar
from dataclasses import dataclass, field
from datetime import datetime, date, time, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from kimai_client import KimaiClient
from merger import TimesheetBlock

ALLOWED_ACTIONS = {"update_time", "change_project_activity", "merge_blocks", "delete_block"}
ALLOWED_CONFIDENCE = {"alta", "media", "bassa"}


@dataclass
class AiSuggestion:
    suggestion_id: str
    action: str  # "update_time" | "change_project_activity" | "merge_blocks" | "delete_block"
    target_date: date
    target_block_ids: List[int]
    reason: str
    confidence: str = "media"
    proposed_start: Optional[datetime] = None
    proposed_end: Optional[datetime] = None
    proposed_project_id: Optional[int] = None
    proposed_activity_id: Optional[int] = None
    proposed_description: Optional[str] = None
    raw_before_summary: str = ""
    raw_after_summary: str = ""


@dataclass
class AiAnalysisResult:
    summary: str
    baseline_start: date
    baseline_end: date
    baseline_active_days: int
    baseline_total_hours: float
    period_total_hours: float
    suggestions: List[AiSuggestion] = field(default_factory=list)
    discarded_count: int = 0


def _format_minutes_human(minutes: float) -> str:
    total_m = max(0, int(round(minutes)))
    h, m = divmod(total_m, 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def _parse_hhmm(raw: Any) -> Optional[time]:
    if not isinstance(raw, str):
        return None
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", raw.strip())
    if not match:
        return None
    return time(int(match.group(1)), int(match.group(2)))


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Risposta vuota dal modello LLM.")
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        return json.loads(fenced.group(1))

    start_idx = text.find("{")
    end_idx = text.rfind("}")
    if start_idx != -1 and end_idx > start_idx:
        return json.loads(text[start_idx:end_idx + 1])

    raise ValueError("Impossibile estrarre un oggetto JSON valido dalla risposta dell'LLM.")


def _has_large_gap(active_dates: List[date], start_d: date, end_d: date, gap_days: int = 14) -> bool:
    if not active_dates:
        return True
    ordered = sorted(active_dates)
    if (ordered[0] - start_d).days >= gap_days:
        return True
    if (end_d - ordered[-1]).days >= gap_days:
        return True
    for a, b in zip(ordered, ordered[1:]):
        if (b - a).days >= gap_days:
            return True
    return False


def fetch_adaptive_kimai_baseline(
    kimai_client: KimaiClient,
    view_mode: str,
    period_start: date,
    target_active_days: int = 20,
    max_lookback_days: int = 90
) -> Tuple[date, date, List[Dict[str, Any]], List[date]]:
    """
    Recupera i timesheet storici da Kimai usati come baseline per il confronto.
    Se nel periodo di riferimento iniziale (mese precedente o ultimi 30 giorni) è presente
    un buco di almeno 14 giorni o pochi giorni attivi, estende automaticamente indietro
    la finestra di recupero fino a raccogliere giorni sufficienti (massimo max_lookback_days).
    """
    baseline_end = period_start - timedelta(days=1)
    if view_mode == "month":
        prev_month_last = period_start - timedelta(days=1)
        initial_start = prev_month_last.replace(day=1)
    else:
        initial_start = baseline_end - timedelta(days=29)

    earliest_allowed = baseline_end - timedelta(days=max_lookback_days - 1)
    current_start = max(initial_start, earliest_allowed)

    collected: List[Dict[str, Any]] = []
    seen_ids = set()

    def merge_items(items: List[Dict[str, Any]]):
        for item in items:
            item_id = item.get("id")
            if item_id is not None:
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
            collected.append(item)

    initial_items = kimai_client.get_timesheets(
        datetime.combine(current_start, time.min),
        datetime.combine(baseline_end, time.max)
    )
    merge_items(initial_items)

    def extract_active_dates() -> List[date]:
        days = set()
        for ex in collected:
            b_str = ex.get("begin")
            if not b_str:
                continue
            try:
                days.add(datetime.fromisoformat(b_str).astimezone().date())
            except Exception:
                continue
        return sorted(days)

    active_dates = extract_active_dates()

    # Estende indietro di blocchi da 14 giorni se ci sono buchi prolungati o pochi dati
    while (
        current_start > earliest_allowed
        and (len(active_dates) < target_active_days or _has_large_gap(active_dates, current_start, baseline_end, 14))
    ):
        chunk_end = current_start - timedelta(days=1)
        chunk_start = max(chunk_end - timedelta(days=13), earliest_allowed)
        more_items = kimai_client.get_timesheets(
            datetime.combine(chunk_start, time.min),
            datetime.combine(chunk_end, time.max)
        )
        merge_items(more_items)
        current_start = chunk_start
        active_dates = extract_active_dates()
        if chunk_start == earliest_allowed:
            break

    return current_start, baseline_end, collected, active_dates


class OllamaProvider:
    def __init__(self, base_url: str = "http://localhost:11434", model: str = "gemma4:e4b", num_ctx: int = 4096):
        self.base_url = (base_url or "http://localhost:11434").rstrip("/")
        self.model = (model or "gemma4:e4b").strip()
        self.num_ctx = max(1024, int(num_ctx or 4096))

    def list_models(self, timeout: int = 5) -> List[str]:
        resp = requests.get(f"{self.base_url}/api/tags", timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        return [m["name"] for m in data.get("models", []) if m.get("name")]

    def test_connection(self) -> Tuple[bool, str, List[str]]:
        try:
            models = self.list_models(timeout=5)
        except Exception as e:
            return False, f"Ollama non raggiungibile su {self.base_url}: {e}", []

        if self.model in models:
            return True, f"Connesso — modello '{self.model}' pronto.", models
        if any(m.startswith(f"{self.model}:") or self.model.startswith(f"{m}:") for m in models):
            return True, f"Connesso — trovato modello compatibile per '{self.model}'.", models
        return (
            False,
            f"Ollama attivo, ma modello '{self.model}' non scaricato. Esegui: ollama pull {self.model}",
            models
        )

    def chat_json(self, system_prompt: str, user_prompt: str, timeout: int = 180) -> Dict[str, Any]:
        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "options": {
                "num_ctx": self.num_ctx,
                "temperature": 0.2
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ]
        }
        resp = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        content = data.get("message", {}).get("content", "")
        return _extract_json_object(content)


def _build_baseline_stats(
    items: List[Dict[str, Any]],
    active_dates: List[date],
    projects_cache: Dict[int, Dict[str, str]],
    activities_cache: Dict[int, str]
) -> Tuple[Dict[str, Any], float]:
    total_seconds = 0.0
    by_project: Dict[int, Dict[str, Any]] = {}
    daily_totals: Dict[date, float] = {}
    start_hours: List[float] = []
    end_hours: List[float] = []

    for ex in items:
        b_str = ex.get("begin")
        e_str = ex.get("end")
        if not b_str or not e_str:
            continue
        try:
            b_dt = datetime.fromisoformat(b_str).astimezone()
            e_dt = datetime.fromisoformat(e_str).astimezone()
        except Exception:
            continue
        dur = max(0.0, (e_dt - b_dt).total_seconds())
        if dur <= 0:
            continue

        total_seconds += dur
        d = b_dt.date()
        daily_totals[d] = daily_totals.get(d, 0.0) + dur
        start_hours.append(b_dt.hour + b_dt.minute / 60.0)
        end_hours.append(e_dt.hour + e_dt.minute / 60.0)

        pid = ex.get("project")
        aid = ex.get("activity")
        if pid is None:
            continue
        p_info = projects_cache.get(pid, {})
        p_name = p_info.get("name") or f"Progetto #{pid}"
        entry = by_project.setdefault(pid, {
            "project_id": pid,
            "name": p_name,
            "total_minutes": 0.0,
            "count": 0,
            "activities": {}
        })
        entry["total_minutes"] += dur / 60.0
        entry["count"] += 1
        if aid is not None:
            a_name = activities_cache.get(aid, f"Attività #{aid}")
            entry["activities"][aid] = {
                "activity_id": aid,
                "name": a_name,
                "minutes": entry["activities"].get(aid, {}).get("minutes", 0.0) + dur / 60.0
            }

    num_days = max(1, len(active_dates))
    top_projects = sorted(by_project.values(), key=lambda x: x["total_minutes"], reverse=True)[:18]
    compact_projects = []
    for p in top_projects:
        top_acts = sorted(p["activities"].values(), key=lambda x: x["minutes"], reverse=True)[:4]
        compact_projects.append({
            "project_id": p["project_id"],
            "name": p["name"],
            "total_hours": round(p["total_minutes"] / 60.0, 2),
            "avg_minutes_per_block": round(p["total_minutes"] / max(1, p["count"]), 1),
            "blocks": p["count"],
            "top_activities": [
                {"activity_id": a["activity_id"], "name": a["name"], "hours": round(a["minutes"] / 60.0, 2)}
                for a in top_acts
            ]
        })

    avg_daily_hours = round((total_seconds / 3600.0) / num_days, 2) if active_dates else 0.0
    avg_start = round(sum(start_hours) / len(start_hours), 2) if start_hours else None
    avg_end = round(sum(end_hours) / len(end_hours), 2) if end_hours else None

    stats = {
        "active_days": len(active_dates),
        "total_hours": round(total_seconds / 3600.0, 2),
        "avg_daily_hours": avg_daily_hours,
        "avg_block_start_hour": avg_start,
        "avg_block_end_hour": avg_end,
        "projects": compact_projects
    }
    return stats, round(total_seconds / 3600.0, 2)


def _format_block_label(
    b: TimesheetBlock,
    projects_cache: Dict[int, Dict[str, str]],
    activities_cache: Dict[int, str]
) -> str:
    p_name = (projects_cache.get(b.project_id, {}) or {}).get("name") or b.rule_name
    a_name = activities_cache.get(b.activity_id, f"Attività #{b.activity_id}")
    span = f"{b.start.strftime('%H:%M')}-{b.end.strftime('%H:%M')}"
    dur = _format_minutes_human(b.total_span_seconds / 60.0)
    return f"{span} ({dur}) | {p_name} / {a_name}"


def _validate_suggestions(
    raw_suggestions: Any,
    block_registry: Dict[int, Tuple[date, TimesheetBlock]],
    projects_cache: Dict[int, Dict[str, str]],
    activities_cache: Dict[int, str],
    activities_raw_cache: List[Dict[str, Any]]
) -> Tuple[List[AiSuggestion], int]:
    if not isinstance(raw_suggestions, list):
        return [], 0

    valid_project_ids = set(projects_cache.keys()) | {
        b.project_id for _, b in block_registry.values() if b.project_id is not None
    }
    valid_activity_ids = set(activities_cache.keys()) | {
        b.activity_id for _, b in block_registry.values() if b.activity_id is not None
    }
    activity_project_map = {a["id"]: a.get("project") for a in activities_raw_cache if "id" in a}

    validated: List[AiSuggestion] = []
    discarded = 0

    for idx, item in enumerate(raw_suggestions, start=1):
        if not isinstance(item, dict):
            discarded += 1
            continue

        action = str(item.get("action") or "").strip().lower()
        if action not in ALLOWED_ACTIONS:
            discarded += 1
            continue

        raw_ids = item.get("target_block_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            discarded += 1
            continue

        try:
            target_ids = sorted({int(x) for x in raw_ids})
        except (TypeError, ValueError):
            discarded += 1
            continue

        if any(tid not in block_registry for tid in target_ids):
            discarded += 1
            continue

        dates_set = {block_registry[tid][0] for tid in target_ids}
        if len(dates_set) != 1:
            discarded += 1
            continue
        target_date = next(iter(dates_set))
        target_blocks = [block_registry[tid][1] for tid in target_ids]
        target_blocks.sort(key=lambda b: (b.start, b.end))

        reason = str(item.get("reason") or "").strip()
        if not reason:
            discarded += 1
            continue

        confidence = str(item.get("confidence") or "media").strip().lower()
        if confidence not in ALLOWED_CONFIDENCE:
            confidence = "media"

        s = AiSuggestion(
            suggestion_id=f"s_{idx}",
            action=action,
            target_date=target_date,
            target_block_ids=target_ids,
            reason=reason,
            confidence=confidence
        )

        if action == "delete_block":
            if len(target_ids) != 1:
                discarded += 1
                continue
            b = target_blocks[0]
            s.raw_before_summary = _format_block_label(b, projects_cache, activities_cache)
            s.raw_after_summary = "Elimina blocco"

        elif action == "update_time":
            if len(target_ids) != 1:
                discarded += 1
                continue
            b = target_blocks[0]
            t_start = _parse_hhmm(item.get("proposed_start"))
            t_end = _parse_hhmm(item.get("proposed_end"))
            if not t_start or not t_end:
                discarded += 1
                continue
            dt_start = datetime.combine(target_date, t_start).astimezone()
            dt_end = datetime.combine(target_date, t_end).astimezone()
            if dt_end <= dt_start:
                discarded += 1
                continue
            if dt_start == b.start.replace(second=0, microsecond=0) and dt_end == b.end.replace(second=0, microsecond=0):
                discarded += 1
                continue
            s.proposed_start = dt_start
            s.proposed_end = dt_end
            s.raw_before_summary = _format_block_label(b, projects_cache, activities_cache)
            new_dur = _format_minutes_human((dt_end - dt_start).total_seconds() / 60.0)
            p_name = (projects_cache.get(b.project_id, {}) or {}).get("name") or b.rule_name
            a_name = activities_cache.get(b.activity_id, f"Attività #{b.activity_id}")
            s.raw_after_summary = f"{dt_start.strftime('%H:%M')}-{dt_end.strftime('%H:%M')} ({new_dur}) | {p_name} / {a_name}"

        elif action == "change_project_activity":
            if len(target_ids) != 1:
                discarded += 1
                continue
            b = target_blocks[0]
            new_pid = item.get("proposed_project_id", b.project_id)
            new_aid = item.get("proposed_activity_id", b.activity_id)
            try:
                new_pid = int(new_pid) if new_pid is not None else None
                new_aid = int(new_aid) if new_aid is not None else None
            except (TypeError, ValueError):
                discarded += 1
                continue
            if new_pid not in valid_project_ids or new_aid not in valid_activity_ids:
                discarded += 1
                continue
            act_proj = activity_project_map.get(new_aid)
            if act_proj is not None and act_proj != new_pid:
                discarded += 1
                continue
            if new_pid == b.project_id and new_aid == b.activity_id:
                discarded += 1
                continue
            s.proposed_project_id = new_pid
            s.proposed_activity_id = new_aid
            s.raw_before_summary = _format_block_label(b, projects_cache, activities_cache)
            p_name = (projects_cache.get(new_pid, {}) or {}).get("name") or f"Progetto #{new_pid}"
            a_name = activities_cache.get(new_aid, f"Attività #{new_aid}")
            dur = _format_minutes_human(b.total_span_seconds / 60.0)
            s.raw_after_summary = f"{b.start.strftime('%H:%M')}-{b.end.strftime('%H:%M')} ({dur}) | {p_name} / {a_name}"

        elif action == "merge_blocks":
            if len(target_ids) < 2:
                discarded += 1
                continue
            first_b = target_blocks[0]
            dt_start = min(b.start for b in target_blocks)
            dt_end = max(b.end for b in target_blocks)
            if item.get("proposed_start") and item.get("proposed_end"):
                ts = _parse_hhmm(item.get("proposed_start"))
                te = _parse_hhmm(item.get("proposed_end"))
                if ts and te:
                    cand_s = datetime.combine(target_date, ts).astimezone()
                    cand_e = datetime.combine(target_date, te).astimezone()
                    if cand_e > cand_s:
                        dt_start, dt_end = cand_s, cand_e

            new_pid = item.get("proposed_project_id", first_b.project_id)
            new_aid = item.get("proposed_activity_id", first_b.activity_id)
            try:
                new_pid = int(new_pid) if new_pid is not None else first_b.project_id
                new_aid = int(new_aid) if new_aid is not None else first_b.activity_id
            except (TypeError, ValueError):
                discarded += 1
                continue
            if new_pid not in valid_project_ids or new_aid not in valid_activity_ids:
                discarded += 1
                continue

            s.proposed_start = dt_start
            s.proposed_end = dt_end
            s.proposed_project_id = new_pid
            s.proposed_activity_id = new_aid
            s.proposed_description = str(item.get("proposed_description") or "").strip() or None
            s.raw_before_summary = " + ".join(
                _format_block_label(b, projects_cache, activities_cache) for b in target_blocks
            )
            p_name = (projects_cache.get(new_pid, {}) or {}).get("name") or f"Progetto #{new_pid}"
            a_name = activities_cache.get(new_aid, f"Attività #{new_aid}")
            dur = _format_minutes_human((dt_end - dt_start).total_seconds() / 60.0)
            s.raw_after_summary = f"Unito: {dt_start.strftime('%H:%M')}-{dt_end.strftime('%H:%M')} ({dur}) | {p_name} / {a_name}"

        validated.append(s)

    return validated, discarded


def analyze_period_with_llm(
    provider: OllamaProvider,
    kimai_client: Optional[KimaiClient],
    view_mode: str,
    period_start: date,
    period_end: date,
    blocks_by_date: Dict[date, List[TimesheetBlock]],
    projects_cache: Dict[int, Dict[str, str]],
    activities_cache: Dict[int, str],
    activities_raw_cache: List[Dict[str, Any]],
    on_status: Optional[Callable[[str], None]] = None
) -> Tuple[AiAnalysisResult, Dict[int, Tuple[date, TimesheetBlock]]]:
    if on_status:
        on_status("Recupero storico timesheet da Kimai per il confronto trend...")

    baseline_items: List[Dict[str, Any]] = []
    baseline_active_dates: List[date] = []
    baseline_start = period_start - timedelta(days=30)
    baseline_end = period_start - timedelta(days=1)

    if kimai_client:
        baseline_start, baseline_end, baseline_items, baseline_active_dates = fetch_adaptive_kimai_baseline(
            kimai_client=kimai_client,
            view_mode=view_mode,
            period_start=period_start
        )

    baseline_stats, baseline_total_hours = _build_baseline_stats(
        baseline_items, baseline_active_dates, projects_cache, activities_cache
    )

    block_registry: Dict[int, Tuple[date, TimesheetBlock]] = {}
    compact_blocks = []
    next_id = 1
    period_total_seconds = 0.0

    for d in sorted(blocks_by_date.keys()):
        for b in sorted(blocks_by_date[d], key=lambda x: (x.start, x.end)):
            block_registry[next_id] = (d, b)
            period_total_seconds += b.total_span_seconds
            p_name = (projects_cache.get(b.project_id, {}) or {}).get("name") or b.rule_name
            a_name = activities_cache.get(b.activity_id, f"Attività #{b.activity_id}")
            compact_blocks.append({
                "block_id": next_id,
                "date": d.isoformat(),
                "start": b.start.strftime("%H:%M"),
                "end": b.end.strftime("%H:%M"),
                "span_min": round(b.total_span_seconds / 60.0, 1),
                "active_min": round(b.active_duration / 60.0, 1),
                "project_id": b.project_id,
                "project": p_name,
                "activity_id": b.activity_id,
                "activity": a_name,
                "manual": b.is_manual,
                "modified": b.is_modified,
                "hint": (b.custom_description or (b.sample_titles[0] if b.sample_titles else ""))[:80]
            })
            next_id += 1

    period_total_hours = round(period_total_seconds / 3600.0, 2)

    catalog_projects = [
        {"id": pid, "name": info.get("name", f"Progetto #{pid}")}
        for pid, info in sorted(projects_cache.items(), key=lambda x: x[1].get("name", "").lower())
    ][:40]
    catalog_activities = [
        {"id": a["id"], "name": a["name"], "project_id": a.get("project")}
        for a in activities_raw_cache
    ][:40]

    payload_context = {
        "period_mode": view_mode,
        "period_range": f"{period_start.isoformat()}..{period_end.isoformat()}",
        "period_total_hours": period_total_hours,
        "baseline_range": f"{baseline_start.isoformat()}..{baseline_end.isoformat()}",
        "baseline_stats": baseline_stats,
        "catalog_projects": catalog_projects,
        "catalog_activities": catalog_activities,
        "period_blocks": compact_blocks[:120]
    }

    system_prompt = (
        "Sei un assistente per la revisione dei timesheet di ki-talii. Rispondi SEMPRE in italiano con SOLO JSON valido.\n"
        "Analizza i blocchi del periodo confrontandoli con il trend storico (baseline_stats) recuperato da Kimai.\n"
        "Proponi SOLO correzioni realmente utili e prudenti (micro-blocchi spurii da eliminare, blocchi contigui dello "
        "stesso progetto da unire, piccoli aggiustamenti di orario o progetto/attività incoerenti rispetto al trend).\n"
        "VINCOLI RIGOROSI:\n"
        "- Azioni consentite SOLO: 'update_time', 'change_project_activity', 'merge_blocks', 'delete_block'.\n"
        "- NON proporre MAI 'add_block' o la creazione di nuovi blocchi da zero.\n"
        "- Usa SOLO 'block_id' presenti in 'period_blocks', e per 'merge_blocks' solo blocchi della stessa data.\n"
        "- Usa SOLO 'project_id' e 'activity_id' presenti nel catalogo.\n"
        "- Formato orari: 'HH:MM' con proposed_end > proposed_start.\n"
        "- Se non ci sono problemi evidenti, restituisci 'suggestions': [].\n"
        "Schema JSON richiesto:\n"
        "{\n"
        '  "summary": "Sintesi chiara in italiano del confronto col trend e delle anomalie trovate",\n'
        '  "suggestions": [\n'
        "    {\n"
        '      "action": "update_time | change_project_activity | merge_blocks | delete_block",\n'
        '      "target_block_ids": [1],\n'
        '      "proposed_start": "09:00",\n'
        '      "proposed_end": "10:30",\n'
        '      "proposed_project_id": 12,\n'
        '      "proposed_activity_id": 18,\n'
        '      "reason": "Spiegazione sintetica in italiano",\n'
        '      "confidence": "alta | media | bassa"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    user_prompt = "Dati da analizzare:\n" + json.dumps(payload_context, ensure_ascii=False)

    if on_status:
        on_status(f"Analisi in corso con {provider.model} (Ollama locale)...")

    raw_response = provider.chat_json(system_prompt, user_prompt)
    summary = str(raw_response.get("summary") or "Nessuna sintesi restituita dal modello.").strip()
    suggestions, discarded_count = _validate_suggestions(
        raw_response.get("suggestions"),
        block_registry,
        projects_cache,
        activities_cache,
        activities_raw_cache
    )

    result = AiAnalysisResult(
        summary=summary,
        baseline_start=baseline_start,
        baseline_end=baseline_end,
        baseline_active_days=len(baseline_active_dates),
        baseline_total_hours=baseline_total_hours,
        period_total_hours=period_total_hours,
        suggestions=suggestions,
        discarded_count=discarded_count
    )
    return result, block_registry
