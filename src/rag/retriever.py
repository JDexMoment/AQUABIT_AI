"""Последовательный Ontology-Grounded GraphRAG и гибридный ретривер СП 31.13330.2021 в Qdrant."""
from __future__ import annotations
import os
from pathlib import Path
from typing import Any, Callable
from processing.identifiers import clean_object_id
from rag.ingest import (
    COLLECTION_NAME,
    TARGET_DOC_NAME,
    TARGET_DOC_VERSION,
    compute_dense_embedding,
    ingest_sp31_into_qdrant,
)


def _cosine_sim(v1: list[float], v2: list[float]) -> float:
    return sum(a * b for a, b in zip(v1, v2))


# Детерминированный справочник связи «Правило онтологии -> Нормы СП 31.13330.2021 + физические инварианты».
# Именно этот слой превращает параллельный RAG в последовательный Ontology-Grounded GraphRAG:
# онтология формирует диагноз и графовую цепочку -> драйвит точечный запрос в Qdrant -> накладывает физические ограничения.
DIAGNOSIS_GRAPH_RULES: dict[str, dict[str, Any]] = {
    "R01_SHUTOFF_WELL_NEGATIVE_PRESSURE": {
        "applies_to": "pump",
        "clauses": ["10.3"],
        "query": "резервные агрегаты Таблица 23 холодный резерв отключенный насос Q=0 п. 10.3",
        "allowed_actions": [
            "Зафиксировать агрегат как нормативный холодный резерв (СП 31.13330.2021 п. 10.3, Таблица 23)",
            "При необходимости ввода в работу проверить статус в модели и открытость секущей задвижки",
        ],
        "forbidden_actions": [
            "Не называть резервный насос с Q=0 аварийным или неисправным",
        ],
    },
    "R02_EXTREME_DATA_ERROR_PRESSURE": {
        "applies_to": "node",
        "clauses": ["5.11"],
        "query": "минимальный свободный напор артефакт отрицательного давления отметка земли Z п. 5.11",
        "allowed_actions": [
            "Проверить геодезическую отметку Z узла в модели ПК «Аквабит»",
            "Проверить статус смежных секущих задвижек (открыть перекрытый подводящий участок)",
            "Пояснить, что давление ниже -10 м вод. ст. — математический артефакт DDA-расчета, а не физический вакуум",
        ],
        "forbidden_actions": [
            "Не называть давление ниже -10 м реальным физическим вакуумом или кавитацией без указания на артефакт DDA",
            "Не предлагать регулятор давления (PRV / редуктор) при отрицательном давлении",
        ],
    },
    "R03_REQUIRED_PRESSURE_DEFICIT": {
        "applies_to": "node",
        "clauses": ["5.11", "11.5"],
        "query": "минимальный свободный напор этажность 10 + 4*(n-1) местные ПНС п. 5.11",
        "formula_hint": "P_min = 10 + 4 * (n - 1) м вод. ст. (1 эт. — 10 м, +4 м на каждый последующий этаж).",
        "allowed_actions": [
            "Предусмотреть локальную повысительную насосную станцию (ПНС) для многоэтажной застройки (п. 5.11)",
            "Увеличить диаметр лимитирующих подводящих участков или выполнить закольцовку сети (п. 11.5)",
        ],
        "forbidden_actions": [
            "Запрещено предлагать регулятор давления (PRV / редуктор) или дросселирование для устранения дефицита напора",
            "Запрещено называть дефицит при P_своб > 0 вакуумом или кавитацией",
        ],
    },
    "R04_HIGH_VELOCITY_BOTTLENECK": {
        "applies_to": "pipe",
        "clauses": ["11.38", "11.11"],
        "query": "гидравлический расчет скорости движения воды потери напора диаметр 100 мм п. 11.38 п. 11.11",
        "allowed_actions": [
            "Различать удельный уклон i (м/км) и фактическую потерю напора Δh = i * L / 1000 (м)",
            "Для труб D <= 50 мм указывать роль «домовой ввод / отвод» (не магистраль) и проверять расчётный расход",
            "Для магистралей D >= 100 мм рассмотреть перекладку на больший диаметр или дублирующую нитку (скорость 0.5–1.5 м/с)",
        ],
        "forbidden_actions": [
            "Запрещено называть трубу диаметром D <= 50 мм магистральным водопроводом",
        ],
    },
    "R05_LOW_VELOCITY_PIPES": {
        "applies_to": "pipe",
        "clauses": ["11.5", "11.11"],
        "query": "кольцевые сети тупиковые линии застой воды малые скорости п. 11.5",
        "allowed_actions": [
            "Провести ревизию тупиковых веток и рассмотреть закольцовку или плановую промывку (п. 11.5)",
            "Проверить актуальность заданных диаметров и перераспределение потоков",
        ],
        "forbidden_actions": [],
    },
    "R06_BOOSTER_PUMP_UNDERLOAD_VALVE_CHECK": {
        "applies_to": "pump",
        "clauses": ["10.7"],
        "query": "подбор насосов оптимальная зона КПД недогрузка ЧРП разгрузка коллектора п. 10.7",
        "allowed_actions": [
            "Проверить прикрытые/перекрытые задвижки и высокое сопротивление на отходящих водоводах за коллектором",
            "Применить частотное регулирование (ЧРП) или подобрать агрегат меньшей номинальной подачи (п. 10.7)",
        ],
        "forbidden_actions": [
            "Запрещено предлагать дросселирование (прикрытие задвижки) для недогруженного насоса — это ещё сильнее снизит подачу!",
            "Запрещено дросселирование на всасывающей линии насоса",
        ],
    },
    "R07_BOREHOLE_PUMP_UNDERLOAD": {
        "applies_to": "pump",
        "clauses": ["10.7", "10.3"],
        "query": "скважинный насос недогрузка противодавление коллектора ЧРП подбор агрегата п. 10.7",
        "allowed_actions": [
            "Разгрузить сборный коллектор 1-го подъёма и проверить отходящие водоводы",
            "Проверить соответствие характеристики Q-H геодезическому подъёму и рассмотреть ЧРП / замену агрегата (п. 10.7)",
        ],
        "forbidden_actions": [
            "Запрещено предлагать дросселирование задвижки для недогруженного скважинного насоса",
        ],
    },
    "R08_PUMP_OVERLOAD_OUTLET_REGULATION": {
        "applies_to": "pump",
        "clauses": ["10.7"],
        "query": "перегрузка насоса правее оптимальной зоны ЧРП дросселирование на напорной линии п. 10.7",
        "allowed_actions": [
            "Снизить частоту вращения агрегата через ЧРП (приоритетная энергоэффективная мера, п. 10.7)",
            "Как временную меру — подрегулировать (дросселировать) задвижку строго на НАПОРНОЙ линии ПОСЛЕ насоса",
        ],
        "forbidden_actions": [
            "Запрещено дросселировать или ставить клапан на всасывающей линии ДО насоса (риск кавитации)",
        ],
    },
    "R10_BOREHOLE_PUMP_WELLHEAD": {
        "applies_to": "pump",
        "clauses": ["10.3"],
        "query": "скважинные насосы первого подъема резервные агрегаты Таблица 23 п. 10.3",
        "allowed_actions": ["Учитывать подпор 1-го подъёма от отметки источника и наличие резерва (п. 10.3)"],
        "forbidden_actions": [],
    },
    "R11_HAZEN_WILLIAMS_DEGRADATION": {
        "applies_to": "pipe",
        "clauses": ["11.38"],
        "query": "шероховатость Хейзен-Уильямс потери напора зарастание санация п. 11.38",
        "allowed_actions": [
            "При C < 30 на коротком участке проверить исходные данные (опечатка ввода или имитация прикрытой задвижки)",
            "При подтверждённом зарастании (C = 50–79) запланировать санацию или перекладку участка (п. 11.38)",
        ],
        "forbidden_actions": [],
    },
    "R12_DIURNAL_HYDROGRAPH_IMBALANCE": {
        "applies_to": "tank",
        "clauses": ["12.1"],
        "query": "РЧВ регулирующий объем суточный баланс многоступенчатая перекачка потери воды п. 12.1",
        "allowed_actions": [
            "Разделять подачу 1-го подъёма и повторную перекачку сетевых НС 2/3-го подъёма",
            "Указывать, что РЧВ сглаживают внутрисуточную часовую неравномерность (п. 12.1–12.5)",
        ],
        "forbidden_actions": [
            "Не утверждать, что суточный избыток подачи насосов над потреблением полностью «аккумулируется в РЧВ»",
        ],
    },
    "R14_VALVES_AND_TANKS_REGULATION": {
        "applies_to": "valve",
        "clauses": ["5.13", "12.1"],
        "query": "регулирующие клапаны PRV PSV уставка емкости РЧВ п. 5.13 п. 12.1",
        "allowed_actions": [
            "Проверить уставки регулирующих клапанов (PRV/PSV) и диапазон сработки уровней РЧВ",
        ],
        "forbidden_actions": [],
    },
    "R15_CLOSED_GATE_VALVE_PIPE": {
        "applies_to": "pipe",
        "clauses": ["11.5"],
        "query": "перекрытые задвижки кольцевые сети нулевой расход п. 11.5",
        "allowed_actions": [
            "Провести ревизию перекрытых задвижек (статус CLOSED) на предмет восстановления кольцевания в зонах депрессии (п. 11.5)",
        ],
        "forbidden_actions": [],
    },
    "R16_EXCESS_PRESSURE_OVER_60M": {
        "applies_to": "node",
        "clauses": ["5.13"],
        "query": "максимальный свободный напор не более 60 м регулятор давления PRV зонирование п. 5.13",
        "allowed_actions": [
            "Установить регуляторы давления «после себя» (PRV) на вводах или выполнить высотное зонирование сети (п. 5.13)",
            "Снизить уставку давления на ЧРП питающей НС при наличии запаса у диктующих абонентов",
        ],
        "forbidden_actions": [
            "Не предлагать повысительную насосную станцию (ПНС) в зоне избыточного напора",
        ],
    },
    "R17_REVERSE_FLOW_INSTABILITY": {
        "applies_to": "pipe",
        "clauses": ["11.38", "11.5"],
        "query": "реверс направления потока смена направления скорости гидравлический расчет п. 11.38",
        "allowed_actions": [
            "Проверить согласованность графиков переключения насосных станций и уровней РЧВ",
        ],
        "forbidden_actions": [],
    },
}


def find_sp31_document(search_roots: list[Path] | None = None) -> Path | None:
    """Автоматически ищет локальный файл СП 31.13330.2021 (приоритет редакции 2021 над 2012)."""
    env_path = os.environ.get("SP31_PDF_PATH")
    if env_path:
        p = Path(env_path)
        if p.exists() and p.is_file():
            return p

    project_root = Path(__file__).resolve().parents[2]
    roots = search_roots or [
        project_root / "data" / "norms",
        project_root / "data",
        project_root,
    ]
    # Строгий приоритет файлам 2021 года
    patterns_2021 = (
        "*31.13330*2021*.pdf",
        "*31.13330*2021*.md",
        "*31.13330*2021*.txt",
        "*СП*31*2021*.pdf",
    )
    patterns_fallback = (
        "*31.13330*.pdf",
        "*СП*31*.pdf",
        "*sp31*.pdf",
        "*31.13330*.md",
        "*31.13330*.txt",
    )
    for pat_group in (patterns_2021, patterns_fallback):
        for root in roots:
            if not root or not root.exists() or not root.is_dir():
                continue
            for pat in pat_group:
                hits = sorted(root.glob(pat))
                if hits:
                    # Если в fallback попались и 2021 и 2012 — берём не-2012
                    non_2012 = [h for h in hits if "2012" not in h.name]
                    return non_2012[0] if non_2012 else hits[0]
    return None


class QdrantNormativeRetriever:
    """Гибридный ретривер СП 31.13330.2021 на базе Qdrant (векторный поиск + фильтры doc_version/Applies_to/clause_id)."""

    def __init__(
        self,
        *,
        pdf_path: Path | str | None = None,
        qdrant_path: Path | str | None = None,
        qdrant_url: str | None = None,
        collection_name: str = COLLECTION_NAME,
        recreate: bool = False,
        strict_2021: bool = True,
        client: Any = None,
        embedding_fn: Callable[[str], list[float]] | None = None,
    ) -> None:
        self._embed = embedding_fn or compute_dense_embedding
        self.strict_2021 = strict_2021
        state = ingest_sp31_into_qdrant(
            pdf_path=pdf_path,
            qdrant_path=qdrant_path,
            qdrant_url=qdrant_url,
            collection_name=collection_name,
            client=client,
            recreate=recreate,
            strict_2021=strict_2021,
            embedding_fn=self._embed,
        )
        self.collection_name = collection_name
        self.qdrant_active: bool = state["qdrant_active"]
        self.reused_existing: bool = state.get("reused_existing", False)
        self.doc_version: str = state.get("doc_version", TARGET_DOC_VERSION)
        self.client: Any = state["client"]
        self.points: list[dict[str, Any]] = state["points"]

    def close(self) -> None:
        if self.client is not None and hasattr(self.client, "close"):
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None

    def _build_qdrant_filter(
        self,
        applies_to: str | None = None,
        clause_ids: list[str] | None = None,
    ) -> Any:
        try:
            from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue  # type: ignore[import-not-found]
            must: list[Any] = []
            if self.strict_2021:
                must.append(FieldCondition(key="doc_version", match=MatchValue(value=TARGET_DOC_VERSION)))
            if applies_to:
                must.append(FieldCondition(key="Applies_to", match=MatchValue(value=applies_to)))
            if clause_ids:
                must.append(FieldCondition(key="clause_id", match=MatchAny(any=list(clause_ids))))
            return Filter(must=must) if must else None
        except Exception:
            return None

    def search(
        self,
        query: str,
        *,
        applies_to: str | None = None,
        diag_code: str | None = None,
        clause_ids: list[str] | None = None,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        """Ищет релевантные пункты СП 31.13330.2021 в Qdrant с фильтрацией по версии, типу объекта и пунктам."""
        q_vec = self._embed(query)
        q_lower = query.lower().replace("ё", "е")

        qdrant_scores: dict[int, float] = {}
        qdrant_payloads: dict[int, dict[str, Any]] = {}
        if self.qdrant_active and self.client is not None:
            q_filter = self._build_qdrant_filter(applies_to=applies_to, clause_ids=clause_ids)
            try:
                if hasattr(self.client, "query_points"):
                    res = self.client.query_points(
                        collection_name=self.collection_name,
                        query=q_vec,
                        query_filter=q_filter,
                        limit=max(top_k * 4, 12),
                        with_payload=True,
                    )
                    for hit in getattr(res, "points", []):
                        hid = int(hit.id)
                        qdrant_scores[hid] = float(hit.score)
                        if isinstance(getattr(hit, "payload", None), dict):
                            qdrant_payloads[hid] = hit.payload
                elif hasattr(self.client, "search"):
                    hits = self.client.search(
                        collection_name=self.collection_name,
                        query_vector=q_vec,
                        query_filter=q_filter,
                        limit=max(top_k * 4, 12),
                        with_payload=True,
                    )
                    for hit in hits:
                        hid = int(hit.id)
                        qdrant_scores[hid] = float(hit.score)
                        if isinstance(getattr(hit, "payload", None), dict):
                            qdrant_payloads[hid] = hit.payload
            except Exception:
                qdrant_scores = {}
                qdrant_payloads = {}

        candidates: list[tuple[int, dict[str, Any], list[float] | None]] = []
        if self.points:
            for pt in self.points:
                candidates.append((pt["id"], pt["payload"], pt.get("vector")))
        elif qdrant_payloads:
            for hid, pl in qdrant_payloads.items():
                candidates.append((hid, pl, None))

        scored: list[tuple[float, dict[str, Any]]] = []
        target_clause_set = set(clause_ids or [])
        for pid, payload, vec in candidates:
            if self.strict_2021 and payload.get("doc_version", TARGET_DOC_VERSION) != TARGET_DOC_VERSION:
                continue
            if applies_to and applies_to not in (payload.get("Applies_to") or []):
                continue
            if target_clause_set and payload.get("clause_id") not in target_clause_set:
                continue

            if pid in qdrant_scores:
                vec_score = qdrant_scores[pid]
            elif vec is not None:
                vec_score = _cosine_sim(q_vec, vec)
            else:
                vec_score = 0.0

            bonus = 0.0
            if diag_code and diag_code in (payload.get("diag_codes") or []):
                bonus += 0.65
            if target_clause_set and payload.get("clause_id") in target_clause_set:
                bonus += 0.55
            for kw in payload.get("keywords") or []:
                if kw.lower().replace("ё", "е") in q_lower:
                    bonus += 0.14
            if payload.get("clause_id", "").lower() in q_lower:
                bonus += 0.40
            total_score = round(vec_score + bonus, 4)
            scored.append((total_score, {**payload, "score": total_score}))

        scored.sort(key=lambda x: x[0], reverse=True)
        # Если строгий фильтр clause_ids дал 0 результатов — мягкий векторный фоллбек без clause_ids
        if not scored and clause_ids:
            return self.search(query, applies_to=applies_to, diag_code=diag_code, clause_ids=None, top_k=top_k)
        return [item for _s, item in scored[:top_k]]

    def get_by_clause_ids(self, clause_ids: list[str]) -> list[dict[str, Any]]:
        wanted = set(clause_ids)
        return [
            dict(pt["payload"])
            for pt in self.points
            if pt["payload"].get("clause_id") in wanted
            and (not self.strict_2021 or pt["payload"].get("doc_version", TARGET_DOC_VERSION) == TARGET_DOC_VERSION)
        ]

    def get_by_diag_code(self, rule_id: str) -> list[dict[str, Any]]:
        matched = []
        for pt in self.points:
            payload = pt["payload"]
            if self.strict_2021 and payload.get("doc_version", TARGET_DOC_VERSION) != TARGET_DOC_VERSION:
                continue
            if rule_id in (payload.get("diag_codes") or []):
                matched.append(dict(payload))
        return matched


_RETRIEVER_CACHE: dict[tuple[str, str, str, str], QdrantNormativeRetriever] = {}


def get_default_normative_retriever(
    pdf_path: Path | str | None = None,
    qdrant_path: Path | str | None = None,
    qdrant_url: str | None = None,
    collection_name: str = COLLECTION_NAME,
    recreate: bool = False,
) -> QdrantNormativeRetriever:
    resolved_pdf = Path(pdf_path) if pdf_path else find_sp31_document()
    key = (
        str(resolved_pdf.resolve()) if (resolved_pdf and resolved_pdf.exists()) else "",
        str(Path(qdrant_path).resolve()) if qdrant_path else "",
        str(qdrant_url or ""),
        collection_name,
    )
    if recreate and key in _RETRIEVER_CACHE:
        _RETRIEVER_CACHE[key].close()
        del _RETRIEVER_CACHE[key]
    if key not in _RETRIEVER_CACHE:
        _RETRIEVER_CACHE[key] = QdrantNormativeRetriever(
            pdf_path=resolved_pdf,
            qdrant_path=qdrant_path,
            qdrant_url=qdrant_url,
            collection_name=collection_name,
            recreate=recreate,
        )
    return _RETRIEVER_CACHE[key]


def _classify_pipe_role(d_mm: float | None) -> str:
    if d_mm is None or d_mm <= 0:
        return "участок сети"
    if d_mm <= 50.0:
        return "домовой ввод / локальный отвод (НЕ магистраль)"
    if d_mm < 150.0:
        return "распределительный участок"
    return "магистральный водовод"


def _extract_causal_subgraphs(facts: dict[str, Any], max_per_group: int = 4) -> dict[str, list[dict[str, Any]]]:
    """Шаг 1 GraphRAG: извлекает из гидравлического графа причинно-следственные подграфы (цепочки объектов)."""
    pa = facts.get("pressure_analysis") or {}
    ppa = facts.get("pipes_analysis") or {}
    pma = facts.get("pumps_analysis") or {}
    vra = facts.get("valves_and_reservoirs_analysis") or {}

    pipe_by_cid: dict[str, dict[str, Any]] = {}
    for lst in (
        ppa.get("top_high_loss_pipes") or [],
        ppa.get("all_high_loss_pipes") or [],
        ppa.get("table_pipes_records") or [],
    ):
        for p in lst:
            cid = clean_object_id(p.get("clean_id") or p.get("pipe_id"))
            if cid and cid not in pipe_by_cid:
                pipe_by_cid[cid] = p

    # 1. Подграфы дефицита напора: Подводящие трубы -> Узел абонента (этажность, P_мин, P_треб, ΔP)
    deficit_chains: list[dict[str, Any]] = []
    for r in (pa.get("worst_deficit_nodes") or [])[:max_per_group]:
        cid = clean_object_id(r.get("clean_id") or r.get("node_id"))
        nb_pipes = []
        for pid in (r.get("connected_pipe_ids") or [])[:3]:
            pcid = clean_object_id(pid)
            p_info = pipe_by_cid.get(pcid)
            if p_info:
                nb_pipes.append(
                    f"#{pcid} (D={p_info.get('diameter_mm')} мм, i={p_info.get('headloss_gradient_m_km')} м/км, Δh={p_info.get('total_headloss_m')} м)"
                )
            elif pcid:
                nb_pipes.append(f"#{pcid}")
        deficit_chains.append({
            "entity_type": "node",
            "id": cid,
            "name": r.get("name") or "",
            "rule_id": "R03_REQUIRED_PRESSURE_DEFICIT",
            "chain_text": (
                f"Узел #{cid} ({r.get('floors') or 1} эт., Z={r.get('elevation_m')} м): "
                f"P_мин={r.get('free_pressure_min_m')} м вод. ст. при требуемом P_треб={r.get('required_pressure_m')} м "
                f"(дефицит ΔP={r.get('pressure_surplus_deficit_m')} м; вакуума нет, т.к. P_мин >= 0). "
                f"Подводящие участки: {', '.join(nb_pipes) if nb_pipes else 'см. карту'}."
            ),
            "facts": r,
        })

    # 2. Подграфы критического вакуума / артефактов данных (< -3 м)
    vacuum_chains: list[dict[str, Any]] = []
    for r in (pa.get("worst_data_error_nodes") or [])[:max_per_group]:
        cid = clean_object_id(r.get("clean_id") or r.get("node_id"))
        nb_ids = [f"#{clean_object_id(x)}" for x in (r.get("connected_pipe_ids") or [])[:3] if x]
        p_min = r.get("free_pressure_min_m")
        is_dda = isinstance(p_min, (int, float)) and p_min < -10.0
        vacuum_chains.append({
            "entity_type": "node",
            "id": cid,
            "name": r.get("name") or "",
            "rule_id": "R02_EXTREME_DATA_ERROR_PRESSURE",
            "chain_text": (
                f"Узел #{cid} (Z={r.get('elevation_m')} м, отбор {r.get('demand_mean_m3_h')} м³/ч): "
                f"P_мин={p_min} м вод. ст. "
                f"({'математический артефакт DDA ниже -10 м физ. предела вакуума — ошибка Z или отсечение задвижкой' if is_dda else 'субатмосферное давление'}). "
                f"Смежные участки: {', '.join(nb_ids) if nb_ids else 'нет'}."
            ),
            "facts": r,
        })

    # 3. Подграфы избыточного напора (> 60 м)
    excess_chains: list[dict[str, Any]] = []
    for r in (pa.get("top_excess_nodes") or [])[:max_per_group]:
        cid = clean_object_id(r.get("clean_id") or r.get("node_id"))
        excess_chains.append({
            "entity_type": "node",
            "id": cid,
            "name": r.get("name") or "",
            "rule_id": "R16_EXCESS_PRESSURE_OVER_60M",
            "chain_text": (
                f"Узел #{cid} (Z={r.get('elevation_m')} м): максимальный свободный напор "
                f"P_макс={r.get('free_pressure_max_m')} м вод. ст. (превышает лимит 60 м по СП 31.13330.2021 п. 5.13)."
            ),
            "facts": r,
        })

    # 4. Подграфы узких мест трубопроводов (с явной ролью D<=50 мм = домовой ввод и разделением i vs Δh)
    bottleneck_chains: list[dict[str, Any]] = []
    for p in (ppa.get("top_high_loss_pipes") or [])[:max_per_group]:
        cid = clean_object_id(p.get("clean_id") or p.get("pipe_id"))
        d_mm = p.get("diameter_mm")
        c_hw = p.get("hazen_williams_c")
        role = _classify_pipe_role(d_mm if isinstance(d_mm, (int, float)) else None)
        rule_id = "R11_HAZEN_WILLIAMS_DEGRADATION" if (isinstance(c_hw, (int, float)) and c_hw < 70) else "R04_HIGH_VELOCITY_BOTTLENECK"
        c_note = (
            " (аномально низкий C < 30 — вероятна опечатка ввода или имитация прикрытой задвижки)"
            if (isinstance(c_hw, (int, float)) and c_hw < 30)
            else ""
        )
        bottleneck_chains.append({
            "entity_type": "pipe",
            "id": cid,
            "name": p.get("name") or "",
            "rule_id": rule_id,
            "pipe_role": role,
            "chain_text": (
                f"Участок #{cid} [{role}] между узлами #{p.get('start_node')} → #{p.get('end_node')}: "
                f"D={d_mm} мм, L={p.get('length_m')} м, C={c_hw}{c_note}, Q={p.get('flow_max_m3_h')} м³/ч, "
                f"скорость V={p.get('velocity_max_m_s')} м/с, удельные потери напора i={p.get('headloss_gradient_m_km')} м/км, "
                f"фактическая потеря напора на участке Δh={p.get('total_headloss_m')} м."
            ),
            "facts": p,
        })

    # 5. Подграфы насосов: Источник/Вход -> Насос -> Коллектор -> Отходящий водовод
    pump_over_chains: list[dict[str, Any]] = []
    for p in (pma.get("overloaded_pumps") or [])[:max_per_group]:
        cid = clean_object_id(p.get("clean_id") or p.get("pump_id"))
        out_p = f", отходящий водовод #{p.get('connected_out_pipe_id')} (i={p.get('connected_out_pipe_loss')} м/км)" if p.get("connected_out_pipe_id") else ""
        pump_over_chains.append({
            "entity_type": "pump",
            "id": cid,
            "name": p.get("name") or "",
            "rule_id": "R08_PUMP_OVERLOAD_OUTLET_REGULATION",
            "chain_text": (
                f"Насос #{cid} ({p.get('pump_type')}): вход #{p.get('start_node')} → коллектор #{p.get('end_node')} "
                f"(P_вых={p.get('collector_pressure_m')} м{out_p}); перегрузка правее оптимальной зоны: "
                f"Q_раб={p.get('q_working_m3_h')} м³/ч при Q_ном={p.get('q_nominal_m3_h')} м³/ч, H_раб={p.get('h_working_m')} м."
            ),
            "facts": p,
        })

    pump_under_chains: list[dict[str, Any]] = []
    for p in (pma.get("underloaded_pumps") or [])[:max_per_group]:
        cid = clean_object_id(p.get("clean_id") or p.get("pump_id"))
        rid = "R07_BOREHOLE_PUMP_UNDERLOAD" if p.get("is_borehole") else "R06_BOOSTER_PUMP_UNDERLOAD_VALVE_CHECK"
        out_p = f", отходящий водовод #{p.get('connected_out_pipe_id')} (i={p.get('connected_out_pipe_loss')} м/км)" if p.get("connected_out_pipe_id") else ""
        pump_under_chains.append({
            "entity_type": "pump",
            "id": cid,
            "name": p.get("name") or "",
            "rule_id": rid,
            "chain_text": (
                f"Насос #{cid} ({p.get('pump_type')}): вход #{p.get('start_node')} → коллектор #{p.get('end_node')} "
                f"(P_вых={p.get('collector_pressure_m')} м{out_p}); недогрузка левее оптимальной зоны: "
                f"Q_раб={p.get('q_working_m3_h')} м³/ч при Q_ном={p.get('q_nominal_m3_h')} м³/ч, H_раб={p.get('h_working_m')} м."
            ),
            "facts": p,
        })

    # 6. Клапаны (если есть в схеме)
    valve_chains: list[dict[str, Any]] = []
    for v in (vra.get("valves_table") or [])[:max_per_group]:
        cid = clean_object_id(v.get("clean_id") or v.get("valve_id"))
        valve_chains.append({
            "entity_type": "valve",
            "id": cid,
            "name": v.get("name") or "",
            "rule_id": "R14_VALVES_AND_TANKS_REGULATION",
            "chain_text": (
                f"Клапан #{cid} ({v.get('type_code')}, уставка {v.get('setting')} м): "
                f"узлы #{v.get('start_node')} → #{v.get('end_node')}, расход {v.get('flow_min_m3_h')}..{v.get('flow_max_m3_h')} м³/ч ({v.get('status')})."
            ),
            "facts": v,
        })

    return {
        "vacuum_chains": vacuum_chains,
        "deficit_chains": deficit_chains,
        "excess_chains": excess_chains,
        "bottleneck_chains": bottleneck_chains,
        "pump_over_chains": pump_over_chains,
        "pump_under_chains": pump_under_chains,
        "valve_chains": valve_chains,
    }


def build_ontology_grounded_graph_rag(
    facts: dict[str, Any],
    triggered_rules: list[dict[str, Any]] | None = None,
    *,
    retriever: QdrantNormativeRetriever | None = None,
    max_chains_per_group: int = 4,
) -> dict[str, Any]:
    """Последовательный 4-шаговый конвейер Ontology-Grounded GraphRAG:
    1) Извлечение причинно-следственных подграфов сети из гидравлических фактов;
    2) Связывание со сработавшими правилами онтологии (R01..R17) и физическими ограничениями;
    3) Формирование адресных запросов из диагнозов онтологии в Qdrant (строго СП 31.13330.2021);
    4) Сборка пакетов доказательств (`evidence_bundles`) + плоского `retrieved_contexts` для RAGAS.
    """
    ret = retriever or get_default_normative_retriever()
    subgraphs = _extract_causal_subgraphs(facts, max_per_group=max_chains_per_group)

    # Индексируем подграфы по rule_id
    chains_by_rule: dict[str, list[dict[str, Any]]] = {}
    for group_chains in subgraphs.values():
        for ch in group_chains:
            chains_by_rule.setdefault(ch["rule_id"], []).append(ch)

    active_rule_ids: list[str] = []
    rules_meta_by_id: dict[str, dict[str, Any]] = {}
    for r in (triggered_rules or []):
        rid = str(r.get("rule_id") or "").strip()
        if rid and rid not in rules_meta_by_id:
            active_rule_ids.append(rid)
            rules_meta_by_id[rid] = r

    # Дополняем правилами из фактически найденных подграфов (на случай вызова без triggered_rules)
    for rid in chains_by_rule.keys():
        if rid not in rules_meta_by_id:
            active_rule_ids.append(rid)
            rules_meta_by_id[rid] = {"rule_id": rid, "severity": "medium", "diagnosis": rid}

    # Всегда добавляем норму по суточному балансу/РЧВ, если в модели есть РЧВ или активные насосы
    vra = facts.get("valves_and_reservoirs_analysis") or {}
    if (vra.get("tanks_count", 0) > 0 or (facts.get("pumps_analysis") or {}).get("active_pumps_count", 0) > 0):
        if "R12_DIURNAL_HYDROGRAPH_IMBALANCE" not in rules_meta_by_id:
            active_rule_ids.append("R12_DIURNAL_HYDROGRAPH_IMBALANCE")
            rules_meta_by_id["R12_DIURNAL_HYDROGRAPH_IMBALANCE"] = {
                "rule_id": "R12_DIURNAL_HYDROGRAPH_IMBALANCE",
                "severity": "info",
                "diagnosis": "Суточный баланс и роль РЧВ / ступеней перекачки",
            }

    evidence_bundles: list[dict[str, Any]] = []
    normative_by_clause: dict[str, dict[str, Any]] = {}
    trace_steps: list[dict[str, Any]] = []

    for rid in active_rule_ids:
        spec = DIAGNOSIS_GRAPH_RULES.get(rid)
        if not spec:
            continue
        rule_meta = rules_meta_by_id[rid]
        linked_chains = chains_by_rule.get(rid, [])

        # Шаг 2 -> Шаг 3: Онтология формирует целевой запрос в Qdrant строго под редакцию 2021
        q_text = spec["query"]
        if rule_meta.get("diagnosis"):
            q_text = f"{rule_meta['diagnosis']}. {q_text}"
        hits = ret.search(
            q_text,
            applies_to=spec.get("applies_to"),
            diag_code=rid,
            clause_ids=spec.get("clauses"),
            top_k=max(1, len(spec.get("clauses") or [])),
        )
        if not hits and spec.get("clauses"):
            hits = ret.get_by_clause_ids(spec["clauses"])

        norm_items = []
        for h in hits:
            cid = str(h.get("clause_id") or "")
            item = {
                "clause_id": cid,
                "document": h.get("document", TARGET_DOC_NAME),
                "doc_version": h.get("doc_version", TARGET_DOC_VERSION),
                "section": h.get("section", ""),
                "title": h.get("title", ""),
                "norm_threshold": h.get("norm_threshold", ""),
                "text": h.get("text", ""),
                "score": h.get("score", 1.0),
            }
            norm_items.append(item)
            if cid and cid not in normative_by_clause:
                normative_by_clause[cid] = {
                    **item,
                    "excerpt": item["text"],
                    "matched_rules": [rid],
                }
            elif cid and rid not in normative_by_clause[cid]["matched_rules"]:
                normative_by_clause[cid]["matched_rules"].append(rid)

        evidence_bundles.append({
            "rule_id": rid,
            "severity": rule_meta.get("severity", "medium"),
            "domain": rule_meta.get("problem_domain", ""),
            "diagnosis": rule_meta.get("diagnosis", rid),
            "matched_summary": rule_meta.get("matched_objects", ""),
            "causal_chains": [c["chain_text"] for c in linked_chains],
            "object_ids": [c["id"] for c in linked_chains],
            "formula_hint": spec.get("formula_hint", ""),
            "norm_clauses": norm_items,
            "allowed_actions": list(spec.get("allowed_actions") or []),
            "forbidden_actions": list(spec.get("forbidden_actions") or []),
        })
        trace_steps.append({
            "rule_id": rid,
            "subgraphs_count": len(linked_chains),
            "query": q_text[:120],
            "retrieved_clauses": [n["clause_id"] for n in norm_items],
        })

    # Плоский список текстовых контекстов для RAGAS (нормы + графовые цепочки фактов)
    retrieved_contexts: list[str] = []
    for cl in normative_by_clause.values():
        retrieved_contexts.append(
            f"[{cl['document']} п. {cl['clause_id']} — {cl['title']}] {cl['text']}"
        )
    for b in evidence_bundles:
        for ch_txt in b["causal_chains"]:
            retrieved_contexts.append(f"[Факт графа сети — {b['diagnosis']}] {ch_txt}")

    return {
        "pipeline_mode": "ontology_grounded_graphrag_v2",
        "doc_version": TARGET_DOC_VERSION,
        "qdrant_active": ret.qdrant_active,
        "collection_name": ret.collection_name,
        "subgraphs": subgraphs,
        "evidence_bundles": evidence_bundles,
        "normative_clauses": list(normative_by_clause.values()),
        "retrieved_contexts": retrieved_contexts,
        "trace": trace_steps,
    }


def retrieve_norms_for_facts(
    facts: dict[str, Any],
    triggered_rules: list[dict[str, Any]] | None = None,
    retriever: QdrantNormativeRetriever | None = None,
    top_k: int | None = None,
) -> list[dict[str, Any]]:
    """Обратно-совместимый фасад: подбирает пункты СП 31.13330.2021 через Ontology-Grounded GraphRAG."""
    pack = build_ontology_grounded_graph_rag(facts, triggered_rules, retriever=retriever)
    items = pack["normative_clauses"]
    return items[:top_k] if top_k and top_k > 0 else items
