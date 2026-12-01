"""SQLite-логгер прогонов оценки качества (eval/metrics.db) и генератор автономного HTML-дашборда метрик."""
from __future__ import annotations
import datetime as dt
import html
import json
import sqlite3
from pathlib import Path
from typing import Any

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS eval_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    city TEXT NOT NULL,
    pipeline_version TEXT NOT NULL,
    rag_mode TEXT NOT NULL,
    model_name TEXT NOT NULL,
    latency_sec REAL,
    overall_score REAL,
    ast_completeness REAL,
    id_precision REAL,
    id_recall REAL,
    id_type_accuracy REAL,
    number_consistency REAL,
    norm_accuracy REAL,
    physics_score REAL,
    violations_count INTEGER,
    ragas_backend TEXT,
    ragas_faithfulness REAL,
    ragas_relevancy REAL,
    ragas_ctx_precision REAL,
    ragas_ctx_recall REAL,
    details_json TEXT
);
"""


class EvalMetricsLogger:
    """Хранит историю оценок качества по городам и версиям пайплайна в SQLite и экспортирует HTML-дашборд."""

    def __init__(self, db_path: Path | str = "eval/metrics.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(_SCHEMA_SQL)

    def log_run(
        self,
        *,
        city: str,
        pipeline_version: str,
        rag_mode: str,
        model_name: str,
        domain_metrics: dict[str, Any],
        ragas_metrics: dict[str, Any] | None = None,
        latency_sec: float | None = None,
    ) -> int:
        rm = ragas_metrics or {}
        record = {
            "timestamp": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "city": str(city),
            "pipeline_version": str(pipeline_version),
            "rag_mode": str(rag_mode),
            "model_name": str(model_name),
            "latency_sec": latency_sec if latency_sec is not None else domain_metrics.get("latency_sec"),
            "overall_score": domain_metrics.get("overall_score"),
            "ast_completeness": domain_metrics.get("ast_completeness"),
            "id_precision": domain_metrics.get("id_precision"),
            "id_recall": domain_metrics.get("id_recall"),
            "id_type_accuracy": domain_metrics.get("id_type_accuracy"),
            "number_consistency": domain_metrics.get("number_consistency"),
            "norm_accuracy": domain_metrics.get("norm_accuracy"),
            "physics_score": domain_metrics.get("physics_score"),
            "violations_count": domain_metrics.get("violations_count", 0),
            "ragas_backend": rm.get("backend"),
            "ragas_faithfulness": rm.get("faithfulness"),
            "ragas_relevancy": rm.get("answer_relevancy"),
            "ragas_ctx_precision": rm.get("context_precision"),
            "ragas_ctx_recall": rm.get("context_recall"),
            "details_json": json.dumps(
                {"domain_details": domain_metrics.get("details") or {}, "ragas": rm},
                ensure_ascii=False,
            ),
        }
        cols = list(record.keys())
        placeholders = ", ".join("?" for _ in cols)
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute(
                f"INSERT INTO eval_runs ({', '.join(cols)}) VALUES ({placeholders})",
                [record[c] for c in cols],
            )
            return int(cur.lastrowid or 0)

    def fetch_all_runs(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM eval_runs ORDER BY run_id DESC").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["details"] = json.loads(d.pop("details_json") or "{}")
            except Exception:
                d["details"] = {}
            out.append(d)
        return out

    def export_dashboard_html(self, output_html_path: Path | str = "reports/metrics_dashboard.html") -> Path:
        runs = self.fetch_all_runs()
        out_p = Path(output_html_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        runs_json = json.dumps(runs, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        gen_ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

        html_doc = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AQUABIT_AI — Дашборд метрик качества RAG / GraphRAG</title>
<style>
  :root {{ --bg:#f8fafc; --card:#fff; --ink:#0f172a; --muted:#475569; --line:#e2e8f0; --brand:#0284c7; --ok:#10b981; --warn:#f59e0b; --crit:#ef4444; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--ink); font-variant-numeric:tabular-nums; }}
  .wrap {{ max-width:1400px; margin:0 auto; padding:22px 20px 56px; }}
  .hero {{ background:linear-gradient(135deg,#0f172a 0%,#1e3a8a 100%); color:#fff; border-radius:12px; padding:22px 28px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:14px; }}
  .hero h1 {{ margin:0 0 4px; font-size:22px; }}
  .hero p {{ margin:0; color:#cbd5e1; font-size:13px; }}
  .toolbar {{ display:flex; gap:10px; flex-wrap:wrap; align-items:center; margin-top:16px; }}
  select {{ padding:6px 10px; border:1px solid #cbd5e1; border-radius:6px; background:#fff; font-size:13px; font-weight:600; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; margin-top:16px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px 18px; }}
  .kpi-t {{ font-size:12px; font-weight:700; color:var(--muted); margin-bottom:6px; }}
  .kpi-v {{ font-size:24px; font-weight:800; }}
  .kpi-s {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .charts-row {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(520px,1fr)); gap:16px; margin-top:18px; }}
  .canvas-box {{ width:100%; height:290px; position:relative; }}
  canvas {{ width:100%; height:100%; display:block; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; margin-top:10px; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid #f1f5f9; text-align:left; }}
  th {{ background:#f8fafc; font-weight:700; border-bottom:2px solid var(--line); position:sticky; top:0; }}
  tr:hover td {{ background:#f0f9ff; cursor:pointer; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; }}
  .b-ok {{ background:#dcfce7; color:#166534; }}
  .b-warn {{ background:#fef3c7; color:#92400e; }}
  .b-crit {{ background:#fee2e2; color:#991b1b; }}
  .details-box {{ margin-top:16px; display:none; background:#fff; border:1px solid #7dd3fc; border-left:4px solid var(--brand); border-radius:10px; padding:16px 20px; font-size:13px; }}
</style>
</head>
<body>
<div class="wrap">
  <header class="hero">
    <div>
      <h1>AQUABIT_AI — Дашборд метрик качества (Domain + RAGAS)</h1>
      <p>Локальная БД: <strong>{html.escape(str(self.db_path))}</strong> • Прогонов: <strong id="totalRunsCnt">0</strong> • Обновлено: <strong>{gen_ts}</strong></p>
    </div>
  </header>

  <div class="toolbar">
    <label>Город: <select id="cityFilter" onchange="refreshDashboard()"><option value="ALL">Все города</option></select></label>
    <label>Версия пайплайна: <select id="verFilter" onchange="refreshDashboard()"><option value="ALL">Все версии</option></select></label>
  </div>

  <section class="kpi-grid" id="kpiGrid"></section>

  <section class="charts-row">
    <div class="card">
      <h3 style="margin:0 0 10px;font-size:15px;">Сравнение версий пайплайна (средние метрики 0–100%)</h3>
      <div class="canvas-box"><canvas id="verChart"></canvas></div>
    </div>
    <div class="card">
      <h3 style="margin:0 0 10px;font-size:15px;">Матрица качества по городам (последний прогон)</h3>
      <div class="canvas-box"><canvas id="cityChart"></canvas></div>
    </div>
  </section>

  <div id="runDetailsBox" class="details-box"></div>

  <section class="card" style="margin-top:18px;overflow-x:auto;">
    <h3 style="margin:0 0 6px;font-size:15px;">Журнал прогонов (кликните по строке для разбора нарушений и цифр)</h3>
    <table>
      <thead>
        <tr>
          <th>#</th><th>Дата</th><th>Город</th><th>Версия</th><th>Режим RAG</th><th>Модель</th>
          <th>Overall</th><th>Physics</th><th>Numbers</th><th>Norms</th><th>ID P/R</th><th>AST</th>
          <th>Faith.</th><th>Rel.</th><th>Ctx P/R</th><th>Время, с</th><th>Ошибок</th>
        </tr>
      </thead>
      <tbody id="runsTbody"></tbody>
    </table>
  </section>
</div>

<script>
const RUNS = {runs_json};
document.getElementById('totalRunsCnt').textContent = String(RUNS.length);

(function initFilters() {{
  const cities = [...new Set(RUNS.map(r => r.city))].sort();
  const vers = [...new Set(RUNS.map(r => r.pipeline_version))].sort();
  const cSel = document.getElementById('cityFilter');
  const vSel = document.getElementById('verFilter');
  cities.forEach(c => {{ const o = document.createElement('option'); o.value = c; o.textContent = c; cSel.appendChild(o); }});
  vers.forEach(v => {{ const o = document.createElement('option'); o.value = v; o.textContent = v; vSel.appendChild(o); }});
}})();

function pct(v) {{ return (v === null || v === undefined) ? '—' : (v * 100).toFixed(0) + '%'; }}
function avg(arr) {{ const f = arr.filter(x => typeof x === 'number' && Number.isFinite(x)); return f.length ? f.reduce((a,b)=>a+b,0)/f.length : null; }}
function badgeClass(score100) {{ return score100 >= 85 ? 'b-ok' : (score100 >= 65 ? 'b-warn' : 'b-crit'); }}

function setupCanvas(id) {{
  const c = document.getElementById(id);
  const dpr = window.devicePixelRatio || 1;
  const r = c.parentElement.getBoundingClientRect();
  const w = Math.max(320, r.width), h = Math.max(240, r.height);
  c.width = Math.round(w * dpr); c.height = Math.round(h * dpr);
  const ctx = c.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return {{ ctx, w, h }};
}}

function drawGroupedBars(canvasId, groups, seriesSpecs) {{
  const {{ ctx, w, h }} = setupCanvas(canvasId);
  if (!groups.length) return;
  const pad = {{ l: 44, r: 16, t: 32, b: 40 }};
  const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;

  // Legend
  let lx = pad.l;
  seriesSpecs.forEach(s => {{
    ctx.fillStyle = s.color; ctx.fillRect(lx, 8, 12, 12);
    ctx.fillStyle = '#0f172a'; ctx.font = 'bold 11px sans-serif'; ctx.textAlign = 'left';
    ctx.fillText(s.label, lx + 16, 18);
    lx += ctx.measureText(s.label).width + 32;
  }});

  ctx.strokeStyle = '#e2e8f0'; ctx.fillStyle = '#64748b'; ctx.font = '11px sans-serif';
  for (let i = 0; i <= 4; i++) {{
    const yv = i * 25, y = pad.t + ph - (yv / 100) * ph;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
    ctx.textAlign = 'right'; ctx.fillText(yv + '%', pad.l - 6, y + 4);
  }}

  const gw = pw / groups.length;
  const bw = Math.min(28, (gw - 18) / seriesSpecs.length);
  groups.forEach((g, gi) => {{
    const gx = pad.l + gi * gw + (gw - bw * seriesSpecs.length) / 2;
    seriesSpecs.forEach((s, si) => {{
      const val = Math.max(0, Math.min(100, (g.values[s.key] ?? 0) * (s.scale || 100)));
      const bh = (val / 100) * ph;
      const x = gx + si * bw, y = pad.t + ph - bh;
      ctx.fillStyle = s.color;
      ctx.fillRect(x, y, Math.max(4, bw - 3), bh);
    }});
    ctx.fillStyle = '#0f172a'; ctx.font = 'bold 11px sans-serif'; ctx.textAlign = 'center';
    ctx.fillText(g.label.slice(0, 18), pad.l + gi * gw + gw / 2, h - 14);
  }});
}}

function showRunDetails(run) {{
  const box = document.getElementById('runDetailsBox');
  const dd = (run.details && run.details.domain_details) || {{}};
  const viols = dd.violations || [];
  const mism = (dd.numbers && dd.numbers.mismatches) || [];
  const missedIds = dd.missed_critical_ids || [];
  const badNorms = (dd.norms && dd.norms.bad_refs) || [];
  const vHtml = viols.length ? viols.map(v => `<li><b>[${{v.severity}}] ${{v.type}}:</b> ${{v.message}}</li>`).join('') : '<li>Нарушений физических и форматных инвариантов не обнаружено.</li>';
  const mHtml = mism.length ? mism.map(m => `<li>Узел/объект #${{m.object_id}} (${{m.metric}}): в тексте <b>${{m.claimed}}</b>, эталон <b>${{JSON.stringify(m.expected)}}</b></li>`).join('') : '<li>Расхождений числовых утверждений не выявлено.</li>';
  box.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
      <strong>Детали прогона #${{run.run_id}} — ${{run.city}} (${{run.pipeline_version}} / ${{run.rag_mode}})</strong>
      <button onclick="document.getElementById('runDetailsBox').style.display='none'" style="border:1px solid #cbd5e1;background:#f8fafc;border-radius:6px;padding:2px 8px;cursor:pointer;">Закрыть ×</button>
    </div>
    <div><b>Пропущенные критические ID (Recall):</b> ${{missedIds.length ? missedIds.map(x=>'#'+x).join(', ') : 'нет'}}</div>
    <div><b>Проблемные нормативные ссылки:</b> ${{badNorms.length ? badNorms.join('; ') : 'нет'}}</div>
    <div style="margin-top:8px;"><b>Нарушения (${{viols.length}}):</b><ul style="margin:4px 0 0 18px;">${{vHtml}}</ul></div>
    <div style="margin-top:8px;"><b>Числовые расхождения (${{mism.length}}):</b><ul style="margin:4px 0 0 18px;">${{mHtml}}</ul></div>
  `;
  box.style.display = 'block';
}}

function refreshDashboard() {{
  const cVal = document.getElementById('cityFilter').value;
  const vVal = document.getElementById('verFilter').value;
  const filtered = RUNS.filter(r => (cVal === 'ALL' || r.city === cVal) && (vVal === 'ALL' || r.pipeline_version === vVal));

  const kpi = document.getElementById('kpiGrid');
  const aOv = avg(filtered.map(r => r.overall_score));
  const aPh = avg(filtered.map(r => r.physics_score));
  const aNm = avg(filtered.map(r => r.number_consistency));
  const aNr = avg(filtered.map(r => r.norm_accuracy));
  const aFa = avg(filtered.map(r => r.ragas_faithfulness));
  const aLt = avg(filtered.map(r => r.latency_sec));
  kpi.innerHTML = `
    <div class="card"><div class="kpi-t">Средний Overall Score</div><div class="kpi-v">${{aOv !== null ? aOv.toFixed(1) + ' / 100' : '—'}}</div><div class="kpi-s">По выборке из ${{filtered.length}} прогонов</div></div>
    <div class="card"><div class="kpi-t">Физическая корректность</div><div class="kpi-v">${{pct(aPh)}}</div><div class="kpi-s">Числовая точность: <b>${{pct(aNm)}}</b></div></div>
    <div class="card"><div class="kpi-t">Точность СП 31.13330.2021</div><div class="kpi-v">${{pct(aNr)}}</div><div class="kpi-s">RAGAS Faithfulness: <b>${{pct(aFa)}}</b></div></div>
    <div class="card"><div class="kpi-t">Среднее время генерации</div><div class="kpi-v">${{aLt !== null ? aLt.toFixed(1) + ' сек' : '—'}}</div><div class="kpi-s">Среднее число нарушений: <b>${{(avg(filtered.map(r=>r.violations_count)) ?? 0).toFixed(1)}}</b></div></div>
  `;

  // Group by version
  const byVer = {{}};
  filtered.forEach(r => {{ (byVer[r.pipeline_version] = byVer[r.pipeline_version] || []).push(r); }});
  const verGroups = Object.entries(byVer).map(([ver, list]) => ({{
    label: ver,
    values: {{
      overall: (avg(list.map(x=>x.overall_score)) ?? 0) / 100,
      physics: avg(list.map(x=>x.physics_score)) ?? 0,
      numbers: avg(list.map(x=>x.number_consistency)) ?? 0,
      norms: avg(list.map(x=>x.norm_accuracy)) ?? 0,
      faith: avg(list.map(x=>x.ragas_faithfulness)) ?? 0,
    }}
  }}));
  drawGroupedBars('verChart', verGroups, [
    {{ key:'overall', label:'Overall', color:'#0284c7' }},
    {{ key:'physics', label:'Physics', color:'#10b981' }},
    {{ key:'numbers', label:'Numbers', color:'#6366f1' }},
    {{ key:'norms', label:'СП 2021', color:'#f59e0b' }},
    {{ key:'faith', label:'Faithfulness', color:'#ec4899' }}
  ]);

  // Latest per city
  const latestByCity = {{}};
  filtered.forEach(r => {{ if (!latestByCity[r.city]) latestByCity[r.city] = r; }});
  const cityGroups = Object.entries(latestByCity).map(([city, r]) => ({{
    label: city,
    values: {{
      overall: (r.overall_score ?? 0) / 100,
      physics: r.physics_score ?? 0,
      norms: r.norm_accuracy ?? 0,
      recall: r.id_recall ?? 0,
    }}
  }}));
  drawGroupedBars('cityChart', cityGroups, [
    {{ key:'overall', label:'Overall', color:'#0284c7' }},
    {{ key:'physics', label:'Physics', color:'#10b981' }},
    {{ key:'norms', label:'СП 2021', color:'#f59e0b' }},
    {{ key:'recall', label:'ID Recall', color:'#8b5cf6' }}
  ]);

  const tbody = document.getElementById('runsTbody');
  tbody.innerHTML = '';
  filtered.forEach(r => {{
    const tr = tbody.insertRow();
    tr.onclick = () => showRunDetails(r);
    tr.innerHTML = `
      <td>${{r.run_id}}</td><td>${{r.timestamp}}</td><td><b>${{r.city}}</b></td>
      <td>${{r.pipeline_version}}</td><td>${{r.rag_mode}}</td><td>${{r.model_name}}</td>
      <td><span class="badge ${{badgeClass(r.overall_score || 0)}}">${{(r.overall_score ?? 0).toFixed(1)}}</span></td>
      <td>${{pct(r.physics_score)}}</td><td>${{pct(r.number_consistency)}}</td><td>${{pct(r.norm_accuracy)}}</td>
      <td>${{pct(r.id_precision)}} / ${{pct(r.id_recall)}}</td><td>${{pct(r.ast_completeness)}}</td>
      <td>${{pct(r.ragas_faithfulness)}}</td><td>${{pct(r.ragas_relevancy)}}</td>
      <td>${{pct(r.ragas_ctx_precision)}} / ${{pct(r.ragas_ctx_recall)}}</td>
      <td>${{r.latency_sec !== null ? Number(r.latency_sec).toFixed(1) : '—'}}</td>
      <td><b>${{r.violations_count ?? 0}}</b></td>
    `;
  }});
}}

window.addEventListener('DOMContentLoaded', refreshDashboard);
window.addEventListener('resize', refreshDashboard);
</script>
</body>
</html>
"""
        out_p.write_text(html_doc, encoding="utf-8")
        return out_p
