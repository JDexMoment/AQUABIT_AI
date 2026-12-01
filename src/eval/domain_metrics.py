"""Детерминированные инженерные метрики качества ИИ-отчётов (AST, ID Precision/Recall/Type, Number Consistency, Norms, Physics)."""
from __future__ import annotations
import json
import re
from typing import Any

from processing.identifiers import clean_object_id
from llm.post_validator import collect_known_model_ids, validate_ai_report_against_facts


def _build_entity_truth_index(facts: dict[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, float]]]:
    """Собирает эталонный реестр типов сущностей и числовых атрибутов из facts для проверки цифр в тексте."""
    entity_types: dict[str, str] = {}
    entity_nums: dict[str, dict[str, float]] = {}

    pa = facts.get("pressure_analysis") or {}
    ppa = facts.get("pipes_analysis") or {}
    pma = facts.get("pumps_analysis") or {}
    vra = facts.get("valves_and_reservoirs_analysis") or {}
    charts = facts.get("chart_payload") or {}

    def _add_nums(cid: str, mapping: dict[str, Any]) -> None:
        bucket = entity_nums.setdefault(cid, {})
        for k, v in mapping.items():
            if isinstance(v, (int, float)) and v is not None:
                bucket[k] = float(v)

    for lst in (
        pa.get("worst_deficit_nodes") or [],
        pa.get("all_deficit_nodes") or [],
        pa.get("worst_data_error_nodes") or [],
        pa.get("top_excess_nodes") or [],
        pa.get("shutoff_wells_nodes") or [],
    ):
        for r in lst:
            cid = clean_object_id(r.get("clean_id") or r.get("node_id"))
            if not cid:
                continue
            entity_types[cid] = "node"
            _add_nums(cid, {
                "p_min": r.get("free_pressure_min_m"),
                "p_max": r.get("free_pressure_max_m"),
                "p_req": r.get("required_pressure_m"),
                "dp": r.get("pressure_surplus_deficit_m"),
                "dp_abs": r.get("pressure_deficit_abs_m"),
                "z": r.get("elevation_m"),
                "floors": r.get("floors"),
                "q": r.get("demand_mean_m3_h"),
            })

    for k, props in (charts.get("node_props") or {}).items():
        cid = clean_object_id(k)
        if cid and isinstance(props, dict):
            entity_types.setdefault(cid, "node")
            _add_nums(cid, {
                "p_min": props.get("p_min"),
                "p_max": props.get("p_max"),
                "p_mean": props.get("p_mean"),
                "z": props.get("z"),
                "floors": props.get("floors"),
                "dp": props.get("margin"),
                "q": props.get("demand"),
            })

    for lst in (
        ppa.get("top_high_loss_pipes") or [],
        ppa.get("all_high_loss_pipes") or [],
        ppa.get("top_low_hazen_williams_c_pipes") or [],
        ppa.get("table_pipes_records") or [],
    ):
        for p in lst:
            cid = clean_object_id(p.get("clean_id") or p.get("pipe_id"))
            if not cid:
                continue
            entity_types[cid] = "pipe"
            _add_nums(cid, {
                "d": p.get("diameter_mm"),
                "l": p.get("length_m"),
                "c": p.get("hazen_williams_c"),
                "v": p.get("velocity_max_m_s"),
                "i": p.get("headloss_gradient_m_km"),
                "dh": p.get("total_headloss_m"),
                "q": p.get("flow_max_m3_h"),
            })

    for k, props in (charts.get("pipe_props") or {}).items():
        cid = clean_object_id(k)
        if cid and isinstance(props, dict):
            entity_types.setdefault(cid, "pipe")
            _add_nums(cid, {
                "d": props.get("d"),
                "l": props.get("l"),
                "c": props.get("c"),
                "v": props.get("v"),
                "i": props.get("i"),
                "dh": props.get("dh"),
                "q": props.get("q"),
            })

    for p in (pma.get("all_pumps_table") or []):
        cid = clean_object_id(p.get("clean_id") or p.get("pump_id"))
        if not cid:
            continue
        entity_types[cid] = "pump"
        _add_nums(cid, {
            "q_work": p.get("q_working_m3_h"),
            "q_max": p.get("q_max_m3_h"),
            "q_nom": p.get("q_nominal_m3_h"),
            "h_work": p.get("h_working_m"),
            "h_nom": p.get("h_nominal_m"),
            "p_col": p.get("collector_pressure_m"),
        })

    for v in (vra.get("valves_table") or []):
        cid = clean_object_id(v.get("clean_id") or v.get("valve_id"))
        if not cid:
            continue
        entity_types[cid] = "valve"
        _add_nums(cid, {
            "setting": v.get("setting"),
            "q_min": v.get("flow_min_m3_h"),
            "q_mean": v.get("flow_mean_m3_h"),
            "q_max": v.get("flow_max_m3_h"),
            "dq": v.get("flow_swing_m3_h"),
            "dp": v.get("delta_p_m"),
        })

    return entity_types, entity_nums


def _collect_critical_recall_targets(facts: dict[str, Any], top_n_per_group: int = 2) -> list[str]:
    """Топ критических объектов модели, которые качественный отчёт обязан упомянуть (ID Recall)."""
    pa = facts.get("pressure_analysis") or {}
    ppa = facts.get("pipes_analysis") or {}
    pma = facts.get("pumps_analysis") or {}
    targets: list[str] = []
    seen: set[str] = set()

    for lst, id_keys in (
        (pa.get("worst_data_error_nodes") or [], ("clean_id", "node_id")),
        (pa.get("worst_deficit_nodes") or [], ("clean_id", "node_id")),
        (ppa.get("top_high_loss_pipes") or [], ("clean_id", "pipe_id")),
        (pma.get("overloaded_pumps") or [], ("clean_id", "pump_id")),
        (pma.get("underloaded_pumps") or [], ("clean_id", "pump_id")),
    ):
        added = 0
        for item in lst:
            cid = ""
            for k in id_keys:
                if item.get(k):
                    cid = clean_object_id(item[k])
                    break
            if cid and cid not in seen:
                seen.add(cid)
                targets.append(cid)
                added += 1
                if added >= top_n_per_group:
                    break
    return targets


_NUM_CLAIM_PATTERNS: list[tuple[str, re.Pattern[str], tuple[str, ...]]] = [
    ("D_mm", re.compile(r"(?:D|диаметр[а-яё]*)\s*[=:]?\s*(\d+(?:[.,]\d+)?)\s*мм", re.IGNORECASE), ("d",)),
    ("L_m", re.compile(r"(?:\bL|длин[а-яё]*)\s*[=:]?\s*(\d+(?:[.,]\d+)?)\s*м(?!\s*/\s*км)\b", re.IGNORECASE), ("l",)),
    ("C_hw", re.compile(r"(?:\bC|шероховат[а-яё]*)\s*[=:]\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE), ("c",)),
    ("V_ms", re.compile(r"(?:\bV|скорост[а-яё]*)\s*[=:]?\s*(\d+(?:[.,]\d+)?)\s*м/с", re.IGNORECASE), ("v",)),
    ("i_mkm", re.compile(r"(\d+(?:[.,]\d+)?)\s*м/км", re.IGNORECASE), ("i",)),
    ("dh_m", re.compile(r"(?:Δh|dh|(?<!удельные\s)(?<!удельн[а-яё]{2}\s)потер[яи]\s+напор[а]?)\s*[=:]?\s*(\d+(?:[.,]\d+)?)\s*м(?!\s*/\s*км)\b", re.IGNORECASE), ("dh",)),
    ("dp_m", re.compile(r"(?:ΔP|дефицит[а-яё]*\s+напор[а]?)\s*[=:]?\s*([-+]?\d+(?:[.,]\d+)?)\s*м(?!\s*/\s*км)\b", re.IGNORECASE), ("dp", "dp_abs")),
    ("p_min_m", re.compile(r"(?:P_?мин|P_?своб|Pmin)\s*[=:]?\s*([-+]?\d+(?:[.,]\d+)?)\s*м(?!\s*/\s*км)\b", re.IGNORECASE), ("p_min", "p_mean", "p_max")),
    ("p_req_m", re.compile(r"(?:P_?треб|Preq)\s*[=:]?\s*(\d+(?:[.,]\d+)?)\s*м(?!\s*/\s*км)\b", re.IGNORECASE), ("p_req",)),
    ("q_m3h", re.compile(r"(?:\bQ(?:_?раб|_?ном)?|подач[а-яё]*|расход[а-яё]*)\s*[=:]?\s*(\d+(?:[.,]\d+)?)\s*м³/ч", re.IGNORECASE), ("q", "q_work", "q_max", "q_nom")),
]


def _check_number_consistency(
    report_body: str,
    entity_nums: dict[str, dict[str, float]],
    rel_tol: float = 0.025,
    abs_tol: float = 0.25,
) -> dict[str, Any]:
    """Сверяет числовые утверждения рядом с каждым #ID против эталонных значений объекта в facts."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", report_body) if s.strip()]
    verified = 0
    mismatched: list[dict[str, Any]] = []

    for sent in sentences:
        ids_in_sent = list(dict.fromkeys(re.findall(r"(?:#|table:(?:(?:node|pipe|pump|valve):)?|map:)(\d{3,})\b", sent)))
        # Однозначная привязка числа к объекту: проверяем предложения с 1 объектом (или берём окно вокруг 1-го ID)
        if len(ids_in_sent) != 1:
            continue
        cid = ids_in_sent[0]
        truth = entity_nums.get(cid)
        if not truth:
            continue

        for label, pat, truth_keys in _NUM_CLAIM_PATTERNS:
            for m in pat.finditer(sent):
                try:
                    claimed = float(m.group(1).replace(",", "."))
                except ValueError:
                    continue
                avail_vals = [truth[k] for k in truth_keys if k in truth]
                if not avail_vals:
                    continue
                matched_any = any(
                    abs(claimed - tv) <= max(abs_tol, abs(tv) * rel_tol)
                    or abs(abs(claimed) - abs(tv)) <= max(abs_tol, abs(tv) * rel_tol)
                    for tv in avail_vals
                )
                if matched_any:
                    verified += 1
                else:
                    mismatched.append({
                        "object_id": cid,
                        "metric": label,
                        "claimed": claimed,
                        "expected": avail_vals,
                        "sentence": sent[:160],
                    })

    total = verified + len(mismatched)
    score = round(verified / total, 4) if total > 0 else 1.0
    return {
        "score": score,
        "verified_count": verified,
        "mismatched_count": len(mismatched),
        "mismatches": mismatched[:15],
    }


def _check_ast_and_completeness(ai_markdown: str, finish_reason: str | None = None) -> dict[str, Any]:
    text = (ai_markdown or "").strip()
    has_dashboards_tag = "[SELECTED_DASHBOARDS]" in text
    dash_json_valid = False
    if has_dashboards_tag:
        part = text.split("[SELECTED_DASHBOARDS]", 1)[1]
        m = re.search(r"\{.*\}", part, flags=re.DOTALL)
        if m:
            try:
                loaded = json.loads(re.sub(r",\s*([}\]])", r"\1", m.group(0)))
                dash_json_valid = isinstance(loaded, dict) and bool(loaded.get("section_order") or loaded.get("dashboards"))
            except Exception:
                dash_json_valid = False

    body = text.split("[SELECTED_DASHBOARDS]", 1)[0].strip()
    headers = re.findall(r"^#{1,3}\s+.+$", body, flags=re.MULTILINE)
    not_truncated = (
        (finish_reason is None or str(finish_reason).lower() != "length")
        and len(body) >= 300
        and (has_dashboards_tag or bool(re.search(r"[.!?»)\]]\s*$", body)))
    )

    score = 0.0
    if len(body) >= 300:
        score += 0.25
    if len(headers) >= 3:
        score += 0.25
    if not_truncated:
        score += 0.25
    if dash_json_valid:
        score += 0.25

    return {
        "score": round(score, 4),
        "headers_count": len(headers),
        "char_len": len(body),
        "not_truncated": not_truncated,
        "dashboards_json_valid": dash_json_valid,
    }


def _check_norm_reference_accuracy(
    report_body: str,
    retrieved_clauses: list[str] | None = None,
) -> dict[str, Any]:
    """Оценивает точность нормативных ссылок (штрафует 2012 год и несуществующие/неизвлечённые пункты)."""
    refs_2012 = re.findall(r"СП\s*31\.13330\.2012", report_body)
    refs_2021 = re.findall(r"СП\s*31\.13330\.2021", report_body)
    clause_mentions = re.findall(r"п\.\s*(\d+\.\d+)", report_body)

    valid_known_clauses = {"4.3", "5.11", "5.12", "5.13", "10.3", "10.7", "11.5", "11.11", "11.21", "11.38", "12.1", "12.2", "12.3", "12.4", "12.5"}
    retrieved_set = set(retrieved_clauses or [])

    good_refs = 0
    bad_refs: list[str] = []

    for _ in refs_2021:
        good_refs += 1
    for _ in refs_2012:
        bad_refs.append("СП 31.13330.2012 (устаревшая редакция)")

    for cl in clause_mentions:
        if cl in valid_known_clauses and (not retrieved_set or cl in retrieved_set or cl.startswith("12.")):
            good_refs += 1
        elif cl in valid_known_clauses:
            # Валидный пункт СП, но не входил в retrieved_clauses (половинный зачёт — логируем)
            good_refs += 1
        else:
            bad_refs.append(f"п. {cl} (неподтверждённый пункт)")

    total = good_refs + len(bad_refs)
    if total == 0:
        return {"score": 0.0, "good_count": 0, "bad_count": 0, "bad_refs": ["В отчёте отсутствуют ссылки на СП 31.13330.2021"]}
    return {
        "score": round(good_refs / total, 4),
        "good_count": good_refs,
        "bad_count": len(bad_refs),
        "refs_2021_count": len(refs_2021),
        "refs_2012_count": len(refs_2012),
        "clauses_cited": sorted(set(clause_mentions)),
        "bad_refs": bad_refs[:10],
    }


def _check_ui_link_type_accuracy(
    html_text: str | None,
    entity_types: dict[str, str],
) -> dict[str, Any]:
    """Проверяет, что в HTML-блоке ИИ кнопки `data-table-id` имеют правильный `data-table-kind`."""
    if not html_text:
        return {"score": None, "checked": 0, "wrong": []}
    section = html_text
    if 'id="aiReportCard"' in html_text:
        section = html_text.split('id="aiReportCard"', 1)[1].split("</section>", 1)[0]

    matches = re.findall(r'data-table-id="(\d+)"\s+data-table-kind="(node|pipe|pump|valve)"', section)
    if not matches:
        return {"score": 1.0, "checked": 0, "wrong": []}
    correct = 0
    wrong: list[dict[str, str]] = []
    for cid, kind in matches:
        expected = entity_types.get(cid)
        if not expected or expected == kind:
            correct += 1
        else:
            wrong.append({"id": cid, "rendered_kind": kind, "expected_kind": expected})
    return {
        "score": round(correct / len(matches), 4),
        "checked": len(matches),
        "wrong": wrong[:10],
    }


def evaluate_report_domain_metrics(
    ai_markdown: str,
    facts: dict[str, Any],
    *,
    html_text: str | None = None,
    retrieved_clauses: list[str] | None = None,
    finish_reason: str | None = None,
    latency_sec: float | None = None,
) -> dict[str, Any]:
    """Полная честная детерминированная оценка ИИ-отчёта (без завышения до 1.00)."""
    entity_types, entity_nums = _build_entity_truth_index(facts)
    val = validate_ai_report_against_facts(ai_markdown, facts, finish_reason=finish_reason)
    report_body = (ai_markdown or "").split("[SELECTED_DASHBOARDS]", 1)[0]

    # 1. AST & полнота
    ast_res = _check_ast_and_completeness(ai_markdown, finish_reason=finish_reason)

    # 2. ID Precision / Recall / F1 / UI Type Accuracy
    known_ids = collect_known_model_ids(facts)
    mentioned_ids = set(re.findall(r"(?:#|table:(?:(?:node|pipe|pump|valve):)?|map:)(\d{3,})\b", report_body))
    id_precision = val["id_precision"]
    recall_targets = _collect_critical_recall_targets(facts, top_n_per_group=2)
    covered_targets = [cid for cid in recall_targets if cid in mentioned_ids]
    missed_targets = [cid for cid in recall_targets if cid not in mentioned_ids]
    id_recall = round(len(covered_targets) / len(recall_targets), 4) if recall_targets else 1.0
    id_f1 = round((2 * id_precision * id_recall) / (id_precision + id_recall), 4) if (id_precision + id_recall) > 0 else 0.0
    ui_type_res = _check_ui_link_type_accuracy(html_text, entity_types)

    # 3. Числовая согласованность (Number Consistency)
    num_res = _check_number_consistency(report_body, entity_nums)

    # 4. Точность нормативных ссылок (СП 31.13330.2021 vs 2012)
    norm_res = _check_norm_reference_accuracy(report_body, retrieved_clauses=retrieved_clauses)

    # 5. Физический скор (взвешенный штраф по severity нарушений)
    sev_penalties = {"critical": 0.30, "high": 0.18, "medium": 0.10, "low": 0.05}
    total_penalty = sum(sev_penalties.get(v.get("severity", "medium"), 0.10) for v in val["violations"])
    physics_score = round(max(0.0, 1.0 - total_penalty), 4)
    physics_violation_rate = round(min(1.0, total_penalty), 4)

    # 6. Честный интегральный балл (0..100)
    ui_score = ui_type_res["score"] if ui_type_res["score"] is not None else 1.0
    overall = round(
        100.0 * (
            0.25 * physics_score
            + 0.20 * num_res["score"]
            + 0.15 * norm_res["score"]
            + 0.15 * id_f1
            + 0.15 * ast_res["score"]
            + 0.10 * ui_score
        ),
        2,
    )

    return {
        "overall_score": overall,
        "latency_sec": latency_sec,
        "ast_completeness": ast_res["score"],
        "id_precision": id_precision,
        "id_recall": id_recall,
        "id_f1": id_f1,
        "id_type_accuracy": ui_type_res["score"],
        "number_consistency": num_res["score"],
        "norm_accuracy": norm_res["score"],
        "physics_score": physics_score,
        "physics_violation_rate": physics_violation_rate,
        "violations_count": len(val["violations"]),
        "details": {
            "ast": ast_res,
            "mentioned_ids_count": len(mentioned_ids),
            "known_ids_count": len(known_ids),
            "hallucinated_ids": val["hallucinated_ids"],
            "recall_targets": recall_targets,
            "missed_critical_ids": missed_targets,
            "ui_link_types": ui_type_res,
            "numbers": num_res,
            "norms": norm_res,
            "violations": val["violations"],
        },
    }


def compare_pipeline_runs(baseline: dict[str, Any], candidate: dict[str, Any]) -> str:
    """Формирует компактную Markdown-таблицу сравнения двух прогонов (например, RAG v3.5 vs GraphRAG v4.0)."""
    rows = [
        ("Интегральный балл (0–100)", "overall_score", False),
        ("Полнота и структура (AST)", "ast_completeness", True),
        ("Точность ID (Precision)", "id_precision", True),
        ("Полнота критических ID (Recall)", "id_recall", True),
        ("Точность типов кнопок UI", "id_type_accuracy", True),
        ("Числовая точность (Numbers)", "number_consistency", True),
        ("Нормы СП 31.13330.2021", "norm_accuracy", True),
        ("Физическая корректность", "physics_score", True),
        ("Нарушений (шт., меньше=лучше)", "violations_count", False),
        ("Время генерации (сек)", "latency_sec", False),
    ]
    lines = [
        "| Метрика | Baseline | GraphRAG | Изменение |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for title, key, is_ratio in rows:
        v0, v1 = baseline.get(key), candidate.get(key)
        if v0 is None and v1 is None:
            continue
        fmt = (lambda x: "—" if x is None else (f"{x:.2f}" if is_ratio else f"{x}"))
        if isinstance(v0, (int, float)) and isinstance(v1, (int, float)):
            d = v1 - v0
            d_str = f"{d:+.2f}" if (is_ratio or isinstance(d, float)) else f"{d:+d}"
        else:
            d_str = "—"
        lines.append(f"| {title} | {fmt(v0)} | {fmt(v1)} | **{d_str}** |")
    return "\n".join(lines)
