"""Преобразование Markdown для автономного HTML-отчёта: таблицы, LaTeX, точная типизация кнопок."""
from __future__ import annotations
import html
import re
from ontology.context import clean_object_id

_OBJ_ID_TOKEN_RE = r"(?:(?:node|pipe|pump|valve):)?(?:node_|pipe_|pump_|valve_|source_|tank_|Ju|Pi|Pu|Va|Re|Ta|[ceputvk])?\d{2,}"

_PREFIX_TO_KIND = {
    "node": "node",
    "node_": "node",
    "ju": "node",
    "re": "node",
    "ta": "node",
    "pipe": "pipe",
    "pipe_": "pipe",
    "pi": "pipe",
    "pump": "pump",
    "pump_": "pump",
    "pu": "pump",
    "valve": "valve",
    "valve_": "valve",
    "va": "valve",
}

_TABLE_SEP_CELL_RE = re.compile(r"^:?-{3,}:?$")

_LATEX_SYMBOLS = (
    (r"\\Delta\s*P", "ΔP"),
    (r"\\Delta\s*h", "Δh"),
    (r"\\Delta\s*Q", "ΔQ"),
    (r"\\Delta", "Δ"),
    (r"\\cdot", "·"),
    (r"\\times", "×"),
    (r"\\pm", "±"),
    (r"\\ge(?:q)?", "≥"),
    (r"\\le(?:q)?", "≤"),
    (r"\\ne(?:q)?", "≠"),
    (r"\\approx", "≈"),
    (r"\\to|\\rightarrow", "→"),
    (r"\\infty", "∞"),
    (r"\\pi", "π"),
)


def _strip_kind_and_clean(raw_token: str) -> str:
    token = re.sub(r"^(?:node|pipe|pump|valve):", "", (raw_token or "").strip(), flags=re.IGNORECASE)
    return clean_object_id(token)


def _infer_object_kind(
    raw_token: str,
    context_text: str = "",
    entity_registry: dict[str, str] | None = None,
) -> str:
    low = (raw_token or "").strip().lower()
    m_exp = re.match(r"^(node|pipe|pump|valve):", low)
    if m_exp:
        return m_exp.group(1)

    cid = _strip_kind_and_clean(raw_token)
    if entity_registry and cid in entity_registry:
        return entity_registry[cid]

    for pref, kind in _PREFIX_TO_KIND.items():
        if low.startswith(pref):
            return kind
    ctx = (context_text or "").lower()
    if any(w in ctx for w in ("насос", "агрегат", "скважин", "внс", "пнс")):
        return "pump"
    if any(w in ctx for w in ("труб", "участ", "водовод", "магистрал", "перемычк", "отвод")):
        return "pipe"
    if any(w in ctx for w in ("клапан", "задвижк", "prv", "psv", "fcv", "регулятор")):
        return "valve"
    return "node"


def _format_latex_expr(expr: str) -> str:
    """Преобразует LaTeX-формулу (уже после html.escape) в читаемый HTML/Unicode."""
    s = expr.strip()
    s = re.sub(r"\\(?:text|mathrm|mathbf)\{([^{}]+)\}", r"\1", s)
    s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"(\1)/(\2)", s)
    for pat, repl in _LATEX_SYMBOLS:
        s = re.sub(pat, repl, s)
    s = re.sub(r"_\{([^{}]+)\}", r"<sub>\1</sub>", s)
    s = re.sub(r"\^\{([^{}]+)\}", r"<sup>\1</sup>", s)
    s = re.sub(r"(?<=[A-Za-zА-Яа-я0-9])_([A-Za-zА-Яа-я0-9]+)", r"<sub>\1</sub>", s)
    s = re.sub(r"(?<=[A-Za-zА-Яа-я0-9)])\^([A-Za-z0-9+-]+)", r"<sup>\1</sup>", s)
    s = re.sub(r"\\[,;:! ]", " ", s)
    s = s.replace("{", "").replace("}", "")
    return s.strip()


def _replace_latex_in_escaped(s_escaped: str) -> str:
    if "$" not in s_escaped:
        return s_escaped
    s_escaped = re.sub(
        r"\$\$(.+?)\$\$",
        lambda m: f'<span class="ai-math">{_format_latex_expr(m.group(1))}</span>',
        s_escaped,
    )
    s_escaped = re.sub(
        r"(?<!\\)\$([^$\n]+?)\$",
        lambda m: f'<span class="ai-math">{_format_latex_expr(m.group(1))}</span>',
        s_escaped,
    )
    return s_escaped


def _preprocess_raw_html_leaks(md: str) -> str:
    """Нормализует случайно утекшие из LLM сырые теги <button> и <br> до экранирования HTML."""
    text = md or ""

    def _unwrap_btn(m: re.Match[str]) -> str:
        attrs = m.group(1) or ""
        inner = re.sub(r"<[^>]+>", "", m.group(2) or "").strip()
        m_scroll = re.search(
            r"scrollToTableRow\(\s*[\'\"](node|pipe|pump|valve)[\'\"]\s*,\s*[\'\"]#?([A-Za-z_]*\d+)[\'\"]\s*\)",
            attrs,
            flags=re.IGNORECASE,
        )
        if m_scroll:
            kind = m_scroll.group(1).lower()
            cid = clean_object_id(m_scroll.group(2))
            return f"[{inner or '#' + cid}](table:{kind}:{cid})"
        m_tbl = re.search(r"data-table-id=[\'\"]#?([A-Za-z_]*\d+)[\'\"]", attrs, flags=re.IGNORECASE)
        if m_tbl:
            cid = clean_object_id(m_tbl.group(1))
            return f"[{inner or '#' + cid}](table:{cid})"
        m_map = re.search(r"data-map-id=[\'\"]#?([A-Za-z_]*\d+)[\'\"]", attrs, flags=re.IGNORECASE)
        if m_map:
            cid = clean_object_id(m_map.group(1))
            return f"[{inner or '#' + cid}](map:{cid})"
        return inner

    text = re.sub(r"<button\b([^>]*)>(.*?)</button>", _unwrap_btn, text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    return text


def _split_md_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [cell.strip() for cell in s.split("|")]


def _parse_md_table_alignments(sep_line: str) -> list[str] | None:
    if "|" not in sep_line:
        return None
    cells = _split_md_table_row(sep_line)
    if not cells or not all(_TABLE_SEP_CELL_RE.match(c) for c in cells):
        return None
    aligns: list[str] = []
    for c in cells:
        if c.startswith(":") and c.endswith(":"):
            aligns.append("center")
        elif c.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _markdown_to_clean_html(md: str, entity_registry: dict[str, str] | None = None) -> str:
    lines = _preprocess_raw_html_leaks(md).splitlines()
    out: list[str] = []
    in_ul = False
    in_ol = False

    _MAP_CONTEXT_RE = re.compile(
        r"(на\s+карт|располож|местополож|географ|район|схем[еуа]\s+сет|рядом\s+с|вблизи|маршрут|ветк[иаеу]|контур)",
        flags=re.IGNORECASE,
    )

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def format_inline(text_line: str) -> str:
        cleaned_line = re.sub(
            r"`(\[[^\]]+\]\((?:table|map|filter):[^)]+\))`",
            r"\1",
            text_line,
        )
        s_escaped = html.escape(cleaned_line)
        s_escaped = _replace_latex_in_escaped(s_escaped)

        # 1) Ссылки автофильтрации таблиц: [Текст](filter:nodes:data_error)
        def _make_filter_btn(m: re.Match[str]) -> str:
            lbl, tab, preset = m.group(1), m.group(2), m.group(3)
            return (
                '<button type="button" class="filter-action-link" '
                + f"onclick=\"applyQuickFilterFromAI('{tab}', '{preset}')\" "
                + f'title="Применить фильтр и сортировку в таблице">{lbl} ↗</button>'
            )

        s_escaped = re.sub(
            r"\[([^\]]+)\]\(filter:([a-zA-Z0-9_]+):([a-zA-Z0-9_]+)\)",
            _make_filter_btn,
            s_escaped,
        )

        # 2) Явные ссылки на таблицу
        def _make_table_btn(m: re.Match[str]) -> str:
            label = m.group(1)
            raw_tok = m.group(2)
            cid = _strip_kind_and_clean(raw_tok)
            win = s_escaped[max(0, m.start() - 40): min(len(s_escaped), m.end() + 20)]
            kind = _infer_object_kind(raw_tok, label + " " + win, entity_registry)
            return (
                f'<button type="button" class="object-link" data-table-id="{cid}" data-table-kind="{kind}" '
                + f"onclick=\"scrollToTableRow('{kind}', '{cid}')\" "
                + f'title="Открыть объект #{cid} в таблице">{label}</button>'
            )

        s_escaped = re.sub(
            rf"\[([^\]]+)\]\(table:#?({_OBJ_ID_TOKEN_RE})\)",
            _make_table_btn,
            s_escaped,
            flags=re.IGNORECASE,
        )

        # 3) Явные ссылки на карту
        def _make_map_btn(m: re.Match[str]) -> str:
            lbl = m.group(1)
            cid = _strip_kind_and_clean(m.group(2))
            return (
                f'<button type="button" class="object-link object-link-map" data-map-id="{cid}" '
                f'title="Показать расположение #{cid} на карте">{lbl}</button>'
            )

        s_escaped = re.sub(
            rf"\[([^\]]+)\]\(map:#?({_OBJ_ID_TOKEN_RE})\)",
            _make_map_btn,
            s_escaped,
            flags=re.IGNORECASE,
        )
        s_escaped = re.sub(r"\*\*(.*?)\*\*", r"<strong>\1</strong>", s_escaped)
        s_escaped = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", s_escaped)
        s_escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", s_escaped)

        def _make_ctx_btn(raw_id: str, full_str: str, start_idx: int, end_idx: int) -> str:
            clean = _strip_kind_and_clean(raw_id)
            window = full_str[max(0, start_idx - 70): min(len(full_str), end_idx + 70)]
            if _MAP_CONTEXT_RE.search(window):
                return (
                    f'<button type="button" class="object-link object-link-map" data-map-id="{clean}" '
                    f'title="Показать расположение #{clean} на карте">#{clean}</button>'
                )
            kind = _infer_object_kind(raw_id, window, entity_registry)
            return (
                f'<button type="button" class="object-link" data-table-id="{clean}" data-table-kind="{kind}" '
                + f"onclick=\"scrollToTableRow('{kind}', '{clean}')\" "
                + f'title="Открыть объект #{clean} в таблице (из таблицы — на карту)">#{clean}</button>'
            )

        s_escaped = re.sub(
            rf"<code>#?({_OBJ_ID_TOKEN_RE})</code>",
            lambda m: _make_ctx_btn(m.group(1), s_escaped, m.start(), m.end()),
            s_escaped,
            flags=re.IGNORECASE,
        )
        parts = re.split(r"(<button\b[^>]*>.*?</button>|<code\b[^>]*>.*?</code>|<[^>]+>)", s_escaped, flags=re.IGNORECASE)
        for idx_p in range(0, len(parts), 2):
            seg = parts[idx_p]
            if "#" in seg:
                parts[idx_p] = re.sub(
                    rf"(?<![A-Za-z0-9_])#({_OBJ_ID_TOKEN_RE})\b",
                    lambda m, _seg=seg: _make_ctx_btn(m.group(1), _seg, m.start(), m.end()),
                    seg,
                    flags=re.IGNORECASE,
                )
        return "".join(parts)

    idx = 0
    n_lines = len(lines)
    while idx < n_lines:
        s = lines[idx].strip()
        if not s:
            close_lists()
            idx += 1
            continue

        if "|" in s and (idx + 1) < n_lines:
            aligns = _parse_md_table_alignments(lines[idx + 1].strip())
            if aligns is not None:
                close_lists()
                headers = _split_md_table_row(s)
                th_parts: list[str] = []
                for c_i, h_cell in enumerate(headers):
                    al = aligns[c_i] if c_i < len(aligns) else "left"
                    th_parts.append(f'<th style="text-align:{al}">{format_inline(h_cell)}</th>')
                th_html = "".join(th_parts)
                body_rows_html: list[str] = []
                idx += 2
                while idx < n_lines:
                    row_s = lines[idx].strip()
                    if not row_s or "|" not in row_s:
                        break
                    cells = _split_md_table_row(row_s)
                    tds: list[str] = []
                    for c_i in range(max(len(headers), len(cells))):
                        cell_txt = cells[c_i] if c_i < len(cells) else ""
                        al = aligns[c_i] if c_i < len(aligns) else "left"
                        if c_i == 0 and entity_registry:
                            bare_m = re.fullmatch(r"(?:\*\*)?#?(\d{5,})(?:\*\*)?", cell_txt.strip())
                            if bare_m and bare_m.group(1) in entity_registry:
                                cell_txt = f"**#{bare_m.group(1)}**"
                        tds.append(f'<td style="text-align:{al}">{format_inline(cell_txt)}</td>')
                    row_inner = "".join(tds)
                    body_rows_html.append(f"<tr>{row_inner}</tr>")
                    idx += 1
                tbody_inner = "".join(body_rows_html)
                out.append(
                    f'<div class="ai-table-wrap"><table class="ai-table">'
                    f"<thead><tr>{th_html}</tr></thead>"
                    f"<tbody>{tbody_inner}</tbody>"
                    f"</table></div>"
                )
                continue

        if re.fullmatch(r"[-*_]{3,}", s):
            close_lists()
            out.append('<hr class="ai-hr">')
        elif s.startswith("# "):
            close_lists()
            out.append(f"<h1 class='ai-h1'>{format_inline(s[2:].strip())}</h1>")
        elif s.startswith("## "):
            close_lists()
            out.append(f"<h2 class='ai-h2'>{format_inline(s[3:].strip())}</h2>")
        elif s.startswith("### "):
            close_lists()
            out.append(f"<h3 class='ai-h3'>{format_inline(s[4:].strip())}</h3>")
        elif s.startswith("- ") or s.startswith("* ") or s.startswith("• "):
            if not in_ul:
                close_lists()
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{format_inline(s[2:].strip())}</li>")
        elif re.match(r"^\d+\.\s", s):
            if not in_ol:
                close_lists()
                out.append("<ol>")
                in_ol = True
            content = re.sub(r"^\d+\.\s*", "", s).strip()
            out.append(f"<li>{format_inline(content)}</li>")
        else:
            close_lists()
            out.append(f"<p>{format_inline(s)}</p>")
        idx += 1

    close_lists()
    return "\n".join(out)
