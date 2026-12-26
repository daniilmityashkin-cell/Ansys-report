"""Загрузка и проверка исходных данных проекта (project.yaml + CSV)."""
from __future__ import annotations
import csv
import re
from dataclasses import dataclass
from pathlib import Path
import yaml


class ProjectError(ValueError):
    pass


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        raise ProjectError(f"Не найден файл: {path}")
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@dataclass
class Project:
    root: Path
    raw: dict
    survey_full: list[list[float]]    # [belt][point], мм
    survey_empty: list[list[float]]
    results: list[dict]               # по поясам: belt, fiber, equivalent, membrane
    results_empty: list[dict] | None = None   # то же для пустого резервуара (необязательно)
    stability: list[dict] | None = None       # [{case, k}] — из yaml или stability.csv

    @property
    def has_results(self) -> bool:
        return bool(self.results)

    @property
    def report(self): return self.raw["report"]
    @property
    def tank(self): return self.raw["tank"]
    @property
    def material(self): return self.raw["material"]
    @property
    def loads(self): return self.raw.get("loads", {})


def _load_survey(path: Path, n_belts: int, n_points: int) -> list[list[float]]:
    rows = _read_csv(path)
    if len(rows) != n_points:
        raise ProjectError(f"{path.name}: ожидалось {n_points} точек на пояс, найдено {len(rows)}")
    belts = []
    for b in range(1, n_belts + 1):
        key = f"belt{b}"
        if key not in rows[0]:
            raise ProjectError(f"{path.name}: нет столбца {key}")
        try:
            belts.append([float(r[key].replace(",", ".")) for r in rows])
        except ValueError as e:
            raise ProjectError(f"{path.name}, {key}: нечисловое значение ({e})")
    return belts


def write_survey_csv(path: Path, survey: list[list[float]]) -> Path:
    """CSV замеров: строки — точки, столбцы belt1…beltN, отклонения стенки от вертикали в мм."""
    n_pts = len(survey[0])
    lines = [",".join(f"belt{b}" for b in range(1, len(survey) + 1))]
    for j in range(n_pts):
        lines.append(",".join(f"{survey[b][j]:g}" for b in range(len(survey))))
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Path(path)


def load_project(yaml_path: str | Path) -> Project:
    yaml_path = Path(yaml_path)
    root = yaml_path.parent
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    for sec in ("report", "tank", "material", "survey"):
        if sec not in raw:
            raise ProjectError(f"В project.yaml нет раздела '{sec}'")
    md = _apply_ansys(raw, root)
    _apply_report_steel(raw)
    t = raw["tank"]
    n = len(t["belts_thickness"])
    if abs(n * t["belt_height"] - t["wall_height"]) > 1:
        raise ProjectError(f"{n} поясов × {t['belt_height']} мм ≠ высоте стенки {t['wall_height']} мм")
    s = raw["survey"]
    full_file = s.get("full")
    full_path = root / str(full_file) if full_file else None
    n_pts = int(s.get("points_per_belt") or 15)
    if full_path and full_path.exists() and s.get("empty") in (None, "auto"):
        csv_rows = _read_csv(full_path)
        if csv_rows:
            n_pts = len(csv_rows)
            s["points_per_belt"] = n_pts
    full = _load_survey(full_path, n, n_pts) if full_path and full_path.exists() else None
    if md is not None and (s.get("empty") in (None, "auto") or not (root / str(s["empty"])).exists()):
        from . import ansys_import as ai
        empty = ai.survey_from_rings(md, t["diameter"] / 2000, n_pts, s.get("start_angle", 85))
        if len(empty) != n:
            raise ProjectError(f"Из Ansys получено колец: {len(empty)}, поясов в модели: {n} (запустите export_model_data.py заново)")
    else:
        empty = _load_survey(root / s["empty"], n, n_pts)
    if full is None:      # замеров «полного» нет — форма как у пустого (без дополнительной деформации)
        full = [row[:] for row in empty]
    rr = raw.setdefault("results", {})
    rr.setdefault("required_k", 1.0)
    if md is not None and "max_fill_m" not in rr and raw["tank"].get("fill_level"):
        rr["max_fill_m"] = raw["tank"]["fill_level"] / 1000
    res = _load_belts(root / rr["full"], n) if rr.get("full") and (root / rr["full"]).exists() else []
    res_empty = _load_belts(root / rr["empty"], n) if rr.get("empty") and (root / rr["empty"]).exists() else None
    return Project(root, raw, full, empty, res, res_empty, _load_stability(root, rr) if res else [])


def _apply_report_steel(raw: dict) -> None:
    """Сталь, введённая заказчиком в «Данных для отчёта» (report_data.steel), приоритетнее Engineering Data и запасных значений."""
    st = (raw.get("report_data") or {}).get("steel") or {}
    m = raw.setdefault("material", {})
    for k in ("name", "standard", "density", "young_modulus_mpa", "poisson", "ultimate_mpa", "yield_mpa", "elongation_pct", "thickness_range"):
        v = st.get(k)
        if v not in (None, ""):
            m[k] = int(v) if isinstance(v, float) and v.is_integer() else v
            m["source_entered"] = True


def _apply_ansys(raw: dict, root: Path):
    """Если в project.yaml есть раздел ansys.model_data — геометрия, сетка и нагрузки берутся из проекта Ansys."""
    a = raw.get("ansys")
    if not a or not a.get("model_data"):
        return None
    from . import ansys_import as ai
    md = ai.load_model_data(root / a["model_data"])
    t = raw.setdefault("tank", {})
    belts = ai.belt_bodies(md)
    if not belts:
        raise ProjectError("В model_data.json нет тел p1…p12 (пояса стенки)")
    t["belts_thickness"] = [b["thickness_mm"] for b in belts]
    for key, body in (("bottom_thickness", "dno"), ("edge_thickness", "okrayka")):
        v = ai.body_thickness_mm(md, body)
        if v is not None:
            t[key] = v
    xmax = (md.get("bbox") or {}).get("xmax")
    hw = _wall_height_from_loads()          # габарит модели включает купол крыши, высоту стенки берём из данных нагрузок
    if hw:
        t["wall_height"] = round(hw)
        t["belt_height"] = round(hw / len(belts))
    elif xmax:
        t["wall_height"] = round(xmax * 1000)
        t["belt_height"] = round(xmax * 1000 / len(belts))
    t["diameter"] = a.get("nominal_diameter_mm") or round(2 * ai.mean_radius_m(md) * 100) * 10
    an_name, loads = ai.loads(md, a.get("analysis_full"))
    raw["loads_ansys"] = {"analysis": an_name, "items": loads, "labels": a.get("load_labels", {})}
    hydro = next((x for x in loads if x["type"] == "HydrostaticPressure" and not x["suppressed"]), None)
    if hydro:
        t["fill_level"] = round(hydro["level_m"] * 1000)
        t["product_density"] = hydro["density"]
    _apply_material(raw, root, md, ai)
    mi = ai.mesh_info(md)
    raw["mesh"] = {"nodes": mi["nodes"], "elements": mi["elements"], "element_size_mm": mi["element_size_mm"], "beams": md.get("beam_count") or 0,
                   "element_type": a.get("element_type") or ("SHELL181" if mi["order"] == "Linear" else "SHELL281")}
    return md


def _apply_material(raw: dict, root: Path, md: dict, ai) -> None:
    """Свойства стали берём из Engineering Data проекта Ansys (engineering_data.xml рядом с model_data.json);
    марка и стандарт из анкеты имеют приоритет по названию. Нет файла - остаются значения анкеты."""
    f = root / "engineering_data.xml"
    m = raw.setdefault("material", {})
    try:
        _from_ansys(md, f, m, ai)
    finally:
        _apply_entered_steel(m)


def _apply_entered_steel(m: dict) -> None:
    """Предел текучести и прочность, введённые на сайте/в анкете, приоритетнее значений Ansys (допускаемые напряжения - по введённой стали)."""
    for key, over in (("yield_mpa", "yield_override"), ("ultimate_mpa", "ultimate_override")):
        v = m.pop(over, None)
        if v not in (None, ""):
            m[key] = int(float(v)) if float(v).is_integer() else float(v)
            m["source_entered"] = True


def _from_ansys(md: dict, f: Path, m: dict, ai) -> None:
    if not f.exists():
        return
    try:
        mats = ai.read_engineering_data(f)
    except Exception:       # noqa: BLE001  - повреждённый файл не должен ронять отчёт
        return
    belts = [b for b in md["bodies"] if re.match(md.get("belt_regex") or r"^p\s*(\d+)$", b["name"])]
    names = [b.get("material") for b in belts if b.get("material") in mats]
    name = names[0] if names else None
    if name is None and mats:               # материал тел не выгружен (STEP без назначения) - стандартный Structural Steel из Ansys или единственный
        name = "Structural Steel" if "Structural Steel" in mats else next(iter(mats))
    if name is None:
        return
    summ = ai.material_summary(mats[name])
    m.update({k: (int(v) if float(v).is_integer() else round(float(v), 3)) for k, v in summ.items()})   # 250.0 -> 250
    m["ansys_name"] = name
    m["source"] = "Ansys"
    if not (m.get("name") or "").strip():
        m["name"] = name


def _wall_height_from_loads():
    """Высота стенки (мм) из loads_data.py пакета сайта (путь в ANSYS_REPORT_LOADS); None, если файла нет."""
    import os
    lp = os.environ.get("ANSYS_REPORT_LOADS")
    if not lp or not os.path.exists(lp):
        return None
    try:
        ns: dict = {}
        exec(Path(lp).read_text(encoding="utf-8"), ns)
        return float(ns["LOADS"]["geometry"]["wall_height_mm"])
    except Exception:       # noqa: BLE001
        return None


def _num(x) -> float:
    return float(str(x).replace(",", "."))


def _load_belts(path: Path, n: int) -> list[dict]:
    res = [{"belt": int(r["belt"]), "fiber": _num(r["fiber"]), "equivalent": _num(r["equivalent"]),
            "membrane": _num(r["membrane"])} for r in _read_csv(path)]
    if len(res) != n:
        raise ProjectError(f"{path.name}: {len(res)} поясов, а в модели {n}")
    return res


def _load_stability(root: Path, r: dict) -> list[dict]:
    """Либо список в yaml (stability), либо stability.csv из export_results.py:
    stability_csv + stability_labels {"Eigenvalue Buckling": "Ветер Y"} + stability_modes (сколько мод брать)."""
    if r.get("stability_csv"):
        labels, modes = r.get("stability_labels", {}), int(r.get("stability_modes", 2))
        out = []
        for row in _read_csv(root / r["stability_csv"]):
            if int(row["mode"]) <= modes:
                out.append({"case": f"{labels.get(row['analysis'], row['analysis'])}, мода {row['mode']}",
                            "k": round(_num(row["k"]), 1)})
        return out
    return list(r.get("stability", []))
