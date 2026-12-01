"""Оценка качества RAG/GraphRAG по метрикам RAGAS поверх локального llama-server (без внешних API)."""
from __future__ import annotations
import json
import re
from typing import Any

import requests

_WORD_RE = re.compile(r"[а-яёa-z0-9]{3,}", flags=re.IGNORECASE)


def _offline_lexical_ragas(
    question: str,
    answer: str,
    contexts: list[str],
    ground_truth: str = "",
) -> dict[str, Any]:
    """Детерминированная лексическая аппроксимация метрик, если llama-server и ragas недоступны."""
    ans_toks = set(_WORD_RE.findall((answer or "").lower().replace("ё", "е")))
    ctx_toks = set(_WORD_RE.findall(" ".join(contexts or []).lower().replace("ё", "е")))
    q_toks = set(_WORD_RE.findall((question or "").lower().replace("ё", "е")))
    gt_toks = set(_WORD_RE.findall((ground_truth or "").lower().replace("ё", "е")))

    # Faithfulness: доля ключевых терминов и ID из ответа, подтверждённых в контексте
    ans_ids = set(re.findall(r"\b\d{4,}\b", answer or ""))
    ctx_ids = set(re.findall(r"\b\d{4,}\b", " ".join(contexts or [])))
    id_faith = (len(ans_ids & ctx_ids) / len(ans_ids)) if ans_ids else 1.0
    tok_faith = (len(ans_toks & ctx_toks) / max(len(ans_toks), 1)) if ans_toks else 0.0
    faithfulness = round(min(1.0, 0.55 * id_faith + 0.45 * min(1.0, tok_faith * 1.6)), 4)

    # Answer Relevancy: покрытие ключевых терминов вопроса и инженерной структуры
    relevancy = round(min(1.0, (len(ans_toks & q_toks) / max(len(q_toks), 1)) * 1.5), 4) if q_toks else 0.5

    # Context Precision: доля извлечённых чанков, реально использованных в ответе
    if contexts:
        used = 0
        for c in contexts:
            ct = set(_WORD_RE.findall(c.lower().replace("ё", "е")))
            if len(ct & ans_toks) >= 3:
                used += 1
        ctx_precision = round(used / len(contexts), 4)
    else:
        ctx_precision = 0.0

    # Context Recall: покрытие эталонного ответа извлечённым контекстом
    if gt_toks:
        ctx_recall = round(min(1.0, (len(gt_toks & ctx_toks) / len(gt_toks)) * 1.3), 4)
    else:
        ctx_recall = None

    return {
        "backend": "offline_lexical",
        "faithfulness": faithfulness,
        "answer_relevancy": relevancy,
        "context_precision": ctx_precision,
        "context_recall": ctx_recall,
    }


def _judge_via_local_llama(
    question: str,
    answer: str,
    contexts: list[str],
    *,
    ground_truth: str = "",
    llama_url: str = "http://127.0.0.1:8080/v1",
    model_name: str = "local",
    timeout_sec: int = 90,
) -> dict[str, Any] | None:
    """Лёгкий LLM-as-a-Judge прямо поверх локального llama-server (/v1/chat/completions) без тяжелых зависимостей."""
    base = llama_url.rstrip("/")
    ctx_joined = "\n".join(f"[{i+1}] {c[:350]}" for i, c in enumerate((contexts or [])[:10]))
    gt_block = f"\nЭТАЛОН (GROUND TRUTH):\n{ground_truth[:900]}\n" if ground_truth else ""

    sys_prompt = (
        "Ты — строгий судья оценки RAG-систем (методология RAGAS). "
        "Оцени ответ ИИ строго по приведённому контексту и верни ТОЛЬКО валидный JSON без пояснений:\n"
        '{"faithfulness": 0.0..1.0, "answer_relevancy": 0.0..1.0, "context_precision": 0.0..1.0, "context_recall": 0.0..1.0_or_null, "comment": "кратко"}'
    )
    user_prompt = (
        f"ВОПРОС/ЗАДАЧА:\n{question[:700]}\n\n"
        f"ИЗВЛЕЧЁННЫЙ КОНТЕКСТ (GraphRAG + СП 31.13330.2021):\n{ctx_joined}\n"
        f"{gt_block}\n"
        f"ОТВЕТ МОДЕЛИ:\n{answer[:2600]}\n\n"
        "Критерии (0.0 — плохо, 1.0 — идеально):\n"
        "- faithfulness: все ли факты, цифры, ID и пункты СП в ответе подтверждаются контекстом (нет галлюцинаций)?\n"
        "- answer_relevancy: насколько полно и по делу ответ решает задачу инженерного аудита?\n"
        "- context_precision: какая доля извлечённых фрагментов контекста действительно полезна и релевантна задаче?\n"
        "- context_recall: покрывает ли контекст все ключевые факты эталона (или null, если эталон не задан)?"
    )

    try:
        resp = requests.post(
            f"{base}/chat/completions",
            json={
                "model": model_name,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.0,
                "max_tokens": 320,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=timeout_sec,
        )
        if not resp.ok:
            return None
        content = resp.json()["choices"][0]["message"]["content"]
        content = re.sub(r"<think>[\s\S]*?</think>", "", content, flags=re.IGNORECASE).strip()
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            return None
        parsed = json.loads(m.group(0))

        def _clamp(v: Any) -> float | None:
            if v is None:
                return None
            try:
                return round(max(0.0, min(1.0, float(v))), 4)
            except (ValueError, TypeError):
                return None

        return {
            "backend": "local_llm_judge",
            "faithfulness": _clamp(parsed.get("faithfulness")),
            "answer_relevancy": _clamp(parsed.get("answer_relevancy")),
            "context_precision": _clamp(parsed.get("context_precision")),
            "context_recall": _clamp(parsed.get("context_recall")) if ground_truth else None,
            "judge_comment": str(parsed.get("comment") or "").strip(),
        }
    except Exception:
        return None


def evaluate_ragas_local(
    question: str,
    answer: str,
    contexts: list[str],
    *,
    ground_truth: str = "",
    llama_url: str = "http://127.0.0.1:8080/v1",
    model_name: str = "local",
    embedding_model: str = "intfloat/multilingual-e5-base",
    use_official_ragas: bool = True,
) -> dict[str, Any]:
    """Оценивает RAG/GraphRAG по метрикам RAGAS.
    Порядок бэкендов:
      1) Официальная библиотека `ragas` поверх локального `llama-server` (если установлена);
      2) Прямой лёгкий LLM-as-a-Judge через `requests` к локальному `llama-server`;
      3) Автономная лексическая оценка (если сервер выключен).
    """
    if use_official_ragas:
        try:
            from langchain_openai import ChatOpenAI  # type: ignore[import-not-found]
            from langchain_huggingface import HuggingFaceEmbeddings  # type: ignore[import-not-found]
            from ragas import EvaluationDataset, SingleTurnSample, evaluate  # type: ignore[import-not-found]
            from ragas.embeddings import LangchainEmbeddingsWrapper  # type: ignore[import-not-found]
            from ragas.llms import LangchainLLMWrapper  # type: ignore[import-not-found]
            from ragas.metrics import (  # type: ignore[import-not-found]
                AnswerRelevancy,
                ContextPrecision,
                ContextRecall,
                Faithfulness,
            )

            llm = LangchainLLMWrapper(
                ChatOpenAI(
                    base_url=llama_url,
                    api_key="local",
                    model=model_name,
                    temperature=0.0,
                    max_tokens=2048,
                )
            )
            emb = LangchainEmbeddingsWrapper(HuggingFaceEmbeddings(model_name=embedding_model))
            sample = SingleTurnSample(
                user_input=question,
                response=answer,
                retrieved_contexts=contexts,
                reference=ground_truth or "",
            )
            metrics = [
                Faithfulness(llm=llm),
                AnswerRelevancy(llm=llm, embeddings=emb),
                ContextPrecision(llm=llm),
            ]
            if ground_truth:
                metrics.append(ContextRecall(llm=llm))

            df = evaluate(dataset=EvaluationDataset(samples=[sample]), metrics=metrics).to_pandas()
            row = df.iloc[0].to_dict()
            return {
                "backend": "ragas",
                "faithfulness": round(float(row.get("faithfulness", 0.0)), 4),
                "answer_relevancy": round(float(row.get("answer_relevancy", 0.0)), 4),
                "context_precision": round(float(row.get("context_precision", 0.0)), 4),
                "context_recall": round(float(row["context_recall"]), 4) if "context_recall" in row else None,
            }
        except Exception:
            pass

    judge_res = _judge_via_local_llama(
        question,
        answer,
        contexts,
        ground_truth=ground_truth,
        llama_url=llama_url,
        model_name=model_name,
    )
    if judge_res is not None:
        return judge_res

    return _offline_lexical_ragas(question, answer, contexts, ground_truth=ground_truth)


def build_facts_ground_truth(facts: dict[str, Any]) -> str:
    """Строит компактный детерминированный эталон (ground truth) из facts для ContextRecall."""
    wb = facts.get("water_balance") or {}
    pa = facts.get("pressure_analysis") or {}
    ppa = facts.get("pipes_analysis") or {}
    pma = facts.get("pumps_analysis") or {}

    parts = [
        f"Город {facts.get('city_name')}: абонентов {wb.get('active_consumer_nodes', 0)}, "
        f"пиковый расход {wb.get('peak_network_demand_m3_h', 0)} м³/ч, суточное потребление {wb.get('total_daily_consumption_m3_day', 0)} м³/сут.",
        f"Напор (СП 31.13330.2021 п. 5.11, п. 5.13): дефицит у {pa.get('real_required_pressure_deficit_count', 0)} абон., "
        f"критический вакуум <-3 м у {pa.get('data_error_below_minus_3m_count', 0)} узлов, избыток >60 м у {pa.get('excess_over_60m_count', 0)} узлов.",
        f"Трубы (СП 31.13330.2021 п. 11.38, п. 11.5): узких мест {ppa.get('bottleneck_pipes_count', 0)} уч., "
        f"перекрыто {ppa.get('closed_zero_flow_pipes_count', 0)} уч., малопроточных {ppa.get('low_velocity_under_01ms_count', 0)} уч.",
        f"Насосы (СП 31.13330.2021 п. 10.3, п. 10.7): активных {pma.get('active_pumps_count', 0)} из {pma.get('total_pumps', 0)}, "
        f"перегрузка {len(pma.get('overloaded_pumps') or [])}, недогрузка {len(pma.get('underloaded_pumps') or [])}.",
    ]
    return " ".join(parts)


def evaluate_report_ragas(
    ai_markdown: str,
    enriched_context: dict[str, Any],
    facts: dict[str, Any],
    *,
    llama_url: str = "http://127.0.0.1:8080/v1",
    model_name: str = "local",
    use_official_ragas: bool = True,
) -> dict[str, Any]:
    """Высокоуровневый запуск RAGAS-оценки для готового отчёта по городу."""
    city = facts.get("city_name", "Сеть")
    question = (
        f"Выполни инженерный гидравлический аудит водопроводной сети «{city}»: "
        "водный баланс, режимы насосов, свободные напоры и дефициты, узкие места трубопроводов "
        "и приоритизированный план мероприятий со ссылками на СП 31.13330.2021."
    )
    contexts = list(enriched_context.get("retrieved_contexts_for_eval") or [])
    if not contexts:
        for cl in (enriched_context.get("normative_sp31_rag_clauses") or []):
            contexts.append(f"[{cl.get('document', 'СП 31.13330.2021')} п. {cl.get('clause_id')}] {cl.get('norm_text', '')}")
    ground_truth = build_facts_ground_truth(facts)
    clean_answer = (ai_markdown or "").split("[SELECTED_DASHBOARDS]", 1)[0].strip()

    return evaluate_ragas_local(
        question=question,
        answer=clean_answer,
        contexts=contexts,
        ground_truth=ground_truth,
        llama_url=llama_url,
        model_name=model_name,
        use_official_ragas=use_official_ragas,
    )
