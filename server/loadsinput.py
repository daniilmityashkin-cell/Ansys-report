"""Данные для расчёта нагрузок, которые вводит заказчик (поля формы с префиксом l_) → входной словарь модуля ansys_report.loads."""
from __future__ import annotations

from ansys_report.geometry.rvs_core import number
from ansys_report.loads.rvs_loads import (
    SNOW_SG_KPA, WIND_W0_KPA, TERRAIN, PONTOON_TYPES, PONTOON_LABELS, SEISMIC_SOIL, compute,
)

DEFAULTS = {
    "l_on": "1", "l_density": "0.934", "l_fill": "11", "l_hydro": "11", "l_overp": "0", "l_vac": "0",
    "l_snow": "IV", "l_wind": "II", "l_terrain": "A", "l_roof_rise": "3.7", "l_deck": "4",
    "l_ryn": "420", "l_ins_t": "0", "l_ins_rho": "140", "l_equipment": "",
    "l_pontoon_type": "none", "l_pontoon_mass": "0", "l_pontoon_leg_h": "1.8",
    "l_seismic_pts": "0", "l_seismic_soil": "II", "l_seismic_k1": "0.3",
}
SNOW = list(SNOW_SG_KPA)
WIND = list(WIND_W0_KPA)
TERRAINS = list(TERRAIN)
SEISMIC_POINTS = [0, 7, 8, 9]
SEISMIC_SOILS = list(SEISMIC_SOIL)


def parse_equipment(text: str, n_belts: int) -> list[dict]:
    """Строки вида «Название; количество; масса одной штуки, кг; пояса (1,2) или крыша» → список позиций оборудования."""
    items = []
    for ln, line in enumerate((text or "").replace("\r", "").split("\n"), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 4:
            raise ValueError(f"Оборудование, строка {ln}: нужно «Название; количество; масса, кг; пояса или крыша».")
        belts, roof = [], False
        for tok in parts[3].replace(" ", ",").split(","):
            tok = tok.strip().lower()
            if not tok:
                continue
            if tok in ("крыша", "roof"):
                roof = True
            else:
                b = int(number(tok, f"Оборудование, строка {ln}: пояс"))
                if not 1 <= b <= n_belts:
                    raise ValueError(f"Оборудование, строка {ln}: пояса от 1 до {n_belts}.")
                belts.append(b)
        if not belts and not roof:
            raise ValueError(f"Оборудование, строка {ln}: укажите пояса или «крыша».")
        items.append({"name": parts[0], "count": number(parts[1], f"Оборудование, строка {ln}: количество"),
                      "mass_kg": number(parts[2], f"Оборудование, строка {ln}: масса"), "category": "equipment", "belts": belts, "roof": roof})
    return items


def build_loads_input(form, project: dict) -> dict | None:
    """None, если расчёт нагрузок не запрошен. Диаметр, высота, число и толщины поясов берутся из замеров."""
    if not form.get("l_on"):
        return None
    f = lambda k: (form.get(k) if form.get(k) not in (None, "") else DEFAULTS[k])
    D, H = number(project["diameter"], "Диаметр"), number(project["height"], "Высота")
    thick = [number(b[1], "Толщина пояса") for b in project["bands"]]
    n = len(thick)
    fill = number(f("l_fill"), "Высота налива")
    if fill > H:
        raise ValueError("Высота налива не может быть больше высоты стенки.")
    snow, wind, terrain = f("l_snow"), f("l_wind"), f("l_terrain").upper()
    if snow not in SNOW or wind not in WIND or terrain not in TERRAINS:
        raise ValueError("Выберите снеговой и ветровой район и тип местности из списков.")
    p_type = str(f("l_pontoon_type")).strip().lower()
    if p_type not in PONTOON_TYPES:
        raise ValueError("Неизвестный тип понтона.")
    p_enabled = p_type != "none"
    p_mass = number(f("l_pontoon_mass"), "Масса понтона") if p_enabled else 0.0
    p_leg = number(f("l_pontoon_leg_h"), "Высота стоек понтона") if p_enabled else 0.0
    s_pts = int(number(f("l_seismic_pts"), "Сейсмичность (баллы)"))
    if s_pts not in SEISMIC_POINTS:
        raise ValueError("Сейсмичность: 0 (нет), 7, 8 или 9 баллов.")
    s_soil = str(f("l_seismic_soil")).strip().upper()
    if s_soil not in SEISMIC_SOILS:
        raise ValueError("Категория грунта: I, II или III.")
    s_k1 = number(f("l_seismic_k1"), "Коэффициент K1 сейсмики")
    if not 0.05 <= s_k1 <= 1.0:
        raise ValueError("Коэффициент K1 сейсмики должен быть в пределах 0,05…1,0.")
    inp = {
        "diameter_m": D, "wall_height_m": H, "belt_height_m": H / n, "n_belts": n, "thicknesses_mm": thick,
        "product_density_t_m3": number(f("l_density"), "Плотность продукта"), "fill_height_m": fill,
        "hydrotest_height_m": number(f("l_hydro"), "Высота налива воды"), "max_fill_height_m": fill,
        "overpressure_pa": number(f("l_overp"), "Избыточное давление"), "vacuum_pa": number(f("l_vac"), "Вакуум"),
        "snow_district": snow, "wind_district": wind, "terrain": terrain, "aero_coef": 0.8,
        "roof_rise_m": number(f("l_roof_rise"), "Подъём крыши"), "roof_deck_thickness_m": number(f("l_deck"), "Толщина настила крыши") / 1000,
        "ryn_mpa": number(f("l_ryn"), "Предел текучести стали"), "e_mpa": 206000, "steel_density_kg_m3": 7850, "g": 9.8, "water_density_kg_m3": 1000,
        "gamma_m": 1.1, "gamma_n": 1.1, "gamma_c1": 0.7, "gamma_c2": 0.8, "gamma_c_rest": 0.8, "gamma_c_hydro": 0.9,
        "corrosion_weak_mm_year": 0.05, "corrosion_medium_mm_year": 0.1, "service_life_years": 40, "anticorrosion_life_years": 10, "diagnostics_interval_years": 10,
        "insulation_thickness_m": number(f("l_ins_t"), "Толщина теплоизоляции") / 1000, "insulation_density_kg_m3": number(f("l_ins_rho"), "Плотность теплоизоляции"),
        "equipment": parse_equipment(form.get("l_equipment", ""), n),
        "pontoon_enabled": p_enabled, "pontoon_type": p_type, "pontoon_mass_kg": p_mass, "pontoon_leg_height_m": p_leg,
        "seismic_points": s_pts, "seismic_soil": s_soil, "seismic_k1": s_k1,
    }
    if inp["roof_rise_m"] <= 0 or inp["product_density_t_m3"] <= 0:
        raise ValueError("Подъём крыши и плотность продукта должны быть положительными.")
    compute(inp)         # проверка: расчёт должен сходиться на этих данных
    return inp


def form_from_loads_input(inp: dict | None, defaults: dict | None = None) -> dict:
    """Преобразует сохранённый loads_input.json обратно в поля формы l_*."""
    out = dict(defaults or DEFAULTS)
    if not inp:
        return out
    fmt = lambda v: (f"{float(v):g}" if isinstance(v, (int, float)) else str(v))
    mapping = {
        "l_density": "product_density_t_m3", "l_fill": "fill_height_m", "l_hydro": "hydrotest_height_m",
        "l_overp": "overpressure_pa", "l_vac": "vacuum_pa", "l_snow": "snow_district", "l_wind": "wind_district",
        "l_terrain": "terrain", "l_roof_rise": "roof_rise_m", "l_ryn": "ryn_mpa", "l_ins_rho": "insulation_density_kg_m3",
        "l_pontoon_type": "pontoon_type", "l_pontoon_mass": "pontoon_mass_kg", "l_pontoon_leg_h": "pontoon_leg_height_m",
        "l_seismic_pts": "seismic_points", "l_seismic_soil": "seismic_soil", "l_seismic_k1": "seismic_k1",
    }
    for fk, ik in mapping.items():
        if inp.get(ik) not in (None, ""):
            out[fk] = fmt(inp[ik])
    if inp.get("roof_deck_thickness_m") not in (None, ""):
        out["l_deck"] = f"{float(inp['roof_deck_thickness_m']) * 1000:g}"
    if inp.get("insulation_thickness_m") not in (None, ""):
        out["l_ins_t"] = f"{float(inp['insulation_thickness_m']) * 1000:g}"
    if inp.get("equipment"):
        lines = []
        for e in inp["equipment"]:
            locs = [str(b) for b in (e.get("belts") or [])] + (["крыша"] if e.get("roof") else [])
            lines.append(f"{e.get('name', '')}; {e.get('count', 1):g}; {e.get('mass_kg', 0):g}; {','.join(locs)}")
        out["l_equipment"] = "\n".join(lines)
    return out
