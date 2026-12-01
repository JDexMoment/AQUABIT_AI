"""Детерминированный поствалидатор и санитайзер ответов локальной LLM (физические инварианты + СП 31.13330.2021)."""
from __future__ import annotations
import re
from typing import Any
from processing.identifiers import clean_object_id

# JSON-схема для Constrained Decoding (llama-server response_format / json_schema)
DIAGNOSIS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "object_id",
        "object_type",
        "diag_code",
        "severity",
        "root_cause",
        "engineering_action_network",
        "action_in_aquabit",
        "norm_reference",
    ],
    "properties": {
        "object_id": {"type": "string", "description": "Чистый числовой ID объекта из модели"},
        "object_type": {"type": "string", "enum": ["node", "pipe", "pump", "valve", "tank", "source"]},
        "diag_code": {
            "type": "string",
            "enum": [
                "R01_SHUTOFF_WELL_NEGATIVE_PRESSURE",
                "R02_EXTREME_DATA_ERROR_PRESSURE",
                "R03_REQUIRED_PRESSURE_DEFICIT",
                "R04_HIGH_VELOCITY_BOTTLENECK",
                "R05_LOW_VELOCITY_PIPES",
                "R06_BOOSTER_PUMP_UNDERLOAD_VALVE_CHECK",
                "R07_BOREHOLE_PUMP_UNDERLOAD",
                "R08_PUMP_OVERLOAD_OUTLET_REGULATION",
                "R11_HAZEN_WILLIAMS_DEGRADATION",
                "R12_DIURNAL_HYDROGRAPH_IMBALANCE",
                "R14_VALVES_AND_TANKS_REGULATION",
                "R15_CLOSED_GATE_VALVE_PIPE",
                "R16_EXCESS_PRESSURE_OVER_60M",
                "R17_REVERSE_FLOW_INSTABILITY",
            ],
        },
        "severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "info"]},
        "root_cause": {"type": "string"},
        "engineering_action_network": {"type": "string"},
        "action_in_aquabit": {"type": "string"},
        "norm_reference": {"type": "string", "description": "Ссылка на пункт СП 31.13330.2021 (например, п. 5.11)"},
    },
    "additionalProperties": False,
}

# Список внутренних имён полей Python/JSON, утечка которых в инженерный текст недопустима
_INTERNAL_VAR_REPLACEMENTS: dict[str, str] = {
    "pumps_installed_capacity_m3_h": "суммарная паспортная подача насосов",
    "pumps_peak_actual_flow_m3_h": "пиковая фактическая подача насосов",
    "peak_network_demand_m3_h": "пиковое потребление сети",
    "total_daily_consumption_m3_day": "суточное потребление сети",
    "first_lift_daily_supply_m3_day": "суточная подача 1-го подъёма",
    "booster_daily_repumping_m3_day": "суточная перекачка сетевыми НС",
    "normative_sp31_rag_clauses": "нормативные пункты СП 31.13330.2021",
    "pumps_chains": "цепочки насосных агрегатов",
    "i_m_km": "удельные потери напора (м/км)",
    "total_loss_m": "фактическая потеря напора Δh (м)",
    "req_p_m": "требуемый напор",
    "free_pressure_min_m": "минимальный свободный напор",
    "free_pressure_max_m": "максимальный свободный напор",
    "closed_by_valve_count": "перекрытых задвижками участков",
    "zero_flow_open_count": "открытых участков с нулевым расходом",
}

_LEAKED_SNAKE_RE = re.compile(
    r"\b(?:"
    + "|".join(re.escape(k) for k in _INTERNAL_VAR_REPLACEMENTS.keys())
    + r"|[a-z]{2,}_[a-z]{2,}_[a-z0-9_]{2,})\b"
)

# Смешение кириллицы и латиницы в одном слове (например, НАПORA, давлеnие)
_MIXED_SCRIPT_WORD_RE = re.compile(
    r"\b(?:[А-Яа-яЁё]+[A-Za-z]+[А-Яа-яЁёA-Za-z]*|[A-Za-z]+[А-Яа-яЁё]+[А-Яа-яЁёA-Za-z]*)\b"
)
_ALLOWED_MIXED_TOKENS = frozenset({"Pмин", "Pмакс", "Pсвоб", "Pтреб", "Pвх", "Pвых", "Qном", "Qраб", "Hном", "Hраб", "Hист", "Kчас", "Kсут"})

_LATIN_TO_CYR_HOMOGLYPHS = str.maketrans({
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М", "O": "О", "P": "Р", "T": "Т", "X": "Х",
    "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у", "R": "Р",
})


def collect_known_model_ids(facts: dict[str, Any]) -> set[str]:
    """Собирает все реально существующие в модели города чистые ID объектов."""
    known: set[str] = set()
    pa = facts.get("pressure_analysis") or {}
    ppa = facts.get("pipes_analysis") or {}
    pma = facts.get("pumps_analysis") or {}
    vra = facts.get("valves_and_reservoirs_analysis") or {}
    charts = facts.get("chart_payload") or {}

    for lst in (
        pa.get("worst_deficit_nodes") or [],
        pa.get("all_deficit_nodes") or [],
        pa.get("top_critical_nodes") or [],
        pa.get("worst_data_error_nodes") or [],
        pa.get("top_excess_nodes") or [],
        pa.get("shutoff_wells_nodes") or [],
    ):
        for r in lst:
            cid = clean_object_id(r.get("clean_id") or r.get("node_id"))
            if cid:
                known.add(cid)

    for lst in (
        ppa.get("top_high_loss_pipes") or [],
        ppa.get("all_high_loss_pipes") or [],
        ppa.get("top_high_velocity_pipes") or [],
        ppa.get("top_low_hazen_williams_c_pipes") or [],
        ppa.get("degraded_high_loss_pipes") or [],
        ppa.get("closed_pipes_sample") or [],
        ppa.get("table_pipes_records") or [],
    ):
        for p in lst:
            for k in ("clean_id", "pipe_id", "start_node", "end_node"):
                cid = clean_object_id(p.get(k))
                if cid:
                    known.add(cid)

    for lst in (
        pma.get("all_pumps_table") or [],
        pma.get("pumps") or [],
        pma.get("underloaded_pumps") or [],
        pma.get("overloaded_pumps") or [],
    ):
        for p in lst:
            for k in ("clean_id", "pump_id", "start_node", "end_node", "connected_out_pipe_id", "curve_id"):
                cid = clean_object_id(p.get(k))
                if cid:
                    known.add(cid)

    for lst in (vra.get("valves_table") or [], vra.get("sources_table") or [], vra.get("tanks_table") or []):
        for item in lst:
            for k in ("clean_id", "valve_id", "source_id", "tank_id", "start_node", "end_node"):
                cid = clean_object_id(item.get(k))
                if cid:
                    known.add(cid)

    for k in (charts.get("node_props") or {}).keys():
        cid = clean_object_id(k)
        if cid:
            known.add(cid)
    for k in (charts.get("pipe_props") or {}).keys():
        cid = clean_object_id(k)
        if cid:
            known.add(cid)

    return known


_KIND_PREFIX_MAP = {
    "node_": "node",
    "ju": "node",
    "pipe_": "pipe",
    "pi": "pipe",
    "pump_": "pump",
    "pu": "pump",
    "valve_": "valve",
    "va": "valve",
    "reserv_": "node",
    "re": "node",
    "tank_": "node",
    "ta": "node",
}


def _normalize_table_or_map_link(m: re.Match[str]) -> str:
    target = m.group(1).lower()
    prefix = (m.group(2) or "").lower()
    num_id = m.group(3)
    kind = _KIND_PREFIX_MAP.get(prefix)
    if target == "table" and kind:
        return f"(table:{kind}:{num_id})"
    return f"({target}:{num_id})"


def _fix_mixed_script_word(m: re.Match[str]) -> str:
    w = m.group(0)
    if w in _ALLOWED_MIXED_TOKENS:
        return w
    # Если преобладает кириллица — переводим латинские гомоглифы в кириллицу
    cyr_cnt = sum(1 for ch in w if "А" <= ch <= "я" or ch in "Ёё")
    lat_cnt = sum(1 for ch in w if "A" <= ch <= "z")
    if cyr_cnt >= lat_cnt:
        return w.translate(_LATIN_TO_CYR_HOMOGLYPHS)
    return w


def sanitize_ai_report_text(raw_text: str, facts: dict[str, Any] | None = None) -> str:
    """Устраняет артефакты и типичные ошибки локальной LLM (Qwen 3.5-4B / 7B):
    1. Разворачивает утекшие сырые HTML-теги (<button ...>, <br>) в чистый Markdown;
    2. Нормализует интерактивные ссылки и убирает обратные кавычки вокруг них;
    3. Убирает дублирование ID и утечки шаблонов (`#ID`, `Node.cs`, snake_case переменные);
    4. Исправляет смешанную кириллицу/латиницу (`НАПORA` -> `НАПОРА`), сырой LaTeX (`$...$`),
       редакцию `СП 31.13330.2012` -> `СП 31.13330.2021`, термин `BEP` -> `оптимальная зона`,
       и подмену `м вод. ст.` на кПа/бар.
    """
    if not raw_text:
        return ""
    text = raw_text

    # 0. Разворачиваем утекшие сырые HTML-кнопки
    def _unwrap_raw_button(m: re.Match[str]) -> str:
        attrs = m.group(1) or ""
        inner = re.sub(r"<[^>]+>", "", m.group(2) or "").strip()
        m_scroll = re.search(
            r"scrollToTableRow\(\s*['\"](node|pipe|pump|valve)['\"]\s*,\s*['\"]#?([A-Za-z_]*\d+)['\"]\s*\)",
            attrs,
            flags=re.IGNORECASE,
        )
        if m_scroll:
            kind = m_scroll.group(1).lower()
            cid = clean_object_id(m_scroll.group(2))
            return f"[{inner or '#' + cid}](table:{kind}:{cid})"
        m_tbl = re.search(r"data-table-id=['\"]#?([A-Za-z_]*\d+)['\"]", attrs, flags=re.IGNORECASE)
        if m_tbl:
            cid = clean_object_id(m_tbl.group(1))
            return f"[{inner or '#' + cid}](table:{cid})"
        m_map = re.search(r"data-map-id=['\"]#?([A-Za-z_]*\d+)['\"]", attrs, flags=re.IGNORECASE)
        if m_map:
            cid = clean_object_id(m_map.group(1))
            return f"[{inner or '#' + cid}](map:{cid})"
        m_inner_id = re.search(r"#?(\d{2,})", inner)
        if m_inner_id:
            cid = m_inner_id.group(1)
            return f"[#{cid}](table:{cid})"
        return inner

    text = re.sub(r"<button\b([^>]*)>(.*?)</button>", _unwrap_raw_button, text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)

    # 1. Снимаем обратные кавычки вокруг markdown-ссылок и префиксных ID
    text = re.sub(r"`+\s*(\[[^\]]+\]\((?:table|map|filter):[^)]+\))\s*`+", r"\1", text)
    text = re.sub(
        r"`+\s*#?(node_|pipe_|pump_|valve_|reserv_|tank_|Ju|Pi|Pu|Va|Re|Ta)(\d{3,})\s*`+",
        lambda m: f"[#{m.group(2)}](table:{_KIND_PREFIX_MAP.get(m.group(1).lower(), 'node')}:{m.group(2)})",
        text,
        flags=re.IGNORECASE,
    )

    # 2. Нормализуем префиксы внутри (table:...) / (map:...)
    text = re.sub(
        r"\((table|map):#?(node_|pipe_|pump_|valve_|reserv_|tank_|ju|pi|pu|va|re|ta|[ceputvk])?(\d+)\)",
        _normalize_table_or_map_link,
        text,
        flags=re.IGNORECASE,
    )

    # 3. Устраняем дублирование ID
    text = re.sub(
        r"#?(\d{2,})\s+\[(?:объект|узел|труба|участок|насос|агрегат|клапан)?\s*#?\1\]\((table|map):((?:node|pipe|pump|valve):)?\1\)",
        r"[#\1](\2:\3\1)",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"#(\d{2,})\s+(?:объект|узел|труба|участок|насос|агрегат)\s+#\1\b",
        r"#\1",
        text,
        flags=re.IGNORECASE,
    )

    # 4. Псевдоссылки без URL и пустые плейсхолдеры #ID
    text = re.sub(
        r"\[((?:РЧВ|источник|скважина|узел|труба|участок|насос|клапан)\s+#?\d+)\](?!\()",
        r"\1",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s*\(?\b(?:участк[ауеов]|узл[ауеов]|насос[ауеов]|объект[ауеов])?\s*#ID\b\)?", "", text)
    text = re.sub(r"\((?:table|map):ID\)", "", text)

    # 5. Убираем галлюцинации исходников .cs и выдуманных кнопок
    text = re.sub(r"`?\b(?:Node|Pipe|Pump|Valve|Tank|Network|Graph)\.cs\b`?", "слое модели .digWater / Report.json", text)
    text = re.sub(
        r"кнопк[ауеой]\s+[«\"']Восстановить гидравлическую связность[»\"']",
        "проверку статуса секущих задвижек и отметок Z в модели ПК «Аквабит»",
        text,
        flags=re.IGNORECASE,
    )

    # 6. Заменяем утекшие внутренние переменные кода на человекочитаемые термины
    for var_name, ru_label in _INTERNAL_VAR_REPLACEMENTS.items():
        text = re.sub(rf"`?\b{re.escape(var_name)}\b`?", ru_label, text)

    # 7. Редакция СП 31.13330.2012 -> СП 31.13330.2021 и терминология (оптимальная зона вместо BEP)
    text = re.sub(r"СП\s*31\.13330\.2012", "СП 31.13330.2021", text)
    text = re.sub(
        r"Безопасн[а-яё]+\s+Эксплуатационн[а-яё]+\s+(?:Подач[а-яё]+|Порог[а-яё]*|Предел[а-яё]*)",
        "оптимальная зона КПД насоса",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"зоны\s+BEP", "оптимальной зоны", text, flags=re.IGNORECASE)
    text = re.sub(r"зоне\s+BEP", "оптимальной зоне", text, flags=re.IGNORECASE)
    text = re.sub(r"зону\s+BEP", "оптимальную зону", text, flags=re.IGNORECASE)
    text = re.sub(r"точк[иеуа]\s+BEP", "оптимальной рабочей точки", text, flags=re.IGNORECASE)
    text = re.sub(r"\(BEP\)", "(оптимальная зона)", text, flags=re.IGNORECASE)
    text = text.replace("потерями давления", "потерями напора")
    text = text.replace("потери давления", "потери напора")

    # 8. Опечатки смешения латиницы и кириллицы (НАПORA -> НАПОРА) вне блока [SELECTED_DASHBOARDS]
    dash_split = text.split("[SELECTED_DASHBOARDS]", 1)
    body = _MIXED_SCRIPT_WORD_RE.sub(_fix_mixed_script_word, dash_split[0])
    text = body + ("[SELECTED_DASHBOARDS]" + dash_split[1] if len(dash_split) == 2 else "")

    # 9. Подмена м вод. ст. на кПа/бар
    text = re.sub(
        r"([-+]?\d+(?:[.,]\d+)?)\s*кПа\s*\(\s*([-+]?\d+(?:[.,]\d+)?)\s*бар\s*\)",
        lambda m: f"{round(float(m.group(2).replace(',', '.')) * 10.0, 2)} м вод. ст.",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\(\s*эквивалент\s+[-+]?\d+(?:[.,]\d+)?\s*(?:бар|кПа|МПа)\s*\)", "", text, flags=re.IGNORECASE)

    # 10. Устаревшая фраза про аккумуляцию разницы подачи и потребления в РЧВ
    text = re.sub(
        r"Разница между подачей насосов и потреблением сети аккумулируется в резервуарах чистой воды\s*\(РЧВ\)\s*и компенсирует часы максимального водоразбора\.?",
        (
            "Разница между суммарной подачей насосов и водопотреблением абонентов определяется многоступенчатой "
            "перекачкой (1-й подъём -> РЧВ -> сетевые НС) и эксплуатационными потерями воды (физические утечки "
            "и коммерческие потери), тогда как РЧВ сглаживают внутрисуточную часовую неравномерность (СП 31.13330.2021, п. 12.1–12.5)."
        ),
        text,
        flags=re.IGNORECASE,
    )

    return text


def _collect_node_pressures_from_facts(facts: dict[str, Any]) -> dict[str, dict[str, Any]]:
    nodes_map: dict[str, dict[str, Any]] = {}
    pa = facts.get("pressure_analysis") or {}
    charts = facts.get("chart_payload") or {}

    for lst in (
        pa.get("worst_deficit_nodes") or [],
        pa.get("all_deficit_nodes") or [],
        pa.get("top_critical_nodes") or [],
        pa.get("worst_data_error_nodes") or [],
        pa.get("top_excess_nodes") or [],
        pa.get("shutoff_wells_nodes") or [],
    ):
        for r in lst:
            cid = clean_object_id(r.get("clean_id") or r.get("node_id"))
            if not cid:
                continue
            p_min = r.get("free_pressure_min_m")
            if p_min is None:
                p_min = r.get("pressure_min_m")
            if p_min is None:
                p_min = r.get("p_min")
            nodes_map[cid] = {
                "p_min": float(p_min) if isinstance(p_min, (int, float)) else None,
                "p_req": r.get("required_pressure_m"),
                "floors": r.get("floors"),
                "name": r.get("name") or "",
            }

    for k, props in (charts.get("node_props") or {}).items():
        cid = clean_object_id(k)
        if cid and cid not in nodes_map and isinstance(props, dict):
            p_min = props.get("p_min")
            nodes_map[cid] = {
                "p_min": float(p_min) if isinstance(p_min, (int, float)) else None,
                "p_req": props.get("req"),
                "floors": props.get("floors"),
                "name": props.get("name") or "",
            }
    return nodes_map


def _collect_reserve_pumps_from_facts(facts: dict[str, Any]) -> set[str]:
    reserve: set[str] = set()
    pma = facts.get("pumps_analysis") or {}
    for lst in (pma.get("all_pumps_table") or [], pma.get("pumps") or []):
        for p in lst:
            cid = clean_object_id(p.get("clean_id") or p.get("pump_id"))
            if not cid:
                continue
            q_w = p.get("q_working_m3_h")
            is_act = p.get("active")
            if (is_act is False) or (isinstance(q_w, (int, float)) and q_w <= 0.001):
                reserve.add(cid)
    return reserve


def _collect_small_pipes_from_facts(facts: dict[str, Any], max_d_mm: float = 50.0) -> dict[str, float]:
    small: dict[str, float] = {}
    ppa = facts.get("pipes_analysis") or {}
    for lst in (
        ppa.get("top_high_loss_pipes") or [],
        ppa.get("all_high_loss_pipes") or [],
        ppa.get("table_pipes_records") or [],
    ):
        for p in lst:
            cid = clean_object_id(p.get("clean_id") or p.get("pipe_id"))
            d = p.get("diameter_mm")
            if cid and isinstance(d, (int, float)) and 0 < d <= max_d_mm:
                small[cid] = float(d)
    return small


def validate_ai_report_against_facts(
    ai_text: str,
    facts: dict[str, Any],
    *,
    finish_reason: str | None = None,
) -> dict[str, Any]:
    """Проверяет сгенерированный ИИ-отчёт на соответствие фактам модели, физическим инвариантам,
    редакции СП 31.13330.2021 и чистоте оформления.
    """
    raw_text = ai_text or ""
    base_text = re.sub(
        r"\n*###\s+Примечание верификатора\b[\s\S]*?(?=\n*\[SELECTED_DASHBOARDS\]|\Z)",
        "",
        raw_text,
    ).rstrip()
    # Основной текст отчёта (без JSON-хвоста [SELECTED_DASHBOARDS])
    report_body = base_text.split("[SELECTED_DASHBOARDS]", 1)[0].strip()

    known_ids = collect_known_model_ids(facts)
    mentioned_ids = set(re.findall(r"(?:#|table:(?:(?:node|pipe|pump|valve):)?|map:)(\d{3,})\b", report_body))

    valid_mentioned = mentioned_ids & known_ids if known_ids else mentioned_ids
    hallucinated_ids = sorted(mentioned_ids - known_ids) if known_ids else []
    id_precision = round(len(valid_mentioned) / len(mentioned_ids), 4) if mentioned_ids else 1.0

    issues: list[str] = []
    violations: list[dict[str, Any]] = []
    verifier_notes: list[str] = []

    if hallucinated_ids:
        msg = f"Обнаружены отсутствующие в модели ID: {', '.join('#' + x for x in hallucinated_ids[:5])}"
        issues.append(msg)
        violations.append({"type": "HALLUCINATED_OBJECT_ID", "severity": "critical", "ids": hallucinated_ids[:10], "message": msg})
        verifier_notes.append(f"Исключить неподтверждённые ID из модели: {', '.join('#' + x for x in hallucinated_ids[:5])}.")

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", report_body) if s.strip()]
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", report_body) if p.strip()]

    # 1. Дефицит напора при P_своб >= 0 НЕ ЯВЛЯЕТСЯ вакуумом / кавитацией
    nodes_map = _collect_node_pressures_from_facts(facts)
    negated_vac_re = re.compile(
        r"(?:не\s+(?:является\s+|вызывает\s+)?вакуум|а\s+не\s+вакуум|вакуум[ау]?(?:\s+[а-яё\-]+){0,4}\s+нет|нет\s+(?:[а-яё\-]+\s+){0,3}вакуум|без\s+вакуум|отсутствует\s+вакуум|не\s+наблюдается\s+вакуум|запрещено\s+называть)",
        flags=re.IGNORECASE,
    )
    vac_claim_re = re.compile(r"\b(?:вакуум[а-яё]*|кавитац[а-яё]*|разрыв[а-яё]*\s+стру[ией])\b", flags=re.IGNORECASE)

    seen_false_vac: set[str] = set()
    for sent in sentences:
        if not vac_claim_re.search(sent) or negated_vac_re.search(sent):
            continue
        sent_ids = set(re.findall(r"(?:#|table:(?:(?:node|pipe|pump|valve):)?|map:)(\d{3,})\b", sent))
        for cid in sent_ids:
            info = nodes_map.get(cid)
            if info and info.get("p_min") is not None and info["p_min"] >= 0.0 and cid not in seen_false_vac:
                seen_false_vac.add(cid)
                p_min = info["p_min"]
                p_req = info.get("p_req")
                req_part = f" при требуемом Pтреб = {p_req} м" if p_req is not None else ""
                msg = (
                    f"Ложное утверждение о вакууме/кавитации в узле #{cid}: фактический свободный напор "
                    f"положительный (Pсвоб = +{p_min:.2f} м{req_part}), это дефицит напора по этажности (СП 31.13330.2021 п. 5.11)."
                )
                issues.append(msg)
                violations.append({"type": "FALSE_VACUUM_ON_POSITIVE_PRESSURE", "severity": "critical", "object_id": cid, "p_min_m": p_min, "message": msg})
                verifier_notes.append(msg)

    # 2. Физический вакуум в воде не может быть ниже -10 м вод. ст.
    for sent in sentences:
        m_neg = re.search(r"(-\d{2,}(?:[.,]\d+)?)\s*м(?:\s*вод\.?\s*ст\.?)?", sent)
        if m_neg:
            val = float(m_neg.group(1).replace(",", "."))
            if val < -10.5 and vac_claim_re.search(sent) and not negated_vac_re.search(sent) and not re.search(r"артефакт|dda|ошибк|отметк|не\s+может\s+превышать", sent, flags=re.IGNORECASE):
                msg = (
                    f"Физически невозможный вакуум ({val:.1f} м вод. ст.): физический предел вакуума в воде -10 м; "
                    "значения ниже -10 м являются расчётным артефактом DDA (отсечённый узел или ошибка отметки Z)."
                )
                issues.append(msg)
                violations.append({"type": "IMPOSSIBLE_PHYSICAL_VACUUM", "severity": "high", "value_m": val, "message": msg})
                verifier_notes.append(msg)
                break

    # 3. Запрет дросселирования на всасывающей линии насоса
    if re.search(r"(?:прикрыть|дросселир[а-яё]*|установить\s+(?:клапан|prv|регулятор))[^.\n]{0,55}(?:на\s+всас|перед\s+насос|на\s+входе\s+насос)", report_body, flags=re.IGNORECASE):
        msg = "Нарушение гидравлики НС: дросселирование/PRV допускается только на напорной линии ПОСЛЕ насоса, а не на всасывании (СП 31.13330.2021 п. 10.7)."
        issues.append(msg)
        violations.append({"type": "SUCTION_THROTTLING_VIOLATION", "severity": "critical", "message": msg})
        verifier_notes.append(msg)

    # 4. НОВОЕ: Запрет дросселирования для НЕДОГРУЖЕННЫХ насосов (< 75% Q_ном)
    negated_throttle_re = re.compile(r"(?:(?:не\s+допускает|запрещен|противопоказан|не\s+следует|нельзя)[^.\n]{0,35}(?:дроссел|прикры)|(?:дросселир[а-яё]*|прикрыт[а-яё]*)[^.\n]{0,35}(?:не\s+допускает|запрещен|противопоказан|не\s+рекоменд|нельзя))", flags=re.IGNORECASE)
    for sent in sentences:
        if re.search(r"\b(?:недогрузк|недогружен|левее\s+(?:оптимальн|зоны\s+bep)|мал[а-яё]+\s+подач)", sent, flags=re.IGNORECASE):
            if re.search(r"\b(?:дросселир[а-яё]*|прикрыт[а-яё]*\s+задвижк)", sent, flags=re.IGNORECASE) and not negated_throttle_re.search(sent):
                msg = "Физическая ошибка: предложено дросселирование для недогруженного насоса (дросселирование ещё больше снижает подачу; требуется разгрузка коллектора или ЧРП по СП 31.13330.2021 п. 10.7)."
                issues.append(msg)
                violations.append({"type": "UNDERLOAD_THROTTLING_VIOLATION", "severity": "critical", "excerpt": sent[:160], "message": msg})
                verifier_notes.append(msg)
                break

    # 5. НОВОЕ: Запрет установки PRV / редуктора для устранения ДЕФИЦИТА напора
    negated_prv_re = re.compile(r"(?:не\s+примен|запрещен|нельзя|не\s+устраня|не\s+реша)[^.\n]{0,35}(?:редуктор|prv|регулятор[а-яё]*\s+давлен)", flags=re.IGNORECASE)
    for sent in sentences:
        if re.search(r"\b(?:дефицит[а-яё]*|нехватк[а-яё]*|пониженн[а-яё]*)\s+(?:свободн[а-яё]*\s+)?напор", sent, flags=re.IGNORECASE):
            if not re.search(r"\b(?:избыт|превыш|более\s+60|>\s*60)", sent, flags=re.IGNORECASE):
                if re.search(r"\b(?:редуктор[а-яё]*|prv|регулятор[а-яё]*\s+давления\s+«?после\s+себя»?)", sent, flags=re.IGNORECASE) and not negated_prv_re.search(sent):
                    msg = "Физическая ошибка: предложен редуктор давления (PRV) для устранения дефицита напора (PRV снижает давление при избытке > 60 м по п. 5.13; при дефиците требуется ПНС по п. 5.11 или усиление сети)."
                    issues.append(msg)
                    violations.append({"type": "PRV_ON_PRESSURE_DEFICIT", "severity": "critical", "excerpt": sent[:160], "message": msg})
                    verifier_notes.append(msg)
                    break

    # 6. НОВОЕ: Называть трубу D <= 50 мм «магистральным водопроводом»
    small_pipes = _collect_small_pipes_from_facts(facts)
    for sent in sentences:
        if re.search(r"\bмагистрал[ььиюя]", sent, flags=re.IGNORECASE) and not re.search(r"не\s+(?:является\s+)?магистрал", sent, flags=re.IGNORECASE):
            m_small_d = re.search(r"\bD\s*=\s*(15|20|25|32|40|50)(?:[.,]0)?\s*мм\b", sent, flags=re.IGNORECASE)
            small_id_hit = [cid for cid in re.findall(r"#(\d{3,})\b", sent) if cid in small_pipes]
            if m_small_d or small_id_hit:
                msg = "Терминологическая/инженерная ошибка: участок диаметром D <= 50 мм назван «магистралью» (по СП 31.13330.2021 п. 11.11 это домовой ввод / локальный отвод)."
                issues.append(msg)
                violations.append({"type": "SMALL_PIPE_CALLED_MAIN", "severity": "medium", "excerpt": sent[:160], "message": msg})
                break

    # 7. НОВОЕ: Ошибка формулы минимального напора (10 + 4*n вместо 10 + 4*(n-1))
    if re.search(r"10\s*\+\s*4\s*[*·×]\s*n\b(?!\s*-\s*1)", report_body, flags=re.IGNORECASE):
        msg = "Ошибка формулы СП 31.13330.2021 п. 5.11: указано 10 + 4*n вместо 10 + 4*(n - 1)."
        issues.append(msg)
        violations.append({"type": "WRONG_PMIN_FORMULA", "severity": "high", "message": msg})
        verifier_notes.append(msg)

    # 8. НОВОЕ: Устаревшая редакция СП 31.13330.2012
    old_2012_hits = re.findall(r"СП\s*31\.13330\.2012", report_body)
    if old_2012_hits:
        msg = f"Использована устаревшая редакция СП 31.13330.2012 ({len(old_2012_hits)} раз) вместо актуальной СП 31.13330.2021."
        issues.append(msg)
        violations.append({"type": "OUTDATED_NORM_2012", "severity": "high", "count": len(old_2012_hits), "message": msg})

    # 9. НОВОЕ: Утечки snake_case переменных кода, смешанной кириллицы/латиницы, сырого LaTeX и обрыва текста
    leaked_vars = sorted(set(m.group(0) for m in _LEAKED_SNAKE_RE.finditer(report_body)))
    if leaked_vars:
        msg = f"Утечка внутренних имён переменных кода в текст отчёта: {', '.join(leaked_vars[:6])}"
        issues.append(msg)
        violations.append({"type": "LEAKED_INTERNAL_VARIABLE", "severity": "medium", "vars": leaked_vars[:10], "message": msg})

    mixed_words = sorted({
        m.group(0) for m in _MIXED_SCRIPT_WORD_RE.finditer(report_body)
        if m.group(0) not in _ALLOWED_MIXED_TOKENS
    })
    if mixed_words:
        msg = f"Опечатки смешения кириллицы и латиницы: {', '.join(mixed_words[:5])}"
        issues.append(msg)
        violations.append({"type": "MIXED_SCRIPT_TYPO", "severity": "low", "words": mixed_words[:10], "message": msg})

    raw_latex_hits = re.findall(r"\$[^$\n]{1,80}\$", report_body)
    if raw_latex_hits:
        msg = f"Сырой LaTeX в тексте отчёта ({len(raw_latex_hits)} фрагм.): {', '.join(raw_latex_hits[:3])}"
        issues.append(msg)
        violations.append({"type": "RAW_LATEX_LEAK", "severity": "low", "count": len(raw_latex_hits), "message": msg})

    is_truncated = (
        (finish_reason is not None and str(finish_reason).lower() == "length")
        or (len(report_body) > 200 and "[SELECTED_DASHBOARDS]" not in base_text and not re.search(r"[.!?»)\]]\s*$", report_body))
    )
    if is_truncated:
        msg = "Отчёт оборван на полуслове (достигнут лимит max_tokens или отсутствует завершающий блок [SELECTED_DASHBOARDS])."
        issues.append(msg)
        violations.append({"type": "TRUNCATED_REPORT", "severity": "high", "message": msg})

    # 10. Ложная диагностика резервного насоса (Q=0) как неисправного
    reserve_pumps = _collect_reserve_pumps_from_facts(facts)
    if reserve_pumps:
        for sent in sentences:
            if re.search(r"(?:неисправн|сломан|поломк|вышел\s+из\s+строя|авари[яй]\s+насос)", sent, flags=re.IGNORECASE) and "резерв" not in sent.lower():
                for cid in re.findall(r"(?:#|table:(?:pump:)?|map:)(\d{3,})\b", sent):
                    if cid in reserve_pumps:
                        msg = f"Насос #{cid} имеет Q = 0 м³/ч и относится к штатному холодному резерву по СП 31.13330.2021 п. 10.3 (Таблица 23)."
                        issues.append(msg)
                        violations.append({"type": "FALSE_RESERVE_PUMP_FAULT", "severity": "high", "object_id": cid, "message": msg})
                        verifier_notes.append(msg)

    # 11. Устаревшая ошибка про РЧВ, .cs и запрещённые единицы
    if re.search(r"Разница между подачей насосов и потреблением сети аккумулируется в резервуарах", report_body, flags=re.IGNORECASE):
        msg = "Некорректный вывод по суточному балансу: разница объясняется многоступенчатой перекачкой и потерями воды, а не аккумуляцией в РЧВ."
        issues.append(msg)
        violations.append({"type": "RCHV_WATER_LOSS_ERROR", "severity": "medium", "message": msg})

    if re.search(r"\b(?:Node|Pipe|Pump|Valve|Tank)\.cs\b", report_body):
        msg = "Галлюцинация исходных файлов C# (.cs)"
        issues.append(msg)
        violations.append({"type": "HALLUCINATED_CODE_OR_UI", "severity": "medium", "message": msg})

    if re.search(r"\b(?:кПа|МПа)\b", report_body):
        msg = "Несанкционированный перевод единиц давления в кПа/МПа вместо м вод. ст."
        issues.append(msg)
        violations.append({"type": "FORBIDDEN_PRESSURE_UNITS", "severity": "medium", "message": msg})

    if "Безопасная Эксплуатационная Подача" in report_body:
        msg = "Неверная расшифровка аббревиатуры BEP"
        issues.append(msg)
        violations.append({"type": "WRONG_BEP_EXPANSION", "severity": "medium", "message": msg})

    sp_citations = re.findall(
        r"(?:СП\s*31\.13330(?:\.\d{4})?|п\.\s*(?:4\.3|5\.11|5\.12|5\.13|7\.\d+|10\.3|10\.7|11\.5|11\.11|11\.21|11\.38|12\.[1-5]))",
        report_body,
    )

    corrected_text = sanitize_ai_report_text(base_text, facts)
    if verifier_notes:
        note_block = "\n\n### Примечание верификатора (автоматическая проверка физических инвариантов)\n" + "\n".join(
            f"- {n}" for n in verifier_notes
        )
        m_dash = re.search(r"\n*\[SELECTED_DASHBOARDS\]", corrected_text)
        if m_dash:
            pos = m_dash.start()
            corrected_text = corrected_text[:pos].rstrip() + note_block + "\n\n" + corrected_text[pos:].lstrip()
        else:
            corrected_text = corrected_text.rstrip() + note_block

    return {
        "is_valid": len(issues) == 0,
        "id_precision": id_precision,
        "mentioned_ids_count": len(mentioned_ids),
        "hallucinated_ids": hallucinated_ids,
        "normative_citations_count": len(sp_citations),
        "normative_citations": sorted(set(sp_citations)),
        "issues": issues,
        "violations": violations,
        "corrected_text": corrected_text,
    }


def build_self_correction_prompt(ai_text: str, validation_result: dict[str, Any]) -> str:
    """Формирует компактный промпт для 1-шаговой самокоррекции локальной LLM по списку выявленных нарушений."""
    issues = validation_result.get("issues") or []
    bullet_issues = "\n".join(f"- {iss}" for iss in issues[:8])
    return (
        "Исправь ТОЛЬКО перечисленные ниже фактические, нормативные и физические ошибки в инженерном отчёте, "
        "сохранив 5 разделов, интерактивные ссылки `#ID` / `[...](filter:...)` и завершающий JSON-блок `[SELECTED_DASHBOARDS]`. "
        "Используй строго СП 31.13330.2021, без LaTeX `$...$` и без технических переменных snake_case:\n"
        f"{bullet_issues}\n\n"
        "ИСХОДНЫЙ ТЕКСТ ОТЧЁТА ДЛЯ ИСПРАВЛЕНИЯ:\n"
        f"{ai_text}"
    )
