"""Инженерные формулы отчёта (ГОСТ Р 58622-2019, ГОСТ 31385-2023, СП 16.13330)."""
from __future__ import annotations
from .project import Project

G = 9.81
GAMMA_M = 1.05   # коэффициент надёжности по материалу
GAMMA_N = 1.05   # коэффициент надёжности по назначению (по умолчанию КС-2а при ρ ≤ 1,05 т/м³)
GAMMA_N_TABLE = {
    "кс-3а": (1.20, 1.25),
    "кс-3б": (1.10, 1.20),
    "кс-2а": (1.05, 1.10),
    "кс-2б": (1.00, 1.05),
}
GAMMA_C = {"wall1": 0.7, "wall": 0.8, "utor": 1.2}   # коэф. условий работы


def gamma_n_for(hazard_class: str | None, product_density_kg_m3: float | None = None) -> float:
    """Коэффициент надёжности по ответственности γn по ГОСТ 31385-2023 (при ρ ≤ 1050 / ρ > 1050 кг/м³)."""
    if not hazard_class:
        return GAMMA_N
    norm = (str(hazard_class).strip().lower()
            .replace(" ", "").replace("\u2013", "-").replace("\u2014", "-")
            .translate(str.maketrans("kcab", "ксаб")))
    pair = GAMMA_N_TABLE.get(norm) or GAMMA_N_TABLE.get(norm[:5])
    if not pair:
        return GAMMA_N
    return pair[1] if (product_density_kg_m3 is not None and float(product_density_kg_m3) > 1050.0) else pair[0]


def design_resistance(yield_mpa: float, gamma_c: float, gamma_n: float = GAMMA_N) -> float:
    """R = σт·γc / (γm·γn), МПа."""
    return yield_mpa * gamma_c / (GAMMA_M * gamma_n)


def tangent_modulus(sig_u: float, sig_y: float, delta_pct: float, e_mpa: float) -> float:
    """E2 = (σвр − σт) / (Δ/100 − σт/E), МПа (билинейная диаграмма)."""
    return (sig_u - sig_y) / (delta_pct / 100 - sig_y / e_mpa)


def roof_force(p: Project):
    """F = γf (Mкр + ψ·Моб)·g, Н (только если массы заданы в анкете; при загрузке из Ansys сила берётся из проекта)."""
    L = p.loads
    if "roof_mass_kg" not in L:
        return None
    return L["roof_load_factor"] * (L["roof_mass_kg"] + L["combination_factor"] * sum(L["equipment_masses_kg"])) * G


def deviation_check(p: Project, step: float) -> list[dict]:
    """Проверка замеров отклонений образующих от вертикали по поясам (допуски: H/200 и H/200 + 30 мм, как в таблицах исходных данных).
    step - высота пояса, мм. Для каждого пояса: допуски, максимум |Δ| и число точек с превышением, для полного и пустого резервуара."""
    out = []
    for k in range(len(p.survey_full)):
        lim1 = step * (k + 1) / 200
        lim2 = lim1 + 30
        row = {"belt": k + 1, "H": step * (k + 1), "lim1": lim1, "lim2": lim2}
        for key, survey in (("full", p.survey_full), ("empty", p.survey_empty)):
            vals = survey[k]
            row[key] = {"max": max(abs(x) for x in vals), "n": len(vals),
                        "over1": sum(1 for x in vals if abs(x) > lim1),
                        "over2": sum(1 for x in vals if abs(x) > lim2)}
        out.append(row)
    return out


def calc_all(p: Project) -> dict:
    m, t, L = p.material, p.tank, p.loads
    rd = p.raw.get("report_data") or {}
    hc = rd.get("hazard_class") or t.get("hazard_class")
    rho = rd.get("product_density_kg_m3") or t.get("product_density")
    gn = gamma_n_for(hc, rho)
    sy = m["yield_mpa"]
    allow = sy / 1.5                      # [σ] = σ0,2 / 1,5
    def evaluate(results):
        return [{
            "belt": r["belt"], "thickness": t["belts_thickness"][r["belt"] - 1],
            "fiber": r["fiber"], "equivalent": r["equivalent"], "membrane": r["membrane"],
            # критерии как в эталоне ТО-019-26 (п. 5.1): |σм| <= [σ], |σф| <= 3[σ], |σэ| <= 3[σ]; предел для мембранных строже
            # табл. 13 ГОСТ Р 58622-2019 (σм <= 1,5[σ]) - вывод о прочности идёт в запас
            "ok_fiber": abs(r["fiber"]) <= 3 * allow,
            "ok_eq": abs(r["equivalent"]) <= 3 * allow,
            "ok_mem": abs(r["membrane"]) <= allow,
        } for r in results]
    belts = evaluate(p.results)
    belts_empty = evaluate(p.results_empty) if p.results_empty else None
    stab = p.stability
    valid = [s["k"] for s in stab if s["k"] > 0]       # k = 0 - результат не прочитан, это не «нулевой запас»
    kmin = min(valid) if valid else None
    missing = [s["case"] for s in stab if s["k"] <= 0]
    step = t["belt_height"]
    return {
        "gamma_m": GAMMA_M, "gamma_n": gn,
        "R1": design_resistance(sy, GAMMA_C["wall1"], gn),
        "R2": design_resistance(sy, GAMMA_C["wall"], gn),
        "Rutor": design_resistance(sy, GAMMA_C["utor"], gn),
        "allow": allow, "allow15": 1.5 * allow, "allow3": 3 * allow,
        "E2": tangent_modulus(m["ultimate_mpa"], sy, m["elongation_pct"], m["young_modulus_mpa"]),
        "roof_force": roof_force(p),
        "wall_ins_n": L.get("wall_insulation_kg", 0) * 10, "roof_ins_n": L.get("roof_insulation_kg", 0) * 10,
        "limits_dev": [step * k / 200 for k in range(1, len(belts) + 1)],
        "heights": [step * k for k in range(1, len(belts) + 1)],
        "belts": belts, "belts_empty": belts_empty,
        "strength_ok": all(b["ok_mem"] and b["ok_fiber"] and b["ok_eq"] for b in belts),
        "kmin": kmin, "stability_missing": missing,
        "stability_ok": kmin is not None and kmin >= p.raw["results"]["required_k"],
        "stability": stab,
        "max_eq": max(abs(b["equivalent"]) for b in belts),
        "max_mem": max(abs(b["membrane"]) for b in belts),
        "max_fiber": max(abs(b["fiber"]) for b in belts),
        "dev_check": deviation_check(p, step),
        "dev_max_full": max(abs(x) for b in p.survey_full for x in b),
        "dev_max_empty": max(abs(x) for b in p.survey_empty for x in b),
    }


def fmt(x: float, nd: int = 1) -> str:
    """Число в русском формате: запятая как разделитель."""
    return f"{x:.{nd}f}".replace(".", ",")
