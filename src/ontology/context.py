"""Формирование Ontology-Grounded GraphRAG контекста (СП 31.13330.2021), промптов и парсинга дашбордов."""
from __future__ import annotations
import datetime as dt
import json
import re
from typing import Any

from processing.identifiers import clean_object_id, clean_object_name

try:
    from rag.retriever import build_ontology_grounded_graph_rag, retrieve_norms_for_facts
except Exception:
    build_ontology_grounded_graph_rag = None  # type: ignore[assignment]
    retrieve_norms_for_facts = None  # type: ignore[assignment]

try:
    from llm.post_validator import sanitize_ai_report_text
except Exception:
    sanitize_ai_report_text = None  # type: ignore[assignment]


def build_enriched_ai_context(
    facts: dict[str, Any],
    arg2: Any = None,
    arg3: Any = None,
    *,
    retriever: Any = None,
) -> dict[str, Any]:
    """Формирует обогащённый Ontology-Grounded GraphRAG контекст для локальной LLM.
    Последовательно:
      1) Извлекает причинно-следственные подграфы (Источник -> Насос -> Коллектор -> Труба, Труба -> Узел);
      2) Связывает с правилами онтологии и физическими ограничениями;
      3) Извлекает целевые пункты СП 31.13330.2021 из Qdrant;
      4) Упаковывает и компактные структуры, и человекочитаемое досье без snake_case-утечек.
    """
    pa = facts.get("pressure_analysis", {})
    ppa = facts.get("pipes_analysis", {})
    pma = facts.get("pumps_analysis", {})
    vra = facts.get("valves_and_reservoirs_analysis", {})
    under = pma.get("underloaded_pumps", [])
    over = pma.get("overloaded_pumps", [])

    ranked_domains: list[dict[str, Any]] = []
    triggered_rules: list[dict[str, Any]] = []

    for candidate in (arg2, arg3):
        if isinstance(candidate, dict) and "ranked_domains" in candidate:
            ranked_domains = candidate.get("ranked_domains") or []
        elif isinstance(candidate, list) and candidate:
            first = candidate[0]
            if isinstance(first, dict) and ("domain" in first or "score" in first):
                ranked_domains = candidate
            elif isinstance(first, dict) and ("rule_id" in first or "diagnosis" in first):
                triggered_rules = candidate

    def _clip(val: Any, limit: int = 240) -> Any:
        if not isinstance(val, str):
            return val
        s = re.sub(r"\s+", " ", val).strip()
        return s if len(s) <= limit else (s[: limit - 1].rstrip() + "…")

    def compact_pump(p: dict[str, Any]) -> dict[str, Any]:
        raw = {
            "id": p.get("clean_id"),
            "name": p.get("name"),
            "type": p.get("pump_type"),
            "src_node": p.get("start_node"),
            "src_head_m": p.get("source_head_m"),
            "end_node": p.get("end_node"),
            "end_p_m": p.get("collector_pressure_m"),
            "end_z_m": p.get("collector_elevation_m"),
            "out_pipe": p.get("connected_out_pipe_id"),
            "out_i_m_km": p.get("connected_out_pipe_loss"),
            "q_work": p.get("q_working_m3_h"),
            "q_nom": p.get("q_nominal_m3_h"),
            "h_work": p.get("h_working_m"),
            "diag": _clip(p.get("diagnostic_advice"), 220),
        }
        return {k: v for k, v in raw.items() if v is not None and v != ""}

    compact_rules = [
        {
            "id": r.get("rule_id"),
            "sev": r.get("severity"),
            "dom": r.get("problem_domain"),
            "diag": _clip(r.get("diagnosis"), 150),
            "objs": _clip(r.get("matched_objects"), 180),
        }
        for r in triggered_rules[:10]
        if isinstance(r, dict)
    ]

    wb_raw = facts.get("water_balance") or {}
    compact_wb = {
        k: wb_raw[k]
        for k in (
            "total_nodes_in_model",
            "active_consumer_nodes",
            "total_daily_consumption_m3_day",
            "peak_network_demand_m3_h",
            "peak_factor_k_hour",
            "pumps_installed_capacity_m3_h",
            "pumps_peak_actual_flow_m3_h",
            "pumps_total_actual_m3_day",
            "first_lift_daily_supply_m3_day",
            "first_lift_peak_flow_m3_h",
            "booster_daily_repumping_m3_day",
            "booster_peak_flow_m3_h",
            "estimated_water_losses_and_unbilled_m3_day",
            "estimated_water_losses_pct",
            "installed_vs_demand_flow_gap_m3_h",
        )
        if k in wb_raw and wb_raw[k] is not None
    }

    graph_rag_pack: dict[str, Any] = {
        "pipeline_mode": "fallback_no_rag",
        "doc_version": "2021",
        "evidence_bundles": [],
        "normative_clauses": [],
        "retrieved_contexts": [],
        "trace": [],
    }
    if build_ontology_grounded_graph_rag is not None:
        try:
            graph_rag_pack = build_ontology_grounded_graph_rag(
                facts,
                triggered_rules,
                retriever=retriever,
                max_chains_per_group=4,
            )
        except Exception:
            pass
    elif retrieve_norms_for_facts is not None:
        try:
            cls = retrieve_norms_for_facts(facts, triggered_rules, retriever=retriever, top_k=8)
            graph_rag_pack["normative_clauses"] = cls
            graph_rag_pack["retrieved_contexts"] = [
                f"[{c.get('document', 'СП 31.13330.2021')} п. {c.get('clause_id')}] {c.get('text', '')}"
                for c in cls
            ]
        except Exception:
            pass

    normative_clauses = graph_rag_pack.get("normative_clauses") or []
    report_date = dt.datetime.now().strftime("%d.%m.%Y")

    enriched = {
        "city": facts.get("city_name"),
        "report_date": report_date,
        "data_source": facts.get("data_source_type", "json_digwater"),
        "rag_mode": graph_rag_pack.get("pipeline_mode", "ontology_grounded_graphrag_v2"),
        "normative_sp31_rag_clauses": [
            {
                "clause_id": c.get("clause_id"),
                "document": c.get("document", "СП 31.13330.2021"),
                "title": c.get("title"),
                "section": c.get("section"),
                "norm_threshold": c.get("norm_threshold", ""),
                "norm_text": _clip(c.get("text"), 320),
            }
            for c in normative_clauses
        ],
        "graph_rag_evidence": graph_rag_pack.get("evidence_bundles") or [],
        "graph_rag_trace": graph_rag_pack.get("trace") or [],
        "retrieved_contexts_for_eval": graph_rag_pack.get("retrieved_contexts") or [],
        "ranked_domains": [
            {
                "domain": d.get("domain", ""),
                "score": round(float(d.get("score", 0)), 1),
                "title": _clip(d.get("title", ""), 90),
                "details": _clip(d.get("details", ""), 140),
            }
            for d in ranked_domains[:6]
            if isinstance(d, dict)
        ],
        "triggered_rules": compact_rules,
        "anomalies": [_clip(a, 190) for a in (facts.get("unique_model_anomalies") or [])[:4]],
        "water_balance": compact_wb,
        "pressure_kpi": pa.get("pressure_bins"),
        "valves_summary": {
            "valves_count": vra.get("valves_count", 0),
            "sources_count": vra.get("sources_count", 0),
            "tanks_count": vra.get("tanks_count", 0),
        },
        "worst_deficit_nodes": [
            {
                "id": r.get("clean_id"),
                "name": r.get("name"),
                "z": r.get("elevation_m"),
                "floors": r.get("floors"),
                "req_p_m": r.get("required_pressure_m"),
                "p_min": r.get("free_pressure_min_m"),
                "dp": r.get("pressure_surplus_deficit_m"),
                "dp_abs_m": r.get("pressure_deficit_abs_m"),
                "is_vacuum": r.get("is_vacuum", False),
                "pipes": (r.get("connected_pipe_ids") or [])[:4],
                "diag": _clip(r.get("diagnostic_advice"), 190),
            }
            for r in pa.get("worst_deficit_nodes", [])[:4]
        ],
        "worst_data_error_nodes": [
            {
                "id": r.get("clean_id"),
                "name": r.get("name"),
                "z": r.get("elevation_m"),
                "p_min": r.get("free_pressure_min_m"),
                "pipes": (r.get("connected_pipe_ids") or [])[:4],
                "diag": _clip(r.get("diagnostic_advice"), 190),
            }
            for r in pa.get("worst_data_error_nodes", [])[:4]
        ],
        "bottlenecks": {
            "total_count": ppa.get("bottleneck_pipes_count", 0),
            "closed_by_valve_count": ppa.get("closed_by_valve_pipes_count", ppa.get("closed_zero_flow_pipes_count", 0)),
            "zero_flow_open_count": ppa.get("zero_flow_open_pipes_count", 0),
            "closed_count": ppa.get("closed_zero_flow_pipes_count", 0),
            "stagnant_count": ppa.get("low_velocity_under_01ms_count", 0),
            "total_pipes": ppa.get("total_pipes", 0),
            "total_length_km": ppa.get("total_length_km", 0),
            "top_pipes": [
                {
                    "id": p.get("clean_id"),
                    "name": p.get("name"),
                    "from": p.get("start_node"),
                    "to": p.get("end_node"),
                    "d_mm": p.get("diameter_mm"),
                    "l_m": p.get("length_m"),
                    "c": p.get("hazen_williams_c"),
                    "v": p.get("velocity_max_m_s"),
                    "i_m_km": p.get("headloss_gradient_m_km"),
                    "total_loss_m": p.get("total_headloss_m"),
                    "diag": _clip(p.get("diagnostic_advice"), 190),
                }
                for p in ppa.get("top_high_loss_pipes", [])[:4]
            ],
        },
        "pumps_chains": {
            "total": pma.get("total_pumps"),
            "active": pma.get("active_pumps_count"),
            "reserve_inactive": pma.get("reserve_inactive_pumps_count"),
            "borehole": pma.get("borehole_total_count"),
            "underloaded": len(under),
            "overloaded": len(over),
            "under_borehole": [compact_pump(p) for p in under if p.get("is_borehole")][:3],
            "under_booster": [compact_pump(p) for p in under if not p.get("is_borehole")][:3],
            "overloaded_sample": [compact_pump(p) for p in over[:3]],
        },
    }
    enriched["human_readable_dossier"] = format_human_readable_graph_rag_prompt(enriched)
    return enriched


def format_human_readable_graph_rag_prompt(enriched: dict[str, Any]) -> str:
    """Преобразует GraphRAG-пакет в чистый русский инженерный бриф БЕЗ технических имён переменных кода.
    Это резко снижает галлюцинации и утечки snake_case у компактных 4B-моделей (Qwen 3.5-4B).
    """
    city = enriched.get("city") or "Сеть"
    report_date = enriched.get("report_date") or dt.datetime.now().strftime("%d.%m.%Y")
    wb = enriched.get("water_balance") or {}
    bn = enriched.get("bottlenecks") or {}
    pc = enriched.get("pumps_chains") or {}
    vs = enriched.get("valves_summary") or {}
    bundles = enriched.get("graph_rag_evidence") or []

    lines: list[str] = [
        f"ОБЪЕКТ АУДИТА: «{city}» | ДАТА ОТЧЁТА: {report_date} | НОРМАТИВНАЯ БАЗА: СП 31.13330.2021",
        "",
        "1. ПАСПОРТ И ВОДНЫЙ БАЛАНС СЕТИ:",
        f"- Узлов всего: {wb.get('total_nodes_in_model', 0)} (абонентов с водоразбором: {wb.get('active_consumer_nodes', 0)}).",
        f"- Протяжённость сети: {bn.get('total_length_km', 0)} км ({bn.get('total_pipes', 0)} участков); перекрыто задвижками (Q = 0): {bn.get('closed_count', 0)} уч.; малопроточных (< 0.10 м/с): {bn.get('stagnant_count', 0)} уч.; узких мест с высокими потерями: {bn.get('total_count', 0)} уч.",
        f"- Пиковое потребление абонентов: {wb.get('peak_network_demand_m3_h', 0)} м³/ч; суточное потребление: {wb.get('total_daily_consumption_m3_day', 0)} м³/сут; коэффициент часовой неравномерности K_час = {wb.get('peak_factor_k_hour', 1.0)}.",
        f"- Суммарная пиковая подача всех ступеней НС: {wb.get('pumps_peak_actual_flow_m3_h', 0)} м³/ч (1-й подъём: {wb.get('first_lift_daily_supply_m3_day', 0)} м³/сут, перекачка сетевыми НС: {wb.get('booster_daily_repumping_m3_day', 0)} м³/сут).",
        f"- Суммарная паспортная подача всего парка насосов (с резервом): {wb.get('pumps_installed_capacity_m3_h', 0)} м³/ч.",
        f"- Насосное оборудование: всего {pc.get('total', 0)} шт. (в работе: {pc.get('active', 0)}, холодный резерв: {pc.get('reserve_inactive', 0)}, скважинных 1-го подъёма: {pc.get('borehole', 0)}); в перегрузке: {pc.get('overloaded', 0)} шт., в недогрузке: {pc.get('underloaded', 0)} шт.",
        f"- Источников: {vs.get('sources_count', 0)}, резервуаров чистой воды (РЧВ): {vs.get('tanks_count', 0)}, регулирующих клапанов: {vs.get('valves_count', 0)}.",
    ]

    if bundles:
        lines.append("")
        lines.append("2. ПРИЧИННО-СЛЕДСТВЕННЫЕ ЦЕПОЧКИ ГРАФА, ДИАГНОЗЫ И НОРМЫ СП 31.13330.2021 (GraphRAG):")
        for idx, b in enumerate(bundles, 1):
            sev = str(b.get("severity") or "medium").upper()
            lines.append(f"\n[{idx}] Диагноз ({sev}): {b.get('diagnosis')}")
            if b.get("matched_summary"):
                lines.append(f"  Сводка по объектам: {b['matched_summary']}")
            if b.get("formula_hint"):
                lines.append(f"  Точная формула: {b['formula_hint']}")
            chains = b.get("causal_chains") or []
            if chains:
                lines.append("  Подтверждённые цепочки графа сети:")
                for ch in chains:
                    lines.append(f"    • {ch}")
            norms = b.get("norm_clauses") or []
            if norms:
                lines.append("  Привязанные пункты СП 31.13330.2021 (из Qdrant):")
                for n in norms:
                    txt = re.sub(r"\s+", " ", str(n.get("text") or "")).strip()[:280]
                    lines.append(f"    • СП 31.13330.2021 п. {n.get('clause_id')} ({n.get('title')}): {txt}")
            allowed = b.get("allowed_actions") or []
            if allowed:
                lines.append("  Допустимые инженерные мероприятия: " + "; ".join(allowed))
            forbidden = b.get("forbidden_actions") or []
            if forbidden:
                lines.append("  СТРОГО ЗАПРЕЩЕНО: " + "; ".join(forbidden))

    lines.append("")
    lines.append(
        "ЗАДАЧА: Напиши структурированный технический аудит (5 разделов: "
        "1. Резюме состояния сети, 2. Водный баланс и режимы насосных станций, "
        "3. Анализ свободных напоров и дефицитов с таблицей топ-узлов, "
        "4. Трубопроводы, удельные потери напора и скоростной режим, "
        "5. Приоритизированный план мероприятий с указанием пунктов СП 31.13330.2021). "
        "В самом конце добавь блок [SELECTED_DASHBOARDS] с JSON."
    )
    return "\n".join(lines)


def build_ontology_ai_system_prompt(ontology: dict[str, Any]) -> str:
    rules = ontology.get("diagnostic_rules", [])
    today_str = dt.datetime.now().strftime("%d.%m.%Y")

    def _short(s: Any, lim: int = 120) -> str:
        t = re.sub(r"\s+", " ", str(s or "")).strip()
        return t if len(t) <= lim else (t[: lim - 1].rstrip() + "…")

    rules_digest = "\n".join(
        f"- {_short(r.get('diagnosis'), 95)} → {_short(r.get('action_in_model'), 115)}"
        for r in sorted(rules, key=lambda x: x.get("priority", 9))[:10]
    )
    onto_block = f"\nОПОРНЫЕ ПРАВИЛА ИНЖЕНЕРНОЙ ОНТОЛОГИИ:\n{rules_digest}\n" if rules_digest else ""

    return (
        "Ты — главный инженер-гидравлик систем водоснабжения (ПК «Аквабит»).\n"
        f"Сегодняшняя дата: {today_str} (используй ТОЛЬКО эту дату, не выдумывай другие даты).\n"
        "Составь чёткий, завершённый инженерный отчёт строго по переданному GraphRAG-досье и пунктам СП 31.13330.2021.\n\n"
        "ЖЕСТКИЕ ПРАВИЛА ФИЗИЧЕСКОЙ, НОРМАТИВНОЙ И ФОРМАТНОЙ ТОЧНОСТИ:\n"
        "1. НОРМАТИВНАЯ БАЗА: Используй ТОЛЬКО актуальную редакцию **СП 31.13330.2021** (НЕ пиши 2012 год!). "
        "Ссылайся только на пункты, переданные в контексте (п. 5.11, п. 5.13, п. 10.3, п. 10.7, п. 11.5, п. 11.11, п. 11.38, п. 12.1–12.5).\n"
        "2. ФОРМУЛА МИНИМАЛЬНОГО НАПОРА (СП 31.13330.2021 п. 5.11): "
        "P_min = 10 + 4 * (n - 1) м вод. ст., где n — число этажей (1 эт. = 10 м, 5 эт. = 26 м, 9 эт. = 42 м, 12 эт. = 54 м).\n"
        "3. ДЕФИЦИТ НАПОРА ≠ ВАКУУМ И НЕ ЛЕЧИТСЯ РЕДУКТОРОМ:\n"
        "   - При P_мин >= 0 и P_мин < P_треб вакуума нет — это дефицит свободного напора. "
        "Для его устранения КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО предлагать редукторы/клапаны PRV; предлагай ПНС (п. 5.11), закольцовку (п. 11.5) или увеличение диаметра подводящей линии.\n"
        "   - Регулятор давления (PRV) и зонирование применяются ТОЛЬКО при избыточном напоре > 60 м (п. 5.13).\n"
        "   - Давление ниже -10 м вод. ст. — математический артефакт DDA (ошибка отметки Z или отсечённый задвижкой участок), т.к. физический предел вакуума в воде -10 м.\n"
        "4. НАСОСЫ (ОПТИМАЛЬНАЯ ЗОНА, БЕЗ ТЕРМИНА «BEP»):\n"
        "   - Пиши «оптимальная зона» (75–115% номинальной подачи), НЕ используй англицизм BEP.\n"
        "   - При **недогрузке** (< 75% Q_ном) КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО предлагать дросселирование/прикрытие задвижки — это ещё больше снизит подачу! Предлагай разгрузку коллектора, открытие перекрытых линий, ЧРП или подбор насоса меньшей подачи (п. 10.7).\n"
        "   - При **перегрузке** (> 115% Q_ном) предлагай снижение оборотов ЧРП либо дросселирование задвижки строго ПОСЛЕ насоса (на всасывании запрещено, п. 10.7).\n"
        "   - Отключённые насосы (Q = 0) — это штатный холодный резерв по п. 10.3 (Таблица 23).\n"
        "5. ТРУБОПРОВОДЫ И ТЕРМИНОЛОГИЯ:\n"
        "   - Различай удельные потери напора i (м/км) и фактическую потерю Δh = i * L / 1000 (м). Пиши «потери напора» (не «потери давления») и «участков» (не «точек (участков)»).\n"
        "   - Участок диаметром D <= 50 мм — это **домовой ввод / локальный отвод** (п. 11.11), ЗАПРЕЩЕНО называть его магистралью!\n"
        "   - Коэффициент Хейзена–Уильямса C < 30 на коротком участке — опечатка ввода данных или имитация прикрытой задвижки.\n"
        "6. ЕДИНИЦЫ И ЧИСТОТА ОФОРМЛЕНИЯ:\n"
        "   - Давления строго в «м» / «м вод. ст.» (без кПа/МПа/бар).\n"
        "   - ЗАПРЕЩЕН сырой LaTeX (`$...$`, `\\Delta`) — пиши символами Unicode (`ΔP`, `Δh`, `P_мин`, `≥`, `≤`).\n"
        "   - ЗАПРЕЩЕНО вставлять в текст технические имена переменных кода (`snake_case` вида `i_m_km`, `pumps_chains`, `pumps_installed_capacity_m3_h`), сырой HTML (`<button>`, `<br>`) и смешивать латиницу с кириллицей внутри слов.\n"
        "7. ИНТЕРАКТИВНЫЕ ССЫЛКИ (строго чистый Markdown без обратных кавычек):\n"
        "   - Объекты упоминай как `#ID` (или `[узел #ID на карте](map:ID)` для расположения). Не выдумывай ID, которых нет в досье!\n"
        "   - Для переходов к фильтрам используй: `[Показать узлы с ошибками данных](filter:nodes:data_error)`, `[Показать узлы с дефицитом напора](filter:nodes:deficit)`, `[Показать избыточный напор](filter:nodes:excess)`, `[Показать узкие места труб](filter:pipes:bottlenecks)`, `[Показать перекрытые участки](filter:pipes:closed)`, `[Показать застойные зоны](filter:pipes:stagnant)`, `[Показать недогруженные насосы](filter:pumps:underload)`, `[Показать перегруженные насосы](filter:pumps:overload)`.\n"
        f"{onto_block}"
        "8. Обязательно доведи 5-й раздел (План мероприятий) до логического завершения и в самом конце выведи JSON-блок `[SELECTED_DASHBOARDS]` с ключами `section_order` (из `['qhSection', 'pressureSection', 'bottlenecksSection', 'stagnationSection', 'valvesSection', 'diurnalSection']`) и `dashboards` (`[{\"id\": \"...\"}]`).\n"
    )


def build_llama_server_payload(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str = "local",
    max_tokens: int = 4096,
    temperature: float = 0.2,
    enable_thinking: bool = False,
) -> dict[str, Any]:
    """Формирует готовый JSON-payload для локального llama-server (/v1/chat/completions).
    По умолчанию отключает скрытые рассуждения (enable_thinking=False) и задаёт max_tokens=4096,
    чтобы отчёт генерировался в 2–3 раза быстрее и не обрывался на 5-м разделе.
    """
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "top_p": 0.9,
        "repeat_penalty": 1.08,
        "chat_template_kwargs": {"enable_thinking": bool(enable_thinking)},
    }


def extract_ai_dashboards_and_content(raw_ai_text: str, default_dashboards: list[str] | None = None) -> tuple[str, dict[str, Any]]:
    text = (raw_ai_text or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)
    text = re.sub(r"[\u2600-\u27bf]", "", text)

    parsed_dashboards: dict[str, Any] = {
        "primary_problem_areas": [],
        "section_order": list(default_dashboards or []),
        "dashboards": [{"id": d} for d in (default_dashboards or [])],
        "chart_notes": {},
    }
    main_text = text

    if "[SELECTED_DASHBOARDS]" in text:
        parts = text.split("[SELECTED_DASHBOARDS]", 1)
        main_text = parts[0].strip()
        json_part = parts[1].strip()
        m = re.search(r"\{.*\}", json_part, flags=re.DOTALL)
        if m:
            clean_json_str = re.sub(r",\s*([}\]])", r"\1", m.group(0).strip())
            try:
                loaded = json.loads(clean_json_str)
                if isinstance(loaded, dict):
                    parsed_dashboards.update(loaded)
            except Exception:
                pass

    sec_order = parsed_dashboards.get("section_order") or []
    dashes = parsed_dashboards.get("dashboards") or []
    if sec_order and not dashes:
        parsed_dashboards["dashboards"] = [{"id": s} for s in sec_order]
    elif dashes and not sec_order:
        parsed_dashboards["section_order"] = [d["id"] for d in dashes if isinstance(d, dict) and d.get("id")]

    main_text = re.sub(r"\(Выбор ИИ под проблемные зоны\)", "", main_text)
    main_text = re.sub(r"\(\s*Google\s*\)", "", main_text)
    if sanitize_ai_report_text is not None:
        main_text = sanitize_ai_report_text(main_text)
    return main_text, parsed_dashboards
