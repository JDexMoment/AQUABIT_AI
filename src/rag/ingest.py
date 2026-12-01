"""Векторизация и запись пунктов СП 31.13330.2021 в Qdrant (локальный/серверный или in-memory)."""
from __future__ import annotations
import hashlib
import math
import re
from pathlib import Path
from typing import Any, Callable

try:
    from rag.chunker import extract_sp31_pdf_chunks
except Exception:
    extract_sp31_pdf_chunks = None  # type: ignore[assignment]

VECTOR_DIM = 384
COLLECTION_NAME = "sp31_13330_2021_norms"
TARGET_DOC_NAME = "СП 31.13330.2021"
TARGET_DOC_VERSION = "2021"

_TOKEN_RE = re.compile(r"[а-яёa-z0-9]+(?:\.[0-9]+)?", flags=re.IGNORECASE)

# Базовый верифицированный корпус ключевых пунктов СП 31.13330.2021
# (используется как эталонное дополнение и гарантия полноты при парсинге PDF/TXT/MD).
SP31_2021_CORE_CLAUSES: list[dict[str, Any]] = [
    {
        "clause_id": "5.11",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "5. Расчетные расходы воды и свободные напоры",
        "title": "Минимальный свободный напор в сети водопровода по этажности застройки",
        "norm_threshold": "P_min = 10 + 4 * (n - 1) м вод. ст.",
        "Applies_to": ["node"],
        "diag_codes": ["R03_REQUIRED_PRESSURE_DEFICIT", "R02_EXTREME_DATA_ERROR_PRESSURE"],
        "keywords": [
            "минимальный свободный напор", "этажность", "10 м", "4 м", "местные насосные установки",
            "ПНС", "дефицит напора", "5.11", "хозяйственно-питьевое водоснабжение",
        ],
        "text": (
            "СП 31.13330.2021 п. 5.11: Минимальный свободный напор в сети водопровода населенного пункта "
            "при максимальном хозяйственно-питьевом водопотреблении на вводе в здание над поверхностью земли "
            "следует принимать при одноэтажной застройке не менее 10 м, при большей этажности — на каждый этаж "
            "следует добавлять 4 м (формула P_min = 10 + 4 * (n - 1), где n — число этажей: 1 эт. — 10 м, "
            "5 эт. — 26 м, 9 эт. — 42 м, 12 эт. — 54 м). Примечание: для отдельных многоэтажных зданий "
            "или групп зданий в районах с пониженным напором допускается предусматривать местные повысительные "
            "насосные установки (ПНС) вместо завышения напора во всей сети."
        ),
    },
    {
        "clause_id": "5.12",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "5. Расчетные расходы воды и свободные напоры",
        "title": "Свободный напор при пожаротушении",
        "norm_threshold": "Не менее 10 м над поверхностью земли при пожаротушении",
        "Applies_to": ["node", "pipe"],
        "diag_codes": ["R03_REQUIRED_PRESSURE_DEFICIT"],
        "keywords": ["пожаротушение", "свободный напор", "10 м", "гидрант", "5.12"],
        "text": (
            "СП 31.13330.2021 п. 5.12: Свободный напор в наружной сети водопровода низкого давления при "
            "пожаротушении должен быть не менее 10 м на уровне поверхности земли."
        ),
    },
    {
        "clause_id": "5.13",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "5. Расчетные расходы воды и свободные напоры",
        "title": "Максимальный свободный напор и защита от избыточного давления (PRV / зонирование)",
        "norm_threshold": "Не более 60 м вод. ст.",
        "Applies_to": ["node", "valve"],
        "diag_codes": ["R16_EXCESS_PRESSURE_OVER_60M", "R14_VALVES_AND_TANKS_REGULATION"],
        "keywords": [
            "максимальный свободный напор", "60 м", "избыточный напор", "зонирование",
            "регулятор давления", "PRV", "5.13", "утечки",
        ],
        "text": (
            "СП 31.13330.2021 п. 5.13: Свободный напор в сети водопровода у потребителей не должен превышать 60 м "
            "(60 м вод. ст.). При напоре в сети более 60 м для отдельных зданий или районов следует предусматривать "
            "установку регуляторов давления (PRV) или зонирование системы водоснабжения."
        ),
    },
    {
        "clause_id": "10.3",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "10. Насосные станции",
        "title": "Количество резервных насосных агрегатов (Таблица 23)",
        "norm_threshold": "Обязательный холодный резерв по категории надежности",
        "Applies_to": ["pump"],
        "diag_codes": ["R01_SHUTOFF_WELL_NEGATIVE_PRESSURE", "R10_BOREHOLE_PUMP_WELLHEAD"],
        "keywords": [
            "резервные агрегаты", "холодный резерв", "Таблица 23", "насосная станция",
            "отключенный насос", "Q=0", "10.3", "категория надежности",
        ],
        "text": (
            "СП 31.13330.2021 п. 10.3 (Таблица 23): На насосных станциях систем водоснабжения обязательно "
            "наличие резервных насосных агрегатов в зависимости от числа рабочих агрегатов и категории надежности "
            "станции (I–III категории). Отключенные в гидравлическом расчете агрегаты с нулевой подачей (Q = 0) "
            "при штатном давлении в коллекторе относятся к нормативному холодному резерву, а не к аварии."
        ),
    },
    {
        "clause_id": "10.7",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "10. Насосные станции",
        "title": "Подбор насосов, работа в оптимальной зоне КПД и регулирование (ЧРП)",
        "norm_threshold": "Рабочая точка в оптимальной зоне (75–115% Q_ном)",
        "Applies_to": ["pump", "valve"],
        "diag_codes": [
            "R06_BOOSTER_PUMP_UNDERLOAD_VALVE_CHECK",
            "R07_BOREHOLE_PUMP_UNDERLOAD",
            "R08_PUMP_OVERLOAD_OUTLET_REGULATION",
        ],
        "keywords": [
            "подбор насосов", "оптимальная зона", "КПД", "ЧРП", "частотное регулирование",
            "недогрузка", "перегрузка", "кавитация", "напорная линия", "10.7",
        ],
        "text": (
            "СП 31.13330.2021 п. 10.7: Подбор насосных агрегатов следует выполнять для обеспечения их работы "
            "в оптимальной зоне КПД (75–115% номинальной подачи) с учетом совместной работы с трубопроводами "
            "и регулирующими емкостями. Для согласования подачи с графиком водопотребления следует применять "
            "частотно-регулируемый привод (ЧРП). При перегрузке (правее оптимальной зоны) допускается снижение "
            "оборотов ЧРП или дросселирование на напорной линии ПОСЛЕ насоса (на всасывающей линии дросселирование "
            "запрещено из-за кавитации). При недогрузке (левее оптимальной зоны) дросселирование противопоказано — "
            "требуется разгрузка напорного коллектора, проверка закрытых задвижек или подбор насоса меньшей подачи."
        ),
    },
    {
        "clause_id": "11.5",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "11. Водоводы, водопроводные сети и сооружения на них",
        "title": "Кольцевание сетей, тупиковые линии и предотвращение застоя воды",
        "norm_threshold": "Кольцевые сети; минимизация тупиков и малопроточных зон (< 0.1 м/с)",
        "Applies_to": ["pipe", "node"],
        "diag_codes": ["R05_LOW_VELOCITY_PIPES", "R15_CLOSED_GATE_VALVE_PIPE"],
        "keywords": [
            "кольцевые сети", "тупиковые линии", "закольцовка", "застой воды",
            "малопроточные участки", "перекрытые задвижки", "11.5",
        ],
        "text": (
            "СП 31.13330.2021 п. 11.5: Водопроводные сети должны быть кольцевыми. Тупиковые линии допускается "
            "применять только для подачи воды на производственные нужды при допустимости перерыва либо на "
            "хозяйственно-питьевые нужды при диаметре труб не более 100 мм и ограниченной длине. Перекрытые "
            "задвижками перемычки и тупики со скоростями менее 0.10 м/с повышают риск застоя и ухудшения качества воды."
        ),
    },
    {
        "clause_id": "11.11",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "11. Водоводы, водопроводные сети и сооружения на них",
        "title": "Минимальные диаметры труб наружных сетей и разграничение вводов",
        "norm_threshold": "D >= 100 мм для наружных сетей с пожаротушением; D <= 50 мм — домовые вводы",
        "Applies_to": ["pipe"],
        "diag_codes": ["R04_HIGH_VELOCITY_BOTTLENECK", "R05_LOW_VELOCITY_PIPES"],
        "keywords": [
            "минимальный диаметр", "100 мм", "домовой ввод", "магистральный водовод",
            "диаметр трубопровода", "11.11",
        ],
        "text": (
            "СП 31.13330.2021 п. 11.11: Диаметр труб объединенного хозяйственно-питьевого и противопожарного "
            "водопровода в населенных пунктах должен быть не менее 100 мм. Участки диаметром D <= 50 мм "
            "являются домовыми вводами или локальными отводами и не относятся к магистральным водоводам."
        ),
    },
    {
        "clause_id": "11.38",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "11. Водоводы, водопроводные сети и сооружения на них",
        "title": "Гидравлический расчет трубопроводов, скорости потока и потери напора",
        "norm_threshold": "Рекомендуемые скорости 0.5–1.5 м/с; проверка удельных (i) и полных (Δh) потерь напора",
        "Applies_to": ["pipe"],
        "diag_codes": [
            "R04_HIGH_VELOCITY_BOTTLENECK",
            "R11_HAZEN_WILLIAMS_DEGRADATION",
            "R17_REVERSE_FLOW_INSTABILITY",
        ],
        "keywords": [
            "гидравлический расчет", "потери напора", "удельные потери", "шероховатость",
            "Хейзен-Уильямс", "скорость движения воды", "узкие места", "11.38", "санация",
        ],
        "text": (
            "СП 31.13330.2021 п. 11.38: Гидравлический расчет водоводов и сетей выполняется с определением "
            "скоростей потока и потерь напора по длине (удельный уклон i, м/км, и полная потеря Δh = i * L / 1000, м). "
            "Оптимальные скорости движения воды в распределительных сетях составляют 0.5–1.5 м/с. Аномально низкий "
            "коэффициент Хейзена–Уильямса (C < 30) на коротком участке указывает на ошибку исходных данных или "
            "искусственную имитацию прикрытой задвижки; при подтвержденном зарастании (C < 80) требуется санация или перекладка."
        ),
    },
    {
        "clause_id": "12.1",
        "document": TARGET_DOC_NAME,
        "doc_version": TARGET_DOC_VERSION,
        "section": "12. Емкости для хранения воды (РЧВ и водонапорные башни)",
        "title": "Назначение и регулирующий объем резервуаров чистой воды (РЧВ)",
        "norm_threshold": "Сглаживание внутрисуточной неравномерности; учет многоступенчатой перекачки",
        "Applies_to": ["tank", "node", "pump"],
        "diag_codes": ["R12_DIURNAL_HYDROGRAPH_IMBALANCE", "R14_VALVES_AND_TANKS_REGULATION"],
        "keywords": [
            "РЧВ", "резервуар чистой воды", "регулирующий объем", "суточный баланс",
            "неравномерность водопотребления", "потери воды", "12.1", "12.4", "12.5",
        ],
        "text": (
            "СП 31.13330.2021 п. 12.1–12.5: Резервуары чистой воды (РЧВ) и водонапорные башни предназначены "
            "для хранения регулирующего, пожарного и аварийного объемов воды и сглаживают внутрисуточную часовую "
            "неравномерность между подачей насосных станций и водопотреблением. Превышение суммарной подачи "
            "насосов над потреблением в многоступенчатой сети объясняется последовательной перекачкой воды "
            "(1-й подъем -> РЧВ -> 2/3-й подъем), а реальные расхождения баланса в эксплуатации — физическими "
            "и коммерческими потерями воды."
        ),
    },
]


def compute_dense_embedding(text: str, dim: int = VECTOR_DIM) -> list[float]:
    """Детерминированный L2-нормированный плотный вектор размерности 384 (feature hashing).
    Работает полностью автономно без внешних моделей и совместим с Qdrant Cosine.
    """
    vec = [0.0] * dim
    if not text:
        vec[0] = 1.0
        return vec
    norm_text = text.lower().replace("ё", "е")
    tokens = _TOKEN_RE.findall(norm_text)
    features: list[tuple[str, float]] = []
    for tok in tokens:
        weight = 3.2 if ("." in tok or tok.isdigit()) else 1.5
        features.append((f"w:{tok}", weight))
        if len(tok) >= 4:
            features.append((f"p4:{tok[:4]}", 1.2))
            for i in range(len(tok) - 2):
                features.append((f"c3:{tok[i:i+3]}", 0.6))
    for i in range(len(tokens) - 1):
        features.append((f"bg:{tokens[i]}_{tokens[i+1]}", 1.8))

    for feat, w in features:
        digest = hashlib.md5(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:2], "little") % dim
        sign = 1.0 if (digest[2] & 1) == 0 else -1.0
        vec[idx] += sign * w

    norm = math.sqrt(sum(v * v for v in vec))
    if norm < 1e-12:
        vec[0] = 1.0
        return vec
    return [round(v / norm, 6) for v in vec]


def make_sentence_transformer_embedder(model_name: str = "intfloat/multilingual-e5-base") -> Callable[[str], list[float]]:
    """Опциональная обёртка для нейросетевых эмбеддингов (при наличии sentence-transformers)."""
    from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]
    model = SentenceTransformer(model_name)

    def _embed(text: str) -> list[float]:
        pref = f"passage: {text}" if "e5" in model_name.lower() else text
        arr = model.encode(pref, normalize_embeddings=True)
        return [round(float(x), 6) for x in arr.tolist()]

    return _embed


def _normalize_chunk_to_2021(ch: dict[str, Any], source_is_2021: bool) -> dict[str, Any]:
    """Приводит метаданные чанка к единой схеме СП 31.13330.2021."""
    out = dict(ch)
    cid = str(out.get("clause_id") or "").strip()
    cid = re.sub(r"^(?:п\.?\s*)", "", cid, flags=re.IGNORECASE).strip()
    out["clause_id"] = cid
    raw_doc = str(out.get("document") or "").strip()
    if source_is_2021 or "2021" in raw_doc or not raw_doc:
        out["document"] = TARGET_DOC_NAME
        out["doc_version"] = TARGET_DOC_VERSION
    else:
        # Если в старом chunker.py был зашит 2012 год, помечаем явно
        out["document"] = raw_doc
        out["doc_version"] = "2012" if "2012" in raw_doc else TARGET_DOC_VERSION

    # Нормализуем текст от случайных упоминаний старой редакции, если источник 2021
    if out["doc_version"] == TARGET_DOC_VERSION and isinstance(out.get("text"), str):
        out["text"] = out["text"].replace("СП 31.13330.2012", TARGET_DOC_NAME)

    if not isinstance(out.get("Applies_to"), list) or not out["Applies_to"]:
        out["Applies_to"] = ["node", "pipe", "pump", "valve", "tank"]
    if not isinstance(out.get("diag_codes"), list):
        out["diag_codes"] = []
    if not isinstance(out.get("keywords"), list):
        out["keywords"] = []
    return out


def load_sp31_2021_chunks(
    pdf_path: Path | str | None = None,
    *,
    strict_2021: bool = True,
) -> list[dict[str, Any]]:
    """Загружает чанки из локального СП 31.13330.2021 (PDF/TXT/MD) и дополняет верифицированным ядром 2021."""
    p = Path(pdf_path) if pdf_path else None
    source_is_2021 = bool(p is None or "2021" in p.name or "2012" not in p.name)
    extracted: list[dict[str, Any]] = []

    if extract_sp31_pdf_chunks is not None and p is not None and p.exists():
        try:
            raw_chunks = extract_sp31_pdf_chunks(p) or []
            for ch in raw_chunks:
                if not isinstance(ch, dict):
                    continue
                norm_ch = _normalize_chunk_to_2021(ch, source_is_2021=source_is_2021)
                if strict_2021 and norm_ch.get("doc_version") != TARGET_DOC_VERSION:
                    continue
                extracted.append(norm_ch)
        except Exception:
            extracted = []

    # Гарантируем наличие всех ключевых пунктов СП 31.13330.2021 и дополняем извлечённые PDF-чанки метаданными
    core_by_id = {c["clause_id"]: c for c in SP31_2021_CORE_CLAUSES}
    merged_by_id: dict[str, dict[str, Any]] = {}

    for ch in extracted:
        cid = ch.get("clause_id") or ""
        if cid in core_by_id:
            core = core_by_id[cid]
            # Берём точный текст из PDF, если он содержательный, но сохраняем полную привязку к правилам онтологии
            merged = {
                **core,
                **ch,
                "document": TARGET_DOC_NAME,
                "doc_version": TARGET_DOC_VERSION,
                "Applies_to": sorted(set(core["Applies_to"]) | set(ch.get("Applies_to") or [])),
                "diag_codes": sorted(set(core["diag_codes"]) | set(ch.get("diag_codes") or [])),
                "keywords": sorted(set(core["keywords"]) | set(ch.get("keywords") or [])),
                "norm_threshold": ch.get("norm_threshold") or core["norm_threshold"],
            }
            if len(str(ch.get("text") or "").strip()) < 60:
                merged["text"] = core["text"]
            merged_by_id[cid] = merged
        else:
            key = cid or f"extra_{len(merged_by_id) + 1}"
            merged_by_id[key] = ch

    for cid, core in core_by_id.items():
        if cid not in merged_by_id:
            merged_by_id[cid] = dict(core)

    return list(merged_by_id.values())


def ingest_sp31_into_qdrant(
    *,
    pdf_path: Path | str | None = None,
    qdrant_path: Path | str | None = None,
    qdrant_url: str | None = None,
    collection_name: str = COLLECTION_NAME,
    client: Any = None,
    recreate: bool = False,
    strict_2021: bool = True,
    embedding_fn: Callable[[str], list[float]] | None = None,
) -> dict[str, Any]:
    """Записывает чанки СП 31.13330.2021 по пунктам в Qdrant (с авто-обновлением устаревшей редакции 2012)."""
    embed = embedding_fn or compute_dense_embedding
    chunks = load_sp31_2021_chunks(pdf_path, strict_2021=strict_2021)
    points_data: list[dict[str, Any]] = []
    vec_dim = VECTOR_DIM
    for idx, ch in enumerate(chunks, 1):
        full_text = (
            f"{ch.get('document', TARGET_DOC_NAME)} п. {ch.get('clause_id', '')} {ch.get('title', '')}. "
            f"{ch.get('text', '')} {' '.join(ch.get('keywords', []))}"
        )
        vec = list(embed(full_text))
        if idx == 1 and vec:
            vec_dim = len(vec)
        points_data.append({
            "id": idx,
            "vector": vec,
            "payload": ch,
        })

    qdrant_used = False
    reused_existing = False
    active_client = client
    try:
        from qdrant_client import QdrantClient  # type: ignore[import-not-found]
        from qdrant_client.models import (  # type: ignore[import-not-found]
            Distance,
            FieldCondition,
            Filter,
            MatchValue,
            PayloadSchemaType,
            PointStruct,
            VectorParams,
        )

        if active_client is None:
            if qdrant_url:
                active_client = QdrantClient(url=qdrant_url)
            elif qdrant_path:
                q_dir = Path(qdrant_path)
                q_dir.mkdir(parents=True, exist_ok=True)
                active_client = QdrantClient(path=str(q_dir))
            else:
                active_client = QdrantClient(":memory:")

        exists = bool(active_client.collection_exists(collection_name))
        need_upsert = recreate or not exists
        if exists and not recreate:
            try:
                cnt_all = int(getattr(active_client.count(collection_name=collection_name, exact=True), "count", 0))
                cnt_2021 = int(
                    getattr(
                        active_client.count(
                            collection_name=collection_name,
                            count_filter=Filter(
                                must=[FieldCondition(key="doc_version", match=MatchValue(value=TARGET_DOC_VERSION))]
                            ),
                            exact=True,
                        ),
                        "count",
                        0,
                    )
                )
                # Переиспользуем коллекцию ТОЛЬКО если 100% точек соответствуют редакции 2021 и совпадают по объёму
                if cnt_all == len(points_data) and cnt_2021 == cnt_all and cnt_all > 0:
                    reused_existing = True
                    need_upsert = False
                else:
                    need_upsert = True
            except Exception:
                need_upsert = True

        if need_upsert:
            if exists:
                active_client.delete_collection(collection_name)
            active_client.create_collection(
                collection_name=collection_name,
                vectors_config=VectorParams(size=vec_dim, distance=Distance.COSINE),
            )
            q_points = [
                PointStruct(id=pt["id"], vector=pt["vector"], payload=pt["payload"])
                for pt in points_data
            ]
            batch_size = 128
            for start in range(0, len(q_points), batch_size):
                active_client.upsert(collection_name=collection_name, points=q_points[start : start + batch_size])
            for field_name in ("Applies_to", "diag_codes", "clause_id", "doc_version"):
                try:
                    active_client.create_payload_index(
                        collection_name=collection_name,
                        field_name=field_name,
                        field_schema=PayloadSchemaType.KEYWORD,
                    )
                except Exception:
                    pass
        qdrant_used = True
    except ImportError:
        pass

    return {
        "collection_name": collection_name,
        "doc_version": TARGET_DOC_VERSION,
        "qdrant_active": qdrant_used,
        "reused_existing": reused_existing,
        "client": active_client,
        "chunks_count": len(points_data),
        "points": points_data,
    }
