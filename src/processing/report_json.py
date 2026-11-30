"""Быстрая загрузка Report.json AquaBit (поддержка нового валидного UTF-8 сериализатора и старого cp1251 формата)."""
from __future__ import annotations
import codecs
import json
import math
import re
import warnings
from pathlib import Path
from typing import Any, Iterator

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

try:
    import orjson  # type: ignore[import-not-found]
except ImportError:
    orjson = None  # type: ignore[assignment]

_BARE_ID = re.compile(
    r'((?:^|[{,]\s*)"id"\s*:\s*)(?!(?:true|false|null)\b)([A-Za-z][A-Za-z0-9_]*)(\s*[,}])',
    flags=re.MULTILINE,
)
_ALLOWED_GROUPS = ('junc', 'pipe', 'pump', 'valv', 'reserv', 'tank')
_GROUP_ALIASES: dict[str, str] = {
    'junc': 'junc',
    'junction': 'junc',
    'junctions': 'junc',
    'pipe': 'pipe',
    'pipes': 'pipe',
    'pump': 'pump',
    'pumps': 'pump',
    'valv': 'valv',
    'valve': 'valv',
    'valves': 'valv',
    'reserv': 'reserv',
    'rese': 'reserv',
    'reservoir': 'reserv',
    'reservoirs': 'reserv',
    'tank': 'tank',
    'tanks': 'tank',
}
_GROUP_START_RE = re.compile(r'^"(junc|pipe|pump|valv|reserv|rese|tank)"\s*:\s*\[(.*)$')
_NAME_LINE = re.compile(r'^(\s*"name"\s*:\s*")(.*)("\s*[,}]\s*)$', re.DOTALL)
_TRAILING_COMMA_RE = re.compile(r',\s*([}\]])')
_TS_ARRAY_KEYS = frozenset(('head', 'free_pressure', 'pressure', 'demand', 'flow', 'velocity', 'headloss', 'level'))
_TS_ARRAY_KEYS_B = frozenset(k.encode('ascii') for k in _TS_ARRAY_KEYS)
_MULTILINE_TS_START_RE = re.compile(r'"(?:head|free_pressure|pressure|demand|flow|velocity|headloss|level)"\s*:\s*\[\s*\r?\n')


def _canonical_group(raw_key: str) -> str | None:
    return _GROUP_ALIASES.get((raw_key or '').strip().lower())


def _repair_name_line(line: str) -> tuple[str, bool]:
    match = _NAME_LINE.match(line)
    if not match:
        return line, False
    prefix, content, suffix = match.groups()
    if '"' not in content and '\\' not in content:
        return line, False
    try:
        json.loads('"' + content + '"')
        return line, False
    except json.JSONDecodeError:
        pass
    chars = []
    i = 0
    n = len(content)
    while i < n:
        char = content[i]
        if char == '\\':
            nxt = content[i + 1] if i + 1 < n else ''
            if nxt and nxt in '"\\/bfnrt':
                chars.extend((char, nxt))
                i += 2
                continue
            if nxt == 'u' and re.fullmatch(r'[0-9a-fA-F]{4}', content[i + 2 : i + 6]):
                chars.append(content[i : i + 6])
                i += 6
                continue
            chars.append('\\\\')
        elif char == '"':
            chars.append('\\"')
        else:
            chars.append(char)
        i += 1
    repaired = ''.join(chars)
    try:
        json.loads('"' + repaired + '"')
    except json.JSONDecodeError:
        return line, False
    return prefix + repaired + suffix, True


def _detect_encoding(path: Path, sample_bytes: int = 262144) -> str:
    """Быстрая проверка UTF-8 по начальному блоку файла, затем Windows-1251 для старых выгрузок AquaBit."""
    with path.open('rb') as source:
        sample = source.read(sample_bytes)
    if sample.startswith(codecs.BOM_UTF8):
        return 'utf-8-sig'
    try:
        sample[: max(0, len(sample) - 4)].decode('utf-8', errors='strict')
        if all(b < 128 for b in sample):
            decoder = codecs.getincrementaldecoder('utf-8')(errors='strict')
            with path.open('rb') as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    decoder.decode(chunk)
                decoder.decode(b'', final=True)
        return 'utf-8-sig'
    except UnicodeDecodeError:
        return 'cp1251'


def _inspect_json_layout(path: Path, encoding: str) -> tuple[bool, bool]:
    """Возвращает (is_pretty_singleline_ts, has_multiline_arrays) по первым 64 КБ файла."""
    with path.open('r', encoding=encoding, errors='replace') as f:
        head = f.read(65536)
    lines = [ln.strip() for ln in head.splitlines() if ln.strip()]
    if len(lines) < 4:
        return False, False
    has_group_hdr = any(_GROUP_START_RE.match(ln) for ln in lines[:12])
    has_multiline_ts = bool(_MULTILINE_TS_START_RE.search(head))
    return has_group_hdr and not has_multiline_ts, has_multiline_ts


def _parse_object_lines(buf: list[str]) -> dict[str, Any]:
    raw_obj = '\n'.join(buf)
    try:
        return json.loads(raw_obj)
    except json.JSONDecodeError:
        fixed = _BARE_ID.sub(r'\1"\2"\3', raw_obj)
        fixed = _TRAILING_COMMA_RE.sub(r'\1', fixed)
        try:
            return json.loads(fixed)
        except json.JSONDecodeError:
            rep_lines = [_repair_name_line(ln)[0] for ln in fixed.splitlines(keepends=True)]
            return json.loads(_TRAILING_COMMA_RE.sub(r'\1', ''.join(rep_lines)))


def _normalize_loaded_dict_groups(data: dict[str, Any], path: Path) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for raw_k, raw_v in data.items():
        canon = _canonical_group(raw_k)
        if canon is None:
            normalized[raw_k] = raw_v
            continue
        if not isinstance(raw_v, list) or any(not isinstance(item, dict) for item in raw_v):
            raise ValueError(f'{path}: группа {raw_k} должна быть массивом объектов')
        if canon in normalized and isinstance(normalized[canon], list):
            normalized[canon].extend(raw_v)
        else:
            normalized[canon] = raw_v
    if not any(k in normalized for k in _ALLOWED_GROUPS):
        raise ValueError(f'{path}: не найдены известные группы объектов AquaBit')
    return normalized


def load_report_json(path: Path | str, *, allow_large: bool = False) -> dict[str, Any]:
    """Прочитать отчёт целиком (с нормализацией группы rese -> reserv и починкой старого формата)."""
    path = Path(path)
    if path.stat().st_size > 100 * 1024 * 1024 and not allow_large:
        raise ValueError(
            f'{path}: файл больше 100 МиБ; используйте iter_report_objects() '
            'или передайте allow_large=True после оценки памяти.'
        )
    encoding = _detect_encoding(path)
    if orjson is not None and encoding.startswith('utf-8'):
        try:
            raw_b = path.read_bytes()
            if raw_b.startswith(codecs.BOM_UTF8):
                raw_b = raw_b[3:]
            data = orjson.loads(raw_b)
            if not isinstance(data, dict):
                raise ValueError(f'{path}: ожидался JSON-объект с группами объектов сети')
            return _normalize_loaded_dict_groups(data, path)
        except Exception:
            pass

    text = path.read_text(encoding=encoding)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        fixed, count = _BARE_ID.subn(r'\1"\2"\3', text)
        names_count = 0
        repaired_lines = []
        for line in fixed.splitlines(keepends=True):
            if '"name"' in line:
                rep_line, was_rep = _repair_name_line(line)
                if was_rep:
                    names_count += 1
                repaired_lines.append(rep_line)
            else:
                repaired_lines.append(line)
        fixed_all = _TRAILING_COMMA_RE.sub(r'\1', ''.join(repaired_lines))
        data = json.loads(fixed_all)
        if count:
            warnings.warn(f'{path}: исправлено некавыченных id: {count}; исходный файл не изменён.', UserWarning, stacklevel=2)
        if names_count:
            warnings.warn(f'{path}: исправлены кавычки/обратные слеши name: {names_count}; исходный файл не изменён.', UserWarning, stacklevel=2)
    if not isinstance(data, dict):
        raise ValueError(f'{path}: ожидался JSON-объект с группами объектов сети')
    return _normalize_loaded_dict_groups(data, path)


def _try_parse_fast_ts_line(raw_line: bytes) -> tuple[str, Any] | None:
    """Парсит однострочный массив вида b'"head": [197.00, 197.00, ...]' напрямую в np.float32."""
    if np is None:
        return None
    colon = raw_line.find(b':')
    if colon <= 0 or colon > 32:
        return None
    key_b = raw_line[:colon].strip().strip(b'"').lower()
    if key_b not in _TS_ARRAY_KEYS_B:
        return None
    lb = raw_line.find(b'[', colon)
    if lb < 0:
        return None
    rb = raw_line.rfind(b']')
    if rb <= lb:
        return None
    payload = raw_line[lb + 1 : rb].strip().rstrip(b', \t')
    key_str = key_b.decode('ascii')
    if not payload:
        return key_str, np.empty(0, dtype=np.float32)
    if b'"' in payload:
        payload = payload.replace(b'"', b'')
    expected = payload.count(b',') + 1
    arr = np.fromstring(payload.decode('ascii', errors='ignore'), dtype=np.float32, sep=',')
    if arr.size == expected:
        return key_str, arr
    return None


def _iter_valid_json_fast(path: Path, encoding: str, *, as_numpy: bool = True) -> Iterator[tuple[str, dict[str, Any]]]:
    """Быстрая загрузка 100% валидного JSON (новый сериализатор AquaBit, включая многострочные массивы)."""
    data: Any
    if orjson is not None and encoding.startswith('utf-8'):
        raw_b = path.read_bytes()
        if raw_b.startswith(codecs.BOM_UTF8):
            raw_b = raw_b[3:]
        data = orjson.loads(raw_b)
        del raw_b
    else:
        with path.open('r', encoding=encoding, buffering=4 * 1024 * 1024) as f:
            data = json.load(f)

    if not isinstance(data, dict):
        raise ValueError(f'{path}: ожидался JSON-объект с группами объектов сети')

    found_any = False
    use_np = bool(as_numpy and np is not None)
    for raw_key in list(data.keys()):
        canon = _canonical_group(raw_key)
        items = data.pop(raw_key, None)
        if canon is None or not isinstance(items, list):
            continue
        found_any = True
        for item in items:
            if not isinstance(item, dict):
                continue
            if use_np:
                for k, v in list(item.items()):
                    if isinstance(v, list) and v and k.lower() in _TS_ARRAY_KEYS:
                        try:
                            item[k] = np.asarray(v, dtype=np.float32)
                        except (ValueError, TypeError):
                            pass
            yield canon, item
        del items

    if not found_any:
        raise ValueError(f'{path}: не найдены известные группы объектов AquaBit')


def _iter_pretty_report_objects(path: Path, encoding: str, *, as_numpy: bool = True) -> Iterator[tuple[str, dict[str, Any]]]:
    """Потоковый бинарный парсер старого построчного Report.json (с np.fromstring и починкой bare id/name)."""
    current_group: str | None = None
    in_obj = False
    buf: list[str] = []
    fast_ts: dict[str, Any] = {}
    bare_id_count = 0
    names_count = 0
    found_groups: set[str] = set()
    use_fast_np = bool(as_numpy and np is not None)

    with path.open('rb', buffering=4 * 1024 * 1024) as source:
        for raw_line in source:
            if in_obj:
                if use_fast_np and len(raw_line) > 64 and b'[' in raw_line:
                    parsed_ts = _try_parse_fast_ts_line(raw_line)
                    if parsed_ts is not None:
                        fast_ts[parsed_ts[0]] = parsed_ts[1]
                        continue

                line = raw_line.decode(encoding, errors='replace')
                s = line.strip()
                if s == '}' or s == '},':
                    for idx in range(len(buf) - 1, 0, -1):
                        prev = buf[idx].rstrip()
                        if prev:
                            if prev.endswith(','):
                                buf[idx] = prev[:-1]
                            break
                    buf.append('}')
                    obj = _parse_object_lines(buf)
                    if isinstance(obj, dict):
                        if fast_ts:
                            obj.update(fast_ts)
                        yield current_group, obj  # type: ignore[misc]
                    buf.clear()
                    fast_ts.clear()
                    in_obj = False
                    continue

                if len(line) < 512:
                    if '"id"' in line:
                        line, n = _BARE_ID.subn(r'\1"\2"\3', line)
                        bare_id_count += n
                    elif '"name"' in line:
                        line, was_rep = _repair_name_line(line)
                        if was_rep:
                            names_count += 1
                buf.append(line)
                continue

            if not raw_line or raw_line in (b'\r\n', b'\n'):
                continue
            s = raw_line.decode(encoding, errors='replace').strip()
            if not s:
                continue
            if current_group is None:
                m = _GROUP_START_RE.match(s)
                if m:
                    canon_grp = _canonical_group(m.group(1))
                    rest = m.group(2).strip()
                    if canon_grp:
                        found_groups.add(canon_grp)
                        if rest.startswith(']'):
                            continue
                        current_group = canon_grp
                continue

            if s == ']' or s == '],':
                current_group = None
                continue

            if s == '{':
                in_obj = True
                buf.clear()
                fast_ts.clear()
                buf.append('{')
            elif s.startswith('{'):
                if s.endswith('}') or s.endswith('},'):
                    obj = _parse_object_lines([s.rstrip(',')])
                    if isinstance(obj, dict):
                        yield current_group, obj
                else:
                    in_obj = True
                    buf.clear()
                    fast_ts.clear()
                    buf.append(s)

    if bare_id_count:
        warnings.warn(f'{path}: исправлено некавыченных id: {bare_id_count}; исходный файл не изменён.', UserWarning, stacklevel=2)
    if names_count:
        warnings.warn(f'{path}: исправлены кавычки/обратные слеши name: {names_count}; исходный файл не изменён.', UserWarning, stacklevel=2)
    if not found_groups:
        raise ValueError(f'{path}: не найдены известные группы объектов AquaBit')


def iter_report_objects(path: Path | str, *, as_numpy: bool = True) -> Iterator[tuple[str, dict[str, Any]]]:
    """Потоково выдаёт (каноническая_группа, объект).
    Автоматически выбирает оптимальный парсер:
    - старый однострочный формат (Модель Семей, cp1251): бинарный стрим + np.fromstring (~8 сек, низкая RAM);
    - новый сериализатор (Хорезмская, utf-8-sig, многострочные массивы): C-шный json.load / orjson (~3–11 сек).
    """
    path = Path(path)
    encoding = _detect_encoding(path)
    is_singleline_ts, has_multiline_ts = _inspect_json_layout(path, encoding)

    # Новый валидный UTF-8 сериализатор (многострочные массивы или компактный JSON): C-шный парсер быстрее в разы
    if encoding.startswith('utf-8') and (has_multiline_ts or not is_singleline_ts):
        try:
            yield from _iter_valid_json_fast(path, encoding, as_numpy=as_numpy)
            return
        except Exception:
            pass

    if is_singleline_ts or has_multiline_ts:
        yield from _iter_pretty_report_objects(path, encoding, as_numpy=as_numpy)
        return

    data = load_report_json(path, allow_large=True)
    for group in _ALLOWED_GROUPS:
        for item in data.get(group, []) or []:
            yield group, item


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return v if math.isfinite(v) else None
    s = str(val).strip().replace(',', '.')
    if not s or s.lower() in ('nan', 'none', 'null'):
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def _is_numeric_series_list(val: Any) -> bool:
    if np is not None and isinstance(val, np.ndarray):
        return val.ndim == 1 and val.size > 0
    if not isinstance(val, list) or not val:
        return False
    return all((x is None) or (_to_float(x) is not None) for x in val[:8])


def iter_normalized_report_objects(path: Path | str) -> Iterator[dict[str, Any]]:
    from processing.identifiers import clean_object_id, clean_object_name

    for group, raw in iter_report_objects(path, as_numpy=True):
        if not isinstance(raw, dict):
            continue
        oid = str(raw.get('id') or raw.get('ID') or '').strip()
        if not oid:
            continue
        cid = clean_object_id(oid)
        name = clean_object_name(str(raw.get('name') or raw.get('Name') or ''))
        props: dict[str, Any] = dict(raw.get('properties') or {})
        ts: dict[str, Any] = dict(raw.get('time_series') or {})

        for k, v in raw.items():
            if k in ('id', 'ID', 'name', 'Name', 'properties', 'time_series'):
                continue
            kl = k.lower()
            if (np is not None and isinstance(v, np.ndarray)) or (
                isinstance(v, list) and (kl in _TS_ARRAY_KEYS or _is_numeric_series_list(v))
            ):
                ts[kl] = v
            else:
                props.setdefault(k, v)

        yield {
            'id': oid,
            'clean_id': cid,
            'type': group,
            'name': name,
            'properties': props,
            'time_series': ts,
        }


def find_city_report_json(city_dir: Path | str) -> Path | None:
    folder = Path(city_dir)
    if not folder.exists() or not folder.is_dir():
        return None
    json_files = sorted(
        [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == '.json'],
        key=lambda p: (0 if p.name.lower() == 'report.json' else 1, -p.stat().st_size),
    )
    for cand in json_files:
        if cand.name.lower().startswith('facts_'):
            continue
        return cand
    return None


def find_city_digwater(city_dir: Path | str) -> Path | None:
    folder = Path(city_dir)
    if not folder.exists() or not folder.is_dir():
        return None
    dw_files = sorted(
        [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == '.digwater'],
        key=lambda p: -p.stat().st_size,
    )
    return dw_files[0] if dw_files else None
