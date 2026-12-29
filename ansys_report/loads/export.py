"""Пакет нагрузок для Ansys: сочетания нагрузок (расчётные случаи) и файл данных для скрипта apply_loads.py (работает в Mechanical).

Единицы пакета - как в Mechanical «Н-мм-МПа»: давление МПа, длина мм, сила Н. Знак давления в пакете: «+» - изнутри наружу (внутреннее давление),
«−» - снаружи внутрь (вакуум, снег, ветер).
"""
from __future__ import annotations
import csv
import json
from pathlib import Path

from .rvs_loads import PSI, CE


def build_cases(res: dict, design: bool = True, fill_levels_m=None, all_cases: bool = False) -> list[dict]:
    """Расчётные случаи. design=True - с коэффициентами надёжности и сочетаний из методики (1,2·p; 1,4·снег; 1,2·ψ·вакуум; 0,5·ψ·ветер)."""
    L, I = res["loads"], res["inputs"]
    g = L["gravity_m_s2"]
    f_p, f_v, f_snow, f_wind = (1.2, 1.2 * PSI["l3"], 1.4 * PSI["t1"] * CE, 0.5 * PSI["t2"]) if design else (1.0, 1.0, CE, 1.0)
    p_over = L["overpressure_mpa"] * f_p
    vac = L["vacuum_mpa"] * f_v
    snow = (L["snow_mpa"]["design"] if design else L["snow_mpa"]["characteristic"])
    wind = [{"z_lo_mm": w["z_bottom_m"] * 1000, "z_hi_mm": w["z_top_m"] * 1000, "p_mpa": -(w["total_mpa"] or 0) * f_wind} for w in L["wind"]]
    ho, hg = L["hydrostatic_operation"], L["hydrostatic_hydrotest"]
    pon = L.get("pontoon") or {}
    pon_on = bool(pon.get("enabled"))
    pon_leg = float(pon.get("leg_height_m") or 0.0)
    pon_p_op = float(pon.get("floating_pressure_mpa") or 0.0) if (pon_on and ho["fill_height_m"] > pon_leg) else 0.0
    pon_p_hg = float(pon.get("floating_pressure_mpa") or 0.0) if (pon_on and hg["fill_height_m"] > pon_leg) else 0.0
    pon_bot_f = float(pon.get("bottom_force_n") or 0.0) if pon_on else 0.0

    def hydro(h):  # градиент МПа/мм и уровень свободной поверхности, мм
        return {"gradient_mpa_mm": h["density_kg_m3"] * g * 1e-9, "free_surface_mm": h["fill_height_m"] * 1000}
    cases = [
        {"id": "op", "name": "Эксплуатация", "gravity": True, "masses": True, "hydro": hydro(ho), "uniform_mpa": p_over, "roof_extra_mpa": -snow, "wind": []},
        {"id": "op_wind", "name": "Эксплуатация с ветром", "gravity": True, "masses": True, "hydro": hydro(ho), "uniform_mpa": p_over, "roof_extra_mpa": -snow, "wind": wind},
        {"id": "hydrotest", "name": "Гидроиспытания", "gravity": True, "masses": True, "hydro": hydro(hg), "uniform_mpa": 0.0, "roof_extra_mpa": 0.0, "wind": []},
        {"id": "vacuum", "name": "Вакуум, снег и ветер (пустой резервуар)", "gravity": True, "masses": True, "hydro": None,
         "uniform_mpa": -vac, "roof_extra_mpa": -snow, "wind": wind},
    ]
    if pon_on:
        for c in cases:
            if c["id"] in ("op", "op_wind") and pon_p_op:
                c["pontoon_mpa"] = pon_p_op
            elif c["id"] == "hydrotest" and pon_p_hg:
                c["pontoon_mpa"] = pon_p_hg
            elif c["id"] == "vacuum" and pon_bot_f:
                c["bottom_force_n"] = pon_bot_f
    if not all_cases:                         # в отчёт входят «Эксплуатация», «пустой резервуар» и серия уровней; остальные случаи считаются только по запросу
        cases = [c for c in cases if c["id"] in ("op", "vacuum")]
    for lv in (fill_levels_m or []):          # серия уровней налива для определения допустимой высоты (те же давление и снег, без ветра)
        c_lv = {"id": "fill_%g" % lv, "name": "Налив %g м" % lv, "gravity": True, "masses": True,
                "hydro": hydro({"density_kg_m3": ho["density_kg_m3"], "fill_height_m": lv}), "uniform_mpa": p_over, "roof_extra_mpa": -snow, "wind": []}
        if pon_on and lv > pon_leg:
            c_lv["pontoon_mpa"] = float(pon.get("floating_pressure_mpa") or 0.0)
        cases.append(c_lv)
    seis = L.get("seismic") or {}
    if seis.get("enabled"):
        hb_mm = I["belt_height"] * 1000.0
        c_s = {
            "id": "seismic",
            "name": f"Сейсмика {int(seis['points'])} баллов (ОЭ)",
            "gravity": True,
            "masses": True,
            "hydro": hydro(ho),
            "uniform_mpa": p_over,
            "roof_extra_mpa": 0.0,
            "wind": [],
            "seismic": {
                "points": int(seis["points"]),
                "a_i_g": float(seis["a_i_g"]),
                "a_c_g": float(seis["a_c_g"]),
                "base_shear_n": float(seis["base_shear_n"]),
                "moment_nm": float(seis["moment_nm"]),
                "belts": [
                    {"z_lo_mm": (b["belt"] - 1) * hb_mm, "z_hi_mm": b["belt"] * hb_mm, "p_mpa": float(b["p_mpa"])}
                    for b in (seis.get("belts") or [])
                ],
            },
        }
        if pon_p_op:
            c_s["pontoon_mpa"] = pon_p_op
        cases.append(c_s)
    return cases


def report_fill_levels(res: dict) -> list[float]:
    """Серия уровней налива для допустимой высоты (3 уровня от высоты стенки, кроме близкого к уровню эксплуатации) - единый расчёт для отчёта и для показа на сайте."""
    fill0 = float(res["loads"]["hydrostatic_operation"]["fill_height_m"])
    Hw = float(res["inputs"]["H"])
    return [lv for lv in (round(Hw * f, 1) for f in (0.4, 0.7, 0.95)) if abs(lv - fill0) > 0.5]


def pressure_view(case: dict, H_mm: float, n: int = 96) -> dict:
    """Нагрузки расчётного случая в виде для показа на сайте: давление, кПа, по высоте стенки (ровно та же формула, что в apply_loads.py:
    равномерное + гидростатика ниже свободной поверхности + понтон + ветер по поясам + сейсмика при cos θ = 1), на крышу и на днище. «+» - изнутри наружу, «−» - снаружи внутрь."""
    pu = case["uniform_mpa"]
    hy = case.get("hydro")
    grad = hy["gradient_mpa_mm"] if hy else 0.0
    zfs = hy["free_surface_mm"] if hy else 0.0
    pon_p = float(case.get("pontoon_mpa") or 0.0)
    seis = case.get("seismic")
    s_belts = (seis.get("belts") or []) if seis else []
    zs, ps = [], []
    for i in range(n):
        z = (i + 0.5) * H_mm / n
        pv = pu
        if grad > 0 and z < zfs:
            pv += grad * (zfs - z) + pon_p
        for w in case.get("wind") or []:
            if w["z_lo_mm"] <= z < w["z_hi_mm"]:
                pv += w["p_mpa"]
        for sb in s_belts:
            if sb["z_lo_mm"] <= z < sb["z_hi_mm"]:
                pv += sb["p_mpa"]
        zs.append(round(z / 1000.0, 4))
        ps.append(round(pv * 1000.0, 4))
    return {"id": case["id"], "name": case["name"], "gravity": bool(case["gravity"]), "masses": bool(case["masses"]),
            "wall": {"z_m": zs, "p_kpa": ps}, "roof_kpa": round((pu + case["roof_extra_mpa"]) * 1000.0, 4),
            "bottom_kpa": round((pu + grad * zfs + pon_p) * 1000.0, 4) if hy else None,
            "free_surface_m": round(zfs / 1000.0, 3) if hy else None, "uniform_kpa": round(pu * 1000.0, 4),
            "snow_kpa": round(-case["roof_extra_mpa"] * 1000.0, 4), "wind": bool(case.get("wind")),
            "wind_kpa": [round(w["p_mpa"] * 1000.0, 4) for w in (case.get("wind") or [])],
            "pontoon_kpa": round(pon_p * 1000.0, 4) if pon_p else 0.0,
            "bottom_force_n": round(float(case.get("bottom_force_n") or 0.0), 1),
            "seismic": bool(seis)}


def _json_default(o):
    raise TypeError(type(o))


def write_package(res: dict, out_dir: str | Path, design: bool = True, fill_levels_m=None, all_cases: bool = False) -> dict:
    """Записывает loads.json (для просмотра), loads_data.py (для скрипта в Mechanical), loads_summary.csv (таблица для отчёта)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    I, L = res["inputs"], res["loads"]
    data = {
        "geometry": {"diameter_mm": I["D"] * 1000, "wall_height_mm": I["H"] * 1000, "n_belts": I["n_belts"], "belt_height_mm": I["belt_height"] * 1000},
        "gravity_mm_s2": L["gravity_m_s2"] * 1000,
        "cases": build_cases(res, design, fill_levels_m, all_cases),
        "point_masses": [{"name": m["name"], "category": m["category"], "mass_kg": m["mass_kg"], "location": m["location"]} for m in L["point_masses"]
                         if not m["name"].startswith("Пояс стенки")],
        "belt_z_mm": [[b * I["belt_height"] * 1000, (b + 1) * I["belt_height"] * 1000] for b in range(I["n_belts"])],
        "belt_thickness_mm": [float(t["nominal_mm"]) for t in res["thickness"]],
        "design_factors": design,
        "analytic": {"stability": [{k: b[k] for k in ("belt", "hoop_mpa", "meridional_mpa", "utilization", "ok", "reduced_height_m", "ring_hr_max_m") if k in b} for b in res["stability"]["belts"]],
                     "sigma1_cr_mpa": res["stability"]["sigma1_cr_mpa"], "sigma2_cr_mpa": res["stability"]["sigma2_cr_mpa"], "ring_modulus_cm3": res.get("ring_modulus_cm3"),
                     "frequency_hz": (res["frequency"]["f_hz"] or [None])[0], "f_lim_hz": res["frequency"]["f_lim_hz"]},
        "model": res.get("model") or {},
        "resistance_mpa": {"operation": float(min(res["materials"]["R_operation"])), "hydrotest": float(res["materials"]["R_hydrotest"])},
    }
    (out / "loads.json").write_text(json.dumps({"input_summary": I, "loads": L, "cases": data["cases"], "notes": res["notes"]}, ensure_ascii=False, indent=1,
                                               default=_json_default), encoding="utf-8")
    (out / "loads_data.py").write_text("# -*- coding: utf-8 -*-\nLOADS = " + repr(data) + "\n", encoding="utf-8")
    rows = [["Нагрузка", "Значение", "Единицы"],
            ["Гидростатика, эксплуатация: плотность продукта", L["hydrostatic_operation"]["density_kg_m3"], "кг/м3"],
            ["Гидростатика, эксплуатация: уровень налива", L["hydrostatic_operation"]["fill_height_m"], "м"],
            ["Гидростатика, гидроиспытания: уровень воды", L["hydrostatic_hydrotest"]["fill_height_m"], "м"],
            ["Избыточное давление", L["overpressure_mpa"] * 1000, "кПа"], ["Вакуум", L["vacuum_mpa"] * 1000, "кПа"],
            ["Снеговая нагрузка (характеристическая)", L["snow_mpa"]["characteristic"] * 1000, "кПа"], ["Снеговая нагрузка (расчётная)", L["snow_mpa"]["design"] * 1000, "кПа"],
            ["Пульсационная составляющая ветра", L["wind_pulsation_kpa"], "кПа"]]
    rows += [[f"Ветер на высоте {w['z_top_m']:g} м (пояс {w['belt']})", None if w["total_mpa"] is None else w["total_mpa"] * 1000, "кПа"] for w in L["wind"]]
    with (out / "loads_summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, delimiter=";").writerows(rows)
    return {"json": out / "loads.json", "data": out / "loads_data.py", "summary": out / "loads_summary.csv", "cases": data["cases"]}
