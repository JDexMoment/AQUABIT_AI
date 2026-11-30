"""Чтение атрибутов, метаданных, топологии, кривых Q-H, графиков и геометрии .digWater."""
from __future__ import annotations
import codecs
import math
import re
import struct
from pathlib import Path
from typing import Any, Iterator
from processing.identifiers import clean_object_id, clean_object_name


class DigWaterFormatError(ValueError):
    """Файл проекта не соответствует поддерживаемому текстовому формату."""


_MODEL_LAYERS = ("Junction", "Pipe", "Pump", "Valve", "Reservoir", "Tank", "Curve", "Customer", "Pattern")
_HEX_RE = re.compile(r"^(?:0[xX])?[0-9a-fA-F]{24,}$")


def _detect_digwater_encoding(path: Path) -> str:
    """По умолчанию .DigWater использует ANSI (cp1251), но поддерживает и UTF-8."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="strict")
    try:
        with path.open("rb") as source:
            chunk = source.read(256 * 1024)
            decoder.decode(chunk, final=len(chunk) < 256 * 1024)
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "cp1251"


def parse_collapsed_list(raw_cell: str) -> dict[str, str]:
    """Разбирает свернутый список пар Ключ=Значение, разделенный спецсимволом ASCII 26 (\x1a)."""
    if not raw_cell:
        return {}
    result: dict[str, str] = {}
    for idx, item in enumerate(raw_cell.split("\x1a")):
        item_s = item.strip()
        if not item_s:
            continue
        if "=" in item_s:
            k, v = item_s.split("=", 1)
            result[k.strip()] = v.strip()
            if idx == 0 and "_primary_key" not in result:
                result["_primary_key"] = k.strip()
                result["_primary_label"] = v.strip()
        elif idx == 0:
            result["_primary_key"] = item_s
            result["_primary_label"] = item_s
    return result


def _normalize_layer_name(raw_layer_key: str) -> str:
    s = raw_layer_key.strip()
    if "\\" in s and "\x08" not in s:
        grp, rest = s.split("\\", 1)
        return f"{grp}\x08{rest}"
    return s


def _is_layer_header_token(part0: str) -> bool:
    if not part0 or part0.lstrip().isdigit():
        return False
    first_item = part0.split("\x1a", 1)[0]
    if "\x08" in first_item:
        return True
    info = parse_collapsed_list(part0)
    name_val = info.get("Name", info.get("_primary_key", ""))
    if "\x08" in name_val or "\\" in name_val:
        return True
    if any(name_val.endswith(lyr) for lyr in _MODEL_LAYERS) and ("Type" in info or "\x1a" in part0):
        return True
    return False


def _extract_layer_name_from_token(part0: str) -> str:
    first_item = part0.split("\x1a", 1)[0]
    if "\x08" in first_item:
        return _normalize_layer_name(first_item.split("=", 1)[0])
    info = parse_collapsed_list(part0)
    if "Name" in info:
        return _normalize_layer_name(info["Name"])
    return _normalize_layer_name(info.get("_primary_key", ""))


def _decode_wkb_or_hex_geometry(hex_token: str) -> list[list[float]] | None:
    """Декодирует бинарную геометрию AquaBit (Point=1 / Polyline=3) и стандартный WKB/EWKB."""
    if not hex_token:
        return None
    s = hex_token.strip()
    if s.startswith(("0x", "0X")):
        s = s[2:]
    if len(s) < 24 or len(s) % 2 != 0:
        return None
    try:
        buf = bytes.fromhex(s)
    except ValueError:
        return None

    # 1. Нативный формат AquaBit: uint32 type (1=Point, 3=Polyline), uint32 n_parts, uint32 n_pts, далее <dd...
    if len(buf) >= 28:
        try:
            g_type, n_parts, n_pts = struct.unpack("<III", buf[:12])
            if g_type in (1, 3) and 1 <= n_parts <= 64 and 1 <= n_pts <= 10000:
                offset = 12
                if len(buf) >= offset + n_pts * 16:
                    pts: list[list[float]] = []
                    for _ in range(n_pts):
                        x, y = struct.unpack("<dd", buf[offset : offset + 16])
                        offset += 16
                        if math.isfinite(x) and math.isfinite(y) and abs(x) < 1e12 and abs(y) < 1e12:
                            pts.append([round(float(x), 4), round(float(y), 4)])
                    if pts and (g_type == 1 or len(pts) >= 2):
                        return pts
        except struct.error:
            pass

    # 2. Фоллбек на стандартный WKB / EWKB
    if buf[0] in (0, 1) and len(buf) >= 21:
        endian = "<" if buf[0] == 1 else ">"
        try:
            raw_type = struct.unpack(endian + "I", buf[1:5])[0]
            has_srid = bool(raw_type & 0x20000000)
            has_z = bool(raw_type & 0x80000000) or (1000 <= (raw_type & 0xFFFF) < 2000) or (3000 <= (raw_type & 0xFFFF) < 4000)
            has_m = bool(raw_type & 0x40000000) or (2000 <= (raw_type & 0xFFFF) < 4000)
            base_type = (raw_type & 0xFFFF) % 1000
            offset = 5 + (4 if has_srid else 0)
            dims = 2 + (1 if has_z else 0) + (1 if has_m else 0)
            step = 8 * dims

            if base_type == 1 and len(buf) >= offset + step:
                coords = struct.unpack(endian + ("d" * dims), buf[offset : offset + step])
                x, y = float(coords[0]), float(coords[1])
                if math.isfinite(x) and math.isfinite(y) and (abs(x) > 1e-9 or abs(y) > 1e-9):
                    return [[round(x, 4), round(y, 4)]]
            elif base_type == 2 and len(buf) >= offset + 4:
                n_pts = struct.unpack(endian + "I", buf[offset : offset + 4])[0]
                offset += 4
                if 1 <= n_pts <= 10000 and len(buf) >= offset + n_pts * step:
                    pts = []
                    for _ in range(n_pts):
                        coords = struct.unpack(endian + ("d" * dims), buf[offset : offset + step])
                        offset += step
                        x, y = float(coords[0]), float(coords[1])
                        if math.isfinite(x) and math.isfinite(y):
                            pts.append([round(x, 4), round(y, 4)])
                    if pts:
                        return pts
        except struct.error:
            pass

    return None


def _extract_column_names(raw_tokens: list[str]) -> list[str]:
    """Извлекает только реально хранимые в строках колонки (исключая виртуальные с Method=)."""
    end = len(raw_tokens)
    while end > 0 and not raw_tokens[end - 1].strip():
        end -= 1
    cols: list[str] = []
    for idx, part in enumerate(raw_tokens[:end]):
        meta_parts = part.split("\x1a")
        # Столбцы с Method=... — расчётные/виртуальные, AquaBit не записывает их в строки данных
        if any(mp.strip().lower().startswith("method=") and mp.strip().split("=", 1)[1] for mp in meta_parts[1:]):
            continue
        name = meta_parts[0].split("=", 1)[0].strip()
        cols.append(name if name else f"_col_{idx}")
    return cols


def iter_digwater_objects(path: Path | str) -> Iterator[tuple[str, str, dict[str, str]]]:
    """Потоково обходит объекты всех слоёв файла .digWater, выдавая (layer, object_id, fields)."""
    path = Path(path)
    if not path.exists() or not path.is_file():
        return
    enc = _detect_digwater_encoding(path)
    # splitlines() нельзя: он считает спецсимвол 0x1a концом строки.
    with path.open("r", encoding=enc, errors="replace", newline="") as stream:
        layer: str | None = None
        columns: list[str] = []
        awaiting_columns_line = False
        for _line_no, raw in enumerate(stream, 1):
            line = raw.rstrip("\r\n")
            if not line:
                layer, columns = None, []
                awaiting_columns_line = False
                continue
            parts = line.split("\t")
            if _is_layer_header_token(parts[0]):
                layer = _extract_layer_name_from_token(parts[0])
                has_inline_cols = any(p.strip() for p in parts[1:])
                if has_inline_cols:
                    columns = _extract_column_names(parts[1:])
                    awaiting_columns_line = False
                else:
                    columns = []
                    awaiting_columns_line = True
                continue

            if awaiting_columns_line and layer is not None and not parts[0].lstrip().isdigit():
                first_col = parts[0].split("\x1a", 1)[0].split("=", 1)[0].strip().lower()
                if first_col in ("", "id", "код", "objid", "objectid", "#"):
                    columns = _extract_column_names(parts[1:])
                else:
                    columns = _extract_column_names(parts)
                awaiting_columns_line = False
                continue

            if layer is None or not parts[0].strip().isdigit():
                continue

            obj_id = parts[0].strip()
            cells = parts[1:]
            fields = dict(zip(columns, cells[: len(columns)]))

            # Хвостовая геометрия (последнее поле за пределами хранимых колонок)
            if len(cells) > len(columns):
                for tail_part in cells[len(columns) :]:
                    tail_geom = tail_part.strip()
                    if tail_geom:
                        fields["_hex_geom"] = tail_geom
                        break
            if "_hex_geom" not in fields:
                for gk in ("Geom", "Geometry", "Shape", "WKB", "geom", "geometry", "shape"):
                    gv = fields.get(gk, "").strip()
                    if gv:
                        fields["_hex_geom"] = gv
                        break
            yield layer, obj_id, fields


def read_object_names(path: Path | str) -> dict[str, str]:
    """Имена по точному числовому ID. Не объединяет объекты разных проектов."""
    names: dict[str, str] = {}
    seen_layer: dict[str, str] = {}
    valid_layers = {f"Model\x08{name}" for name in ("Junction", "Pipe", "Pump", "Valve", "Reservoir", "Tank")}
    for layer, object_id, fields in iter_digwater_objects(path):
        if layer not in valid_layers:
            continue
        name = (fields.get("Name") or fields.get("Наименование") or fields.get("Имя") or "").strip()
        if name:
            if object_id in names and seen_layer.get(object_id) == layer and names[object_id] != name:
                raise DigWaterFormatError(f"Повторяющийся ID {object_id} с разными именами: {path}")
            names.setdefault(object_id, name)
            seen_layer.setdefault(object_id, layer)
    return names


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip().replace(",", ".")
    if not s or s.lower() in ("nan", "none", "null"):
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def _parse_float_list(raw: str) -> list[float]:
    if not raw:
        return []
    out: list[float] = []
    for tok in re.split(r"[\x1a;]+", raw):
        t = tok.strip()
        if not t:
            continue
        if "=" in t:
            t = t.split("=", 1)[1].strip()
        fv = _safe_float(t)
        if fv is not None:
            out.append(fv)
    return out


def _parse_demand_entries(raw_demand: str, raw_pattern: str) -> list[tuple[float, str]]:
    """Разбирает Group=Demand поля (одиночные или \x1a-списки пар (отбор, график))."""
    if not raw_demand:
        return []
    dem_tokens = [t.strip() for t in raw_demand.split("\x1a")]
    pat_tokens = [t.strip() for t in raw_pattern.split("\x1a")] if raw_pattern else []
    entries: list[tuple[float, str]] = []
    for idx, d_tok in enumerate(dem_tokens):
        if not d_tok:
            continue
        if "=" in d_tok:
            d_tok = d_tok.split("=", 1)[1].strip()
        qv = _safe_float(d_tok)
        if qv is None:
            continue
        p_tok = pat_tokens[idx] if idx < len(pat_tokens) else (pat_tokens[-1] if pat_tokens else "")
        if "=" in p_tok:
            p_tok = p_tok.split("=", 1)[0].strip()
        entries.append((float(qv), p_tok.strip()))
    return entries


def _get_field_ci(fields: dict[str, str], *candidates: str) -> str:
    for c in candidates:
        if c in fields and fields[c] != "":
            return fields[c]
    lower_map = {k.lower(): v for k, v in fields.items()}
    for c in candidates:
        cl = c.lower()
        if cl in lower_map and lower_map[cl] != "":
            return lower_map[cl]
    for c in candidates:
        cl = c.lower()
        for k, v in lower_map.items():
            if cl in k and v != "":
                return v
    return ""


_LAYER_ID_PREFIXES: dict[str, tuple[str, ...]] = {
    "Junction": ("c", "Ju"),
    "Pipe": ("e", "Pi"),
    "Pump": ("p", "Pu"),
    "Valve": ("v", "Va"),
    "Reservoir": ("e", "Re"),
    "Tank": ("k", "Ta"),
    "Curve": ("u",),
    "QHCurve": ("u",),
    "Customer": ("c", "Ju"),
}


def parse_digwater_metadata_and_topology(
    digwater_path: Path | str | None,
    node_ids: set[str] | None = None,
    pipe_ids: set[str] | None = None,
    pump_ids: set[str] | None = None,
    extra_node_ids: set[str] | None = None,
    *,
    node_ids_set: set[str] | None = None,
    pipe_ids_set: set[str] | None = None,
    pump_ids_set: set[str] | None = None,
) -> dict[str, Any]:
    """Полный разбор .DigWater: паспорта объектов, Group=Demand, Table\x08QHCurve,
    Table\x08DPattern, Model\x08Option, статусы, топология и нативная геометрия.
    """
    meta: dict[str, Any] = {
        "model_info": {},
        "layer_groups": {},
        "options": {},
        "status_lookup": {},
        "headloss_lookup": {},
        "vol_unit_lookup": {},
        "dem_zones": {},
        "dpatterns": {},
        "ppatterns": {},
        "spatterns": {},
        "names": {},
        "links": [],
        "nodes": {},
        "link_ends": {},
        "closed_links": set(),
        "reservoir_clean_ids": set(),
        "tank_clean_ids": set(),
        "node_attrs": {},
        "pipe_attrs": {},
        "pump_attrs": {},
        "valve_attrs": {},
        "reservoir_attrs": {},
        "tank_attrs": {},
        "customer_attrs": {},
        "qh_curves": {},
    }
    if not digwater_path:
        return meta
    path = Path(digwater_path)
    if not path.exists() or not path.is_file():
        return meta

    enc = _detect_digwater_encoding(path)
    with path.open("r", encoding=enc, errors="replace", newline="") as stream:
        block_idx = 0
        in_block = False
        for raw in stream:
            line = raw.rstrip("\r\n")
            if not line:
                if in_block:
                    block_idx += 1
                    in_block = False
                    if block_idx >= 2:
                        break
                continue
            in_block = True
            if "\t" in line or "\x08" in line or "\x1a" in line:
                break
            if "=" in line:
                k, v = line.split("=", 1)
                if block_idx == 0:
                    meta["model_info"][k.strip()] = v.strip()
                elif block_idx == 1:
                    meta["layer_groups"][k.strip()] = v.strip()

    raw_links: list[tuple[str, str, str, list[list[float]] | None]] = []
    pending_status_checks: list[tuple[str, str, str]] = []  # (short_layer, cid, status_raw)

    for layer, object_id, fields in iter_digwater_objects(path):
        if layer.startswith(("Edit\x08", "Legend\x08", "Satellite\x08", "Overlay\x08")):
            continue
        cid = clean_object_id(object_id)
        if not cid:
            continue
        group_name, short_layer = layer.split("\x08", 1) if "\x08" in layer else ("", layer)

        # --- Справочники Settings ---
        if group_name == "Settings":
            if short_layer == "Status":
                meta["status_lookup"][cid] = {
                    "Name": fields.get("Name", "").strip(),
                    "Pipe": fields.get("Pipe", "").strip(),
                    "Pump": fields.get("Pump", "").strip(),
                    "Valve": fields.get("Valve", "").strip(),
                }
            elif short_layer == "Headloss":
                meta["headloss_lookup"][cid] = (fields.get("Name", "").strip(), fields.get("Capt", "").strip())
            elif short_layer == "VolUnit":
                meta["vol_unit_lookup"][cid] = (fields.get("Name", "").strip(), fields.get("Capt", "").strip())
            continue

        # --- Таблицы кривых и графиков (Table\x08*) ---
        if group_name == "Table":
            nm = clean_object_name(fields.get("Name", ""))
            if short_layer in ("QHCurve", "Curve"):
                xs = _parse_float_list(fields.get("X", ""))
                ys = _parse_float_list(fields.get("Y", ""))
                pts = list(zip(xs, ys))
                if pts:
                    meta["qh_curves"][cid] = pts
                    meta["qh_curves"][f"u{cid}"] = pts
                    if nm:
                        meta["qh_curves"].setdefault(nm, pts)
                        meta["names"].setdefault(cid, nm)
            elif short_layer == "DPattern":
                vals = _parse_float_list(fields.get("Data", ""))
                if vals:
                    meta["dpatterns"][cid] = vals
                    if nm:
                        meta["dpatterns"][nm] = vals
            elif short_layer == "PPattern":
                vals = _parse_float_list(fields.get("Data", ""))
                if vals:
                    meta["ppatterns"][cid] = vals
            elif short_layer == "SPattern":
                vals = _parse_float_list(fields.get("Data", ""))
                if vals:
                    meta["spatterns"][cid] = vals
            continue

        # --- Настройки расчёта и зоны потребления ---
        if short_layer == "Option":
            meta["options"] = {
                "duration_sec": _safe_float(fields.get("Duration")),
                "hydraulic_timestep_sec": _safe_float(fields.get("Hydraulic Timestep")),
                "pattern_timestep_sec": _safe_float(fields.get("Pattern Timestep")),
                "report_timestep_sec": _safe_float(fields.get("Report Timestep")),
                "demand_multiplier": _safe_float(fields.get("Demand Multiplier")) or 1.0,
                "headloss_code": str(fields.get("Headloss") or "").strip(),
                "vol_unit_code": str(fields.get("VolUnit") or "").strip(),
                "default_pattern": str(fields.get("Pattern") or "").strip(),
                "raw": {k: v for k, v in fields.items() if v != ""},
            }
            continue

        if short_layer == "DemZone":
            meta["dem_zones"][cid] = {
                "name": clean_object_name(fields.get("Name", "")),
                "norm_volume": _safe_float(fields.get("NormVolume")),
            }
            continue

        raw_name = _get_field_ci(fields, "Name", "Наименование", "Имя", "Caption", "Title").strip()
        clean_nm = clean_object_name(raw_name)
        if clean_nm and short_layer in _LAYER_ID_PREFIXES:
            meta["names"].setdefault(cid, clean_nm)
            meta["names"].setdefault(object_id, clean_nm)
            for pref in _LAYER_ID_PREFIXES[short_layer]:
                meta["names"][f"{pref}{cid}"] = clean_nm

        xv = _safe_float(fields.get("X")) if "X" in fields else None
        yv = _safe_float(fields.get("Y")) if "Y" in fields else None
        geom_pts = _decode_wkb_or_hex_geometry(fields.get("_hex_geom", ""))

        if short_layer in ("Junction", "Reservoir", "Tank"):
            pt: list[float] | None = None
            if xv is not None and yv is not None:
                pt = [xv, yv]
            elif geom_pts and len(geom_pts) >= 1:
                pt = geom_pts[0]
            if pt is not None:
                meta["nodes"][cid] = pt
                if short_layer == "Junction":
                    meta["nodes"][f"c{cid}"] = pt
                    meta["nodes"][f"Ju{cid}"] = pt

            elev_v = _safe_float(fields.get("Elevation") or fields.get("Elev") or _get_field_ci(fields, "Z", "Отметка"))
            req_p = _safe_float(fields.get("ReqPress") or fields.get("RequiredPressure"))
            floors_v = _safe_float(fields.get("Floors") or fields.get("Этажность"))
            raw_dem = fields.get("Demand") or _get_field_ci(fields, "BaseDemand", "Потребление", "Расход")
            raw_pat = fields.get("Pattern") or _get_field_ci(fields, "Schedule", "График")
            demand_entries = _parse_demand_entries(raw_dem, raw_pat)
            demand_sum = sum(q for q, _ in demand_entries) if demand_entries else _safe_float(raw_dem)
            patterns_list = [p for _, p in demand_entries if p]
            head_v = _safe_float(_get_field_ci(fields, "Head", "H", "Напор", "InitLevel", "Level"))
            addr_v = _get_field_ci(fields, "Addr", "Address", "Адрес", "Street", "Улица").strip()

            attr_dict = {
                "id": cid,
                "name": clean_nm,
                "address": addr_v,
                "elev": elev_v,
                "elevation_m": elev_v,
                "req_press": req_p,
                "required_pressure_m": req_p,
                "floors": int(round(floors_v)) if floors_v and floors_v > 0 else None,
                "demand": demand_sum,
                "base_demand_m3_h": demand_sum,
                "demand_entries": demand_entries,
                "pattern": patterns_list[0] if patterns_list else raw_pat.strip(),
                "patterns": patterns_list,
                "schedule": patterns_list[0] if patterns_list else raw_pat.strip(),
                "dem_zone": fields.get("DemZone", "").strip(),
                "head": head_v,
                "head_m": head_v if head_v is not None else elev_v,
                "x": pt[0] if pt else None,
                "y": pt[1] if pt else None,
            }
            if short_layer == "Junction":
                meta["node_attrs"][cid] = attr_dict
            elif short_layer == "Reservoir":
                meta["reservoir_clean_ids"].add(cid)
                meta["reservoir_attrs"][cid] = attr_dict
                if pt is not None:
                    meta["nodes"][f"e{cid}"] = pt
                    meta["nodes"][f"Re{cid}"] = pt
            elif short_layer == "Tank":
                meta["tank_clean_ids"].add(cid)
                meta["tank_attrs"][cid] = attr_dict
                if pt is not None:
                    meta["nodes"][f"k{cid}"] = pt
                    meta["nodes"][f"Ta{cid}"] = pt

        elif short_layer == "Customer":
            node_ref = clean_object_id(_get_field_ci(fields, "Node", "Junction", "Junc", "Узел", "NodeID").strip())
            dem_c = _safe_float(_get_field_ci(fields, "Demand", "BaseDemand", "Потребление", "Расход"))
            fl_c = _safe_float(_get_field_ci(fields, "Floors", "Stage", "Этажность", "Этажи"))
            addr_c = _get_field_ci(fields, "Address", "Адрес", "Street", "Улица").strip()
            meta["customer_attrs"][cid] = {
                "id": cid, "name": clean_nm, "node_id": node_ref,
                "demand": dem_c, "floors": int(round(fl_c)) if fl_c and fl_c > 0 else None, "address": addr_c,
            }
            if node_ref:
                if clean_nm:
                    meta["names"].setdefault(node_ref, clean_nm)
                    meta["names"].setdefault(f"Ju{node_ref}", clean_nm)
                n_entry = meta["node_attrs"].setdefault(node_ref, {"id": node_ref, "name": clean_nm})
                if dem_c is not None and dem_c > 0:
                    prev_d = n_entry.get("base_demand_m3_h") or 0.0
                    n_entry["base_demand_m3_h"] = float(prev_d) + float(dem_c)
                    n_entry["demand"] = n_entry["base_demand_m3_h"]
                if fl_c and fl_c > 0 and not n_entry.get("floors"):
                    n_entry["floors"] = int(round(fl_c))

        elif short_layer in ("Pipe", "Pump", "Valve"):
            sn_raw = _get_field_ci(fields, "Start", "Node1", "StartNode", "FromNode", "Начало").strip()
            en_raw = _get_field_ci(fields, "Finish", "End", "Node2", "EndNode", "ToNode", "Конец").strip()
            sn_cid = clean_object_id(sn_raw)
            en_cid = clean_object_id(en_raw)
            ltype = short_layer.upper()
            if sn_cid and en_cid:
                for key_id in [cid, object_id] + [f"{pref}{cid}" for pref in _LAYER_ID_PREFIXES[short_layer]]:
                    meta["link_ends"][key_id] = (sn_cid, en_cid, ltype)

            status_raw = fields.get("Status", "").strip()
            if status_raw:
                pending_status_checks.append((short_layer, cid, status_raw))
            is_closed = status_raw.upper() in ("CLOSED", "ЗАКРЫТ", "ЗАКРЫТА", "ВЫКЛ", "OFF", "FALSE")

            if short_layer == "Pipe":
                if is_closed:
                    meta["closed_links"].update((cid, f"e{cid}", f"Pi{cid}"))
                d_val = _safe_float(_get_field_ci(fields, "Diameter", "Diam", "D", "Диаметр"))
                l_val = _safe_float(_get_field_ci(fields, "Length", "Len", "L", "Длина"))
                c_val = _safe_float(_get_field_ci(fields, "Roughness", "Rough", "C", "Шероховатость"))
                meta["pipe_attrs"][cid] = {
                    "id": cid, "name": clean_nm,
                    "start": sn_cid, "finish": en_cid, "start_node": sn_cid, "end_node": en_cid,
                    "diam": d_val, "diameter_mm": d_val, "len": l_val, "length_m": l_val,
                    "rough": c_val, "roughness_c": c_val,
                    "material": fields.get("Material", "").strip(),
                    "status_raw": status_raw,
                    "status": "CLOSED" if is_closed else "OPEN",
                    "is_closed": is_closed,
                }
                raw_links.append((cid, sn_cid, en_cid, geom_pts))
            elif short_layer == "Pump":
                curve_id = clean_object_id(fields.get("Curve", "").strip())
                meta["pump_attrs"][cid] = {
                    "id": cid, "name": clean_nm,
                    "start": sn_cid, "finish": en_cid, "start_node": sn_cid, "end_node": en_cid,
                    "curve_id": curve_id,
                    "pattern_id": fields.get("Pattern", "").strip(),
                    "press_pattern_id": fields.get("PressPattern", "").strip(),
                    "pump_group_id": fields.get("PumpGroup", "").strip(),
                    "status_raw": status_raw,
                    "status": "CLOSED" if is_closed else "OPEN",
                }
                raw_links.append((cid, sn_cid, en_cid, geom_pts))
            elif short_layer == "Valve":
                vtype = _get_field_ci(fields, "Type", "ValveType", "Тип").strip() or "PRV"
                vset = _safe_float(_get_field_ci(fields, "Setting", "Set", "Уставка", "Настройка"))
                meta["valve_attrs"][cid] = {
                    "id": cid, "name": clean_nm,
                    "start": sn_cid, "finish": en_cid, "start_node": sn_cid, "end_node": en_cid,
                    "type": vtype, "type_code": vtype, "setting": vset,
                    "status_raw": status_raw,
                    "status": "CLOSED" if is_closed else "OPEN",
                }
                raw_links.append((cid, sn_cid, en_cid, geom_pts))

        elif short_layer == "Curve":
            xs = _parse_float_list(fields.get("X", ""))
            ys = _parse_float_list(fields.get("Y", ""))
            pts = list(zip(xs, ys))
            if pts:
                meta["qh_curves"][cid] = pts
                meta["qh_curves"][f"u{cid}"] = pts

    # Доразрешаем числовые коды Status через Settings\x08Status
    status_lookup = meta["status_lookup"]
    for short_layer, cid, st_raw in pending_status_checks:
        st_rec = status_lookup.get(st_raw)
        if not st_rec:
            continue
        st_txt = (st_rec.get(short_layer) or st_rec.get("Name") or "").lower()
        is_cl = any(w in st_txt for w in ("закрыт", "closed", "выкл", "off"))
        if is_cl and short_layer == "Pipe":
            meta["closed_links"].update((cid, f"e{cid}", f"Pi{cid}"))
            if cid in meta["pipe_attrs"]:
                meta["pipe_attrs"][cid]["is_closed"] = True
                meta["pipe_attrs"][cid]["status"] = "CLOSED"

    # Расшифровка настроек модели (формула потерь, единицы)
    opts = meta["options"]
    if opts:
        hl_pair = meta["headloss_lookup"].get(opts.get("headloss_code", ""))
        vu_pair = meta["vol_unit_lookup"].get(opts.get("vol_unit_code", ""))
        if hl_pair:
            opts["headloss_formula"] = f"{hl_pair[1]} ({hl_pair[0]})" if hl_pair[1] else hl_pair[0]
        if vu_pair:
            opts["vol_unit"] = f"{vu_pair[1]} ({vu_pair[0]})" if vu_pair[1] else vu_pair[0]

    for lid, sn_cid, en_cid, geom_pts in raw_links:
        if geom_pts and len(geom_pts) >= 2:
            meta["links"].append([lid, geom_pts])
            if sn_cid and sn_cid not in meta["nodes"]:
                meta["nodes"][sn_cid] = geom_pts[0]
            if en_cid and en_cid not in meta["nodes"]:
                meta["nodes"][en_cid] = geom_pts[-1]
        elif sn_cid and en_cid:
            p1 = meta["nodes"].get(sn_cid)
            p2 = meta["nodes"].get(en_cid)
            if p1 and p2:
                meta["links"].append([lid, [p1, p2]])

    return meta