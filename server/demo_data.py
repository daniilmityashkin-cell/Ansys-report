"""Демо-проект «в 1 клик» и генерация образца готового отчёта (DOCX и PDF) без Ansys."""
from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import threading
from pathlib import Path

_SAMPLE_LOCK = threading.Lock()
_SAMPLE_VERSION = "v1"
DEMO_TITLE = "РВС-10000 (демо Т-101)"


def _make_dent() -> dict:
    nx, ny = 9, 11
    w, h, depth = 1.6, 1.4, -28.0
    xs = [round(-w / 2 + w * i / (nx - 1), 3) for i in range(nx)]
    ys = [round(-h / 2 + h * j / (ny - 1), 3) for j in range(ny)]
    vals = []
    for y in ys:
        row = []
        for x in xs:
            g = math.exp(-((x / (w * 0.36)) ** 2 + (y / (h * 0.36)) ** 2))
            row.append(f"{depth * g:.1f}")
        vals.append(row)
    return {
        "name": "Вмятина П1",
        "mode": "Угол, град",
        "anchor": "110",
        "height": "4.2",
        "width": f"{w:g}",
        "span_height": f"{h:g}",
        "nx": str(nx),
        "ny": str(ny),
        "x": [f"{v:g}" for v in xs],
        "y": [f"{v:g}" for v in ys],
        "values": vals,
    }


def demo_project_bundle() -> dict:
    """Полный демонстрационный проект РВС-10000 (12 поясов, вмятина, конструкция, нагрузки, данные отчёта)."""
    from .loadsinput import build_loads_input
    from .structinput import structure_from_project
    from ansys_report import report_input as RI

    D, H = 28.5, 17.88
    n_belts, n_gens = 12, 18
    step = H / n_belts
    angles = [round(360.0 * i / n_gens, 4) for i in range(n_gens)]
    heights = [0.0] + [round(step * k, 4) for k in range(1, n_belts)] + [H]
    thick = [16, 14, 13, 12, 12, 12, 12, 12, 11, 11, 11, 11]

    values: list[list[str]] = [["0"] * n_gens]
    survey_full: list[list[float]] = []
    for b in range(1, n_belts + 1):
        zf = b / n_belts
        row_e: list[str] = []
        row_f: list[float] = []
        for g in range(n_gens):
            th = math.radians(angles[g])
            base = (
                22.0 * zf * math.sin(2.0 * th - 0.5)
                + 16.0 * zf * math.cos(th + 0.8)
                + 48.0 * math.exp(-((b - 7.5) / 2.6) ** 2) * math.exp(-((g - 5.0) / 2.2) ** 2)
                - 32.0 * math.exp(-((b - 4.0) / 1.8) ** 2) * math.exp(-((g - 12.0) / 2.0) ** 2)
            )
            # Небольшая локальная выпуклость выше H/200 в верхних поясах для наглядности
            if b in (9, 10) and g == 5:
                base += 46.0
            ev = round(base, 1)
            fv = round(base + 1.8 + 1.6 * zf * (1.0 - 0.3 * math.cos(th)), 1)
            row_e.append(f"{ev:g}")
            row_f.append(fv)
        values.append(row_e)
        survey_full.append(row_f)

    project = {
        "version": "1.0",
        "diameter": str(D),
        "height": str(H),
        "angles": angles,
        "heights": heights,
        "values": values,
        "survey_full": survey_full,
        "bands": [[f"{step:.6f}", str(t)] for t in thick],
        "defects": [_make_dent()],
        "contour_threshold": "0.1",
        "wall_includes_defects": False,
        "export_selection": {"nozzles": True},
        "bottom": {
            "enabled": True,
            "outside_mm": 150,
            "annular_width_mm": 1200,
            "overlap_mm": 100,
            "slope_denominator": 100,
            "plate_thickness_mm": 6,
            "annular_thickness_mm": 12,
        },
        "roof": {
            "enabled": True,
            "shape": "Сферическая",
            "sphere_radius_m": 34.2,
            "cone_rise_m": 3.11,
            "central_radius_m": 1.3,
            "radial_count": 24,
            "first_angle_deg": 0,
            "ring_count": 6,
            "deck_thickness_mm": 4,
            "plate_width_mm": 800,
            "plate_thickness_mm": 10,
            "plate_drop_mm": 150,
            "beam_drop_mm": 20,
            "deck_inset_mm": 120,
        },
        "roof_nodes": {
            "enabled": True,
            "ring_height_mm": 300,
            "ring_thickness_mm": 10,
            "upper_length_mm": 350,
            "upper_height_mm": 140,
            "upper_thickness_mm": 10,
            "lower_length_mm": 350,
            "lower_height_mm": 140,
            "lower_thickness_mm": 10,
        },
        "nozzles": [
            {"name": "Люк-лаз Ду600", "shape": "Круглый", "width_mm": 600, "height_mm": 600, "height_m": 0.9, "angle": 30, "mode": "Угол, град", "thickness_mm": 12, "inside_mm": 50, "outside_mm": 300},
            {"name": "Приёмо-раздаточный Ду300", "shape": "Круглый", "width_mm": 300, "height_mm": 300, "height_m": 1.2, "angle": 150, "mode": "Угол, град", "thickness_mm": 10, "inside_mm": 40, "outside_mm": 350},
            {"name": "Люк световой Ду500", "shape": "Круглый", "width_mm": 500, "height_mm": 500, "height_m": 1.0, "angle": 270, "mode": "Угол, град", "thickness_mm": 10, "inside_mm": 40, "outside_mm": 280},
        ],
        "beam_sections": {
            "radial": {"name": "20Б1", "label": "Двутавр 20Б1 (ГОСТ Р 57837-2017)", "computed": {"area_cm2": 27.1, "Ix_cm4": 1840, "Iy_cm4": 134}},
            "central_ring": {"name": "16П", "label": "Швеллер 16П (ГОСТ 8240-97)", "computed": {"area_cm2": 18.1, "Ix_cm4": 747, "Iy_cm4": 63.3}},
            "hoop_1": {"name": "10П", "label": "Швеллер 10П (ГОСТ 8240-97)", "computed": {"area_cm2": 10.9, "Ix_cm4": 174, "Iy_cm4": 20.4}},
            "edge": {"name": "14П", "label": "Швеллер 14П (ГОСТ 8240-97)", "computed": {"area_cm2": 15.6, "Ix_cm4": 491, "Iy_cm4": 45.4}},
        },
    }

    structure = structure_from_project(project)
    loads_form = {
        "l_on": "1",
        "l_density": "0.85",
        "l_fill": "16.2",
        "l_hydro": "17.2",
        "l_overp": "2000",
        "l_vac": "250",
        "l_snow": "IV",
        "l_wind": "II",
        "l_terrain": "A",
        "l_roof_rise": "3.11",
        "l_deck": "4",
        "l_ryn": "325",
        "l_ins_t": "100",
        "l_ins_rho": "140",
        "l_equipment": "Люк-лаз 600; 2; 170; 1\nПлощадка на крыше; 1; 4297; крыша",
        "l_pontoon_type": "none",
        "l_pontoon_mass": "0",
        "l_pontoon_leg_h": "1.8",
        "l_seismic_pts": "0",
        "l_seismic_soil": "II",
        "l_seismic_k1": "0.3",
    }
    loads_input = build_loads_input(loads_form, project)

    report_raw = {
        "org_name": "ООО «ЭкспертПром» (демо)",
        "number": "ТО-ДЕМО-001",
        "year": "2026",
        "executor_position": "Ведущий инженер-расчётчик",
        "executor_name": "Петров А. С.",
        "contractor": "Демонстрационный расчёт выполнен сервисом ANSYS REPORT (пример оформления отчёта).",
        "phone": "+7 (900) 000-00-00",
        "tank_name": "РВС-10000",
        "tag": "Т-101",
        "site": "Демонстрационная нефтебаза",
        "site_number": "РП-101",
        "purpose": "хранения светлых нефтепродуктов",
        "product": "Дизельное топливо",
        "hazard_class": "КС-2а",
        "kmd": "Демо-проект КМД №001-26",
        "roof_radius": "34200",
        "steel_name": "09Г2С",
        "steel_standard": "ГОСТ 19281-2014",
        "steel_density": "7850",
        "steel_e_mpa": "206000",
        "steel_poisson": "0,3",
        "steel_ultimate_mpa": "480",
        "steel_yield_mpa": "325",
        "elongation_pct": "21",
        "steel_thickness_range": "9,01-25",
        "roof_mass_kg": "64156",
        "roof_equipment_kg": "819,5; 5151; 1571,8",
        "psi": "0,95",
        "roof_gf": "1,05",
        "load_factor": "1,3",
        "overp_gf": "1,2",
        "roof_ins_kg": "2080",
        "wall_ins_kg": "4335",
        "ins_thickness_mm": "100",
        "snow_kpa": "2,0",
        "snow_gf": "1,4",
        "snow_blowoff": "Не учитывается",
        "wind_kpa": "0,3",
    }
    report_input, errors = RI.parse(report_raw)
    if errors or RI.missing(report_input):
        raise RuntimeError(f"Демо-данные отчёта некорректны: {errors} / {RI.missing(report_input)}")

    return {
        "title": DEMO_TITLE,
        "project": project,
        "structure": structure,
        "loads_form": loads_form,
        "loads_input": loads_input,
        "report_input": report_input,
    }


def _plot_synthetic_fig(path: Path, key: str, bundle: dict) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    plt.rcParams["font.family"] = "DejaVu Sans"
    fig, ax = plt.subplots(figsize=(7.2, 4.0), dpi=140)
    proj = bundle["project"]
    nb = len(proj["bands"])
    belts = np.arange(1, nb + 1)
    rng = np.random.default_rng(abs(hash(key)) % (2**31))

    if key == "fig01_general":
        theta = np.linspace(0, 2 * math.pi, 80)
        for z in np.linspace(0, 17.88, 13):
            ax.plot(14.25 * np.cos(theta), z + 1.8 * np.sin(theta), color="#2b5b84", lw=0.8)
        for a in np.linspace(0, 2 * math.pi, 19):
            ax.plot([14.25 * math.cos(a), 14.25 * math.cos(a)], [1.8 * math.sin(a), 17.88 + 1.8 * math.sin(a)], color="#4682b4", lw=0.5, alpha=0.7)
        ax.set_title("Общий вид модели РВС-10000 (демо)", fontsize=11)
        ax.set_aspect("equal")
        ax.axis("off")
    elif key in ("fig02_mesh_wall_bottom", "fig03_mesh_wall_roof"):
        xx, yy = np.meshgrid(np.linspace(0, 10, 22), np.linspace(0, 5, 11))
        for i in range(xx.shape[0]):
            ax.plot(xx[i], yy[i], color="#1f4e78", lw=0.6)
        for j in range(xx.shape[1]):
            ax.plot(xx[:, j], yy[:, j], color="#1f4e78", lw=0.6)
        ax.set_title("Фрагмент конечно-элементной сетки SHELL181 (демо)" if "bottom" in key else "Сетка верхнего пояса и кровли (демо)", fontsize=11)
        ax.set_xlabel("X, м"); ax.set_ylabel("Z, м")
    elif key in ("fig04_loads", "fig05_hydrostatic"):
        z = np.linspace(0, 17.88, 80)
        p_h = np.maximum(0.0, (16.2 - z)) * 0.85 * 9.81
        ax.fill_betweenx(z, 0, p_h, color="#ff792b", alpha=0.35)
        ax.plot(p_h, z, color="#e05614", lw=2.0, label="Гидростатика + Pизб")
        if key == "fig04_loads":
            ax.axvline(2.0, color="#2b5b84", ls="--", lw=1.4, label="Pизб = 2 кПа")
        ax.set_xlabel("Давление, кПа"); ax.set_ylabel("Высота стенки, м")
        ax.set_title("Распределение нагрузок по высоте (демо)", fontsize=11)
        ax.grid(True, alpha=0.3); ax.legend(loc="upper right", fontsize=9)
    elif key.startswith("fig_stab"):
        th = np.linspace(0, 2 * math.pi, 180)
        k_mode = 6 + (int(key[-1]) % 3) * 2
        rad = 1.0 + 0.16 * np.cos(k_mode * th)
        ax.plot(np.cos(th), np.sin(th), color="#999999", ls="--", lw=1.0, label="Исходный контур")
        ax.plot(rad * np.cos(th), rad * np.sin(th), color="#c0392b", lw=2.0, label="Форма потери устойчивости")
        ax.set_aspect("equal"); ax.set_title(f"Собственная форма устойчивости ({key[-1]}, демо)", fontsize=11)
        ax.legend(fontsize=8, loc="upper right"); ax.axis("off")
    else:
        grid = np.array([[float(v) for v in row] for row in proj["values"][1:]])
        if "deform" in key:
            field = np.abs(grid) * (0.28 if "empty" in key else 0.72) + rng.uniform(0.2, 1.5, grid.shape)
            lbl = "Перемещения, мм"
            cmap = "viridis"
        elif "mem" in key:
            prof = np.linspace(148.0, 42.0, nb)[:, None] * (0.18 if "empty" in key else 1.0)
            field = prof + np.abs(grid) * 0.25
            lbl = "Мембранные напряжения, МПа"
            cmap = "turbo"
        elif "fiber" in key:
            prof = np.linspace(210.0, 65.0, nb)[:, None] * (0.22 if "empty" in key else 1.0)
            field = prof + np.abs(grid) * 0.45
            lbl = "Фибровые напряжения, МПа"
            cmap = "turbo"
        else:
            prof = np.linspace(185.0, 58.0, nb)[:, None] * (0.20 if "empty" in key else 1.0)
            field = prof + np.abs(grid) * 0.4
            lbl = "Эквивалентные напряжения, МПа"
            cmap = "turbo"
        im = ax.imshow(field, aspect="auto", origin="lower", cmap=cmap, extent=[0, 340, 1, nb])
        fig.colorbar(im, ax=ax, label=lbl)
        ax.set_xlabel("Угол образующей, °"); ax.set_ylabel("Номер пояса")
        ax.set_title(f"{lbl} — развёртка стенки (демо)", fontsize=11)
        ax.set_yticks(belts)

    fig.tight_layout()
    fig.savefig(path, dpi=140, facecolor="white")
    plt.close(fig)


def _build_sample_docx(bundle: dict, dest: Path) -> None:
    from ansys_report import report_input as RI
    from ansys_report.ansys_connect import FIG_KEYS
    from ansys_report.project import _apply_report_steel, load_project
    from ansys_report.word_gen import build_report

    demo_dir = Path(__file__).resolve().parent.parent / "examples" / "demo"
    with tempfile.TemporaryDirectory(prefix="ar_sample_docx_") as td:
        root = Path(td) / "proj"
        shutil.copytree(demo_dir, root)
        img_dir = root / "images"
        img_dir.mkdir(exist_ok=True)
        for key in FIG_KEYS:
            _plot_synthetic_fig(img_dir / f"{key}.png", key, bundle)
        p = load_project(root / "project.yaml")
        p.raw["images"] = {}
        p.raw["images_dir"] = "images"
        ri = bundle["report_input"]
        li = bundle["loads_input"]
        an = RI.anketa(ri, li)
        p.raw["report_data"] = json.loads(an["report_data"])
        p.report.update(
            org_name=ri.get("org_name", ""),
            number=ri["number"],
            year=int(ri["year"]),
            title=an["title"],
            executor_position=ri.get("executor_position", ""),
            executor_name=ri["executor_name"],
            contractor=ri.get("contractor", ""),
            contractor_phone=ri.get("phone", ""),
        )
        p.tank.update(
            name=ri["tank_name"],
            tag=ri["tag"],
            site=ri["site"],
            site_number=ri["site_number"],
            purpose=ri["purpose"],
            product=ri["product"],
            hazard_class=ri["hazard_class"],
            roof_radius=float(ri["roof_radius"]),
            kmd=ri["kmd"],
            product_density=float(li["product_density_t_m3"]) * 1000.0,
            fill_level=float(li["fill_height_m"]) * 1000.0,
        )
        _apply_report_steel(p.raw)
        tmp_docx = dest.with_suffix(".tmp.docx")
        _, missing = build_report(p, tmp_docx)
        if missing:
            tmp_docx.unlink(missing_ok=True)
            raise RuntimeError("В образце DOCX отсутствуют рисунки: " + ", ".join(missing))
        os.replace(tmp_docx, dest)


def _build_sample_pdf(bundle: dict, dest: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.backends.backend_pdf import PdfPages

    from ansys_report.loads.rvs_loads import compute as compute_loads

    plt.rcParams["font.family"] = "DejaVu Sans"
    proj = bundle["project"]
    ri = bundle["report_input"]
    li = bundle["loads_input"]
    lres = compute_loads(li)
    nb = len(proj["bands"])
    thick = [float(b[1]) for b in proj["bands"]]
    grid = np.array([[float(v) for v in row] for row in proj["values"][1:]])
    angles = np.array(proj["angles"])

    tmp_pdf = dest.with_suffix(".tmp.pdf")
    with PdfPages(tmp_pdf) as pdf:
        # Страница 1 — Титульный лист
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.patch.set_facecolor("white")
        fig.text(0.5, 0.87, ri["org_name"], ha="center", va="center", fontsize=14, fontweight="bold", color="#1a1f2b")
        fig.text(0.5, 0.83, "ОБРАЗЕЦ ГОТОВОГО ТЕХНИЧЕСКОГО ОТЧЁТА", ha="center", va="center", fontsize=11, color="#d95d1e", fontweight="bold")
        fig.text(0.5, 0.66, f"ТЕХНИЧЕСКИЙ ОТЧЁТ № {ri['number']}", ha="center", va="center", fontsize=19, fontweight="bold", color="#111827")
        fig.text(0.5, 0.61, "по результатам расчёта методом конечных элементов", ha="center", va="center", fontsize=13, color="#374151")
        fig.text(0.5, 0.54, f"Резервуар {ri['tank_name']} № {ri['tag']}\nна прочность и устойчивость", ha="center", va="center", fontsize=16, fontweight="bold", color="#111827")
        fig.text(0.5, 0.45, f"Объект: {ri['site']} ({ri['site_number']})\nПродукт: {ri['product']} · Класс опасности: {ri['hazard_class']}", ha="center", va="center", fontsize=11, color="#4b5563")
        fig.text(0.5, 0.37, "ГОСТ 31385-2023 · ГОСТ Р 58622-2019 · СП 20.13330 · СП 16.13330", ha="center", va="center", fontsize=10, color="#6b7280")
        fig.text(0.14, 0.22, "Выполнил:", fontsize=11, fontweight="bold")
        fig.text(0.86, 0.22, f"{ri['executor_position']}\n________ / {ri['executor_name']} /", ha="right", va="top", fontsize=11)
        fig.text(0.5, 0.08, f"{ri['year']} г. · Демонстрационный образец ANSYS REPORT", ha="center", fontsize=10, color="#6b7280")
        pdf.savefig(fig); plt.close(fig)

        # Страница 2 — Объект, толщины и карта отклонений
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.94, "1. Характеристика объекта и замеры геометрии", fontsize=14, fontweight="bold", color="#111827")
        rows = [
            ["Параметр", "Значение"],
            ["Тип и номер резервуара", f"{ri['tank_name']} № {ri['tag']}"],
            ["Диаметр × высота стенки", f"{proj['diameter']} × {proj['height']} м ({nb} поясов)"],
            ["Сталь / стандарт", f"{ri['steel_name']}, {ri['steel_standard']}"],
            ["Предел текучести σт / прочности σв", f"{ri['steel_yield_mpa']} / {ri['steel_ultimate_mpa']} МПа"],
            ["Продукт / плотность / налив", f"{ri['product']} / {float(li['product_density_t_m3'])*1000:.0f} кг/м³ / {li['fill_height_m']} м"],
            ["Толщины поясов (1→12), мм", " ".join(f"{t:g}" for t in thick)],
            ["Локальные дефекты", "Вмятина П1 (28 мм, φ=110°, Z=4,2 м)"],
        ]
        ax_t = fig.add_axes([0.08, 0.56, 0.84, 0.34]); ax_t.axis("off")
        tbl = ax_t.table(cellText=rows[1:], colLabels=rows[0], loc="center", cellLoc="left", colWidths=[0.44, 0.56])
        tbl.auto_set_font_size(False); tbl.set_fontsize(9.5); tbl.scale(1, 1.55)
        for col in range(2):
            tbl[(0, col)].set_facecolor("#1f2937"); tbl[(0, col)].get_text().set_color("white"); tbl[(0, col)].get_text().set_fontweight("bold")
        ax = fig.add_axes([0.11, 0.12, 0.78, 0.36])
        im = ax.imshow(grid, aspect="auto", origin="lower", cmap="RdBu_r", vmin=-65, vmax=65, extent=[0, 340, 1, nb])
        fig.colorbar(im, ax=ax, label="Отклонение Δr, мм")
        ax.set_title("Развёртка отклонений стенки (пустой резервуар, демо)", fontsize=11)
        ax.set_xlabel("Угол образующей, °"); ax.set_ylabel("Номер пояса"); ax.set_yticks(range(1, nb + 1))
        pdf.savefig(fig); plt.close(fig)

        # Страница 3 — Нагрузки
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.94, "2. Расчётные нагрузки (ГОСТ 31385 / СП 20.13330)", fontsize=14, fontweight="bold", color="#111827")
        ax1 = fig.add_axes([0.12, 0.52, 0.78, 0.35])
        zs = np.linspace(0, 17.88, 120)
        p_op = np.maximum(0.0, 16.2 - zs) * 0.85 * 9.81 + 1.2 * 2.0
        p_ht = np.maximum(0.0, 17.2 - zs) * 1.0 * 9.81
        ax1.plot(p_op, zs, color="#e05614", lw=2.2, label="Эксплуатация (нефтепродукт + 1,2·Pизб)")
        ax1.plot(p_ht, zs, color="#2b5b84", lw=2.0, ls="--", label="Гидроиспытания (вода 17,2 м)")
        ax1.fill_betweenx(zs, 0, p_op, color="#ff792b", alpha=0.18)
        ax1.set_xlabel("Давление, кПа"); ax1.set_ylabel("Высота стенки, м")
        ax1.set_title("Гидростатическое и избыточное давление на стенку", fontsize=11)
        ax1.grid(True, alpha=0.3); ax1.legend(loc="upper right", fontsize=9)

        ax2 = fig.add_axes([0.12, 0.12, 0.78, 0.30])
        wind_kpa = [((w["w_mpa"] or 0.0) * 1000.0) for w in lres["wind"]]
        ax2.barh(range(1, nb + 1), wind_kpa, color="#3b82f6", alpha=0.85)
        ax2.set_xlabel("Расчётное ветровое давление, кПа"); ax2.set_ylabel("Пояс")
        ax2.set_yticks(range(1, nb + 1))
        ax2.set_title("Ветровая нагрузка по поясам стенки (район II, местность A)", fontsize=11)
        ax2.grid(True, axis="x", alpha=0.3)
        pdf.savefig(fig); plt.close(fig)

        # Страница 4 — Напряжения по поясам
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.94, "3. Оценка напряжений по поясам (образец МКЭ-расчёта)", fontsize=14, fontweight="bold", color="#111827")
        mem = [s["hoop_mpa"] for s in lres["strength"]]
        eq = [s["equivalent_mpa"] for s in lres["strength"]]
        allow = [s["resistance_mpa"] for s in lres["strength"]]
        x = np.arange(1, nb + 1)
        ax = fig.add_axes([0.12, 0.50, 0.80, 0.38])
        ax.bar(x - 0.18, mem, width=0.36, label="Кольцевые σm, МПа", color="#2563eb")
        ax.bar(x + 0.18, eq, width=0.36, label="Эквивалентные σe, МПа", color="#f97316")
        ax.plot(x, allow, color="#dc2626", lw=2.0, marker="o", label="Допускаемое R, МПа")
        ax.set_xlabel("Номер пояса"); ax.set_ylabel("Напряжение, МПа"); ax.set_xticks(x)
        ax.set_title("Сравнение напряжений по поясам с допускаемым сопротивлением", fontsize=11)
        ax.grid(True, axis="y", alpha=0.3); ax.legend(fontsize=9)

        t_rows = [[str(i + 1), f"{thick[i]:g}", f"{mem[i]:.1f}", f"{eq[i]:.1f}", f"{allow[i]:.1f}", "Выполнен" if eq[i] <= allow[i] else "Проверить"] for i in range(nb)]
        ax_t = fig.add_axes([0.08, 0.08, 0.84, 0.35]); ax_t.axis("off")
        tbl = ax_t.table(cellText=t_rows, colLabels=["Пояс", "t, мм", "σm, МПа", "σe, МПа", "R, МПа", "Критерий"], loc="center", cellLoc="center")
        tbl.auto_set_font_size(False); tbl.set_fontsize(9); tbl.scale(1, 1.32)
        for col in range(6):
            tbl[(0, col)].set_facecolor("#1f2937"); tbl[(0, col)].get_text().set_color("white"); tbl[(0, col)].get_text().set_fontweight("bold")
        pdf.savefig(fig); plt.close(fig)

        # Страница 5 — Устойчивость и профили образующих
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.94, "4. Устойчивость и отклонения образующих", fontsize=14, fontweight="bold", color="#111827")
        ax1 = fig.add_axes([0.12, 0.54, 0.78, 0.33])
        th = np.linspace(0, 2 * math.pi, 240)
        ax1.plot(np.cos(th), np.sin(th), color="#9ca3af", ls="--", lw=1.2, label="Идеальный цилиндр")
        ax1.plot((1 + 0.14 * np.cos(8 * th)) * np.cos(th), (1 + 0.14 * np.cos(8 * th)) * np.sin(th), color="#dc2626", lw=2.0, label="Первая форма потери устойчивости (демо)")
        ax1.set_aspect("equal"); ax1.axis("off")
        ax1.set_title("Схема потери устойчивости пустого резервуара (ветровая нагрузка)", fontsize=11)
        ax1.legend(loc="lower center", fontsize=9)

        ax2 = fig.add_axes([0.12, 0.12, 0.78, 0.33])
        z_pts = np.array(proj["heights"])
        for g_idx, col in ((0, "#2563eb"), (5, "#dc2626"), (12, "#059669")):
            vals_g = [float(proj["values"][j][g_idx]) for j in range(nb + 1)]
            ax2.plot(vals_g, z_pts, marker="o", ms=3.5, lw=1.8, color=col, label=f"Образующая {g_idx + 1} ({angles[g_idx]:.0f}°)")
        ax2.plot(z_pts * 1000.0 / 200.0, z_pts, color="#6b7280", ls="--", lw=1.0, label="Допуск ±H/200")
        ax2.plot(-z_pts * 1000.0 / 200.0, z_pts, color="#6b7280", ls="--", lw=1.0)
        ax2.set_xlabel("Отклонение Δr, мм"); ax2.set_ylabel("Высота, м")
        ax2.set_title("Профили характерных образующих относительно допуска H/200", fontsize=11)
        ax2.grid(True, alpha=0.3); ax2.legend(fontsize=8.5, loc="best")
        pdf.savefig(fig); plt.close(fig)

        # Страница 6 — Выводы и дисклеймер
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.92, "5. Выводы и рекомендации (образец)", fontsize=14, fontweight="bold", color="#111827")
        text = (
            "1. Данный PDF является демонстрационным образцом структуры технического отчёта,\n"
            "   формируемого автоматически платформой ANSYS REPORT (полная версия выдаётся\n"
            "   в редактируемом формате Word .docx, PDF и Excel .xlsx после расчёта в Ansys).\n\n"
            f"2. Объект: {ri['tank_name']} № {ri['tag']} (Ø{proj['diameter']} × {proj['height']} м, {nb} поясов, сталь {ri['steel_name']}).\n"
            f"   Максимальный аналитический запас устойчивости и напряжения по ГОСТ 31385\n"
            f"   и СП 20.13330 рассчитаны для уровня налива {li['fill_height_m']} м и плотности {float(li['product_density_t_m3'])*1000:.0f} кг/м³.\n\n"
            "3. В боевом заказе раздел 5 заполняется результатами фактического конечно-элементного\n"
            "   расчёта в Ansys Mechanical (оболочка SHELL181 с учётом замеров и вмятин, балки\n"
            "   крыши BEAM188, сравнение с идеальным РВС и нелинейная устойчивость Eigenvalue Buckling).\n\n"
            "4. Важно: результаты автоматического расчёта носят расчётно-справочный характер.\n"
            "   Итоговые выводы и применение отчёта в экспертизе промышленной безопасности (ЭПБ)\n"
            "   подлежат проверке аттестованным экспертом.\n\n"
            "Поддержка: для собственных резервуаров загрузите Excel/JSON замеров в студии\n"
            "или нажмите «Демо-проект в 1 клик» на главной странице."
        )
        fig.text(0.08, 0.85, text, va="top", ha="left", fontsize=10.5, linespacing=1.55, color="#1f2937")
        fig.text(0.5, 0.08, "ANSYS REPORT · Демонстрационный образец", ha="center", fontsize=9.5, color="#6b7280")
        pdf.savefig(fig); plt.close(fig)
    os.replace(tmp_pdf, dest)


def ensure_sample_reports(data_dir: Path) -> tuple[Path, Path]:
    """Строит и кэширует Sample_Report_RVS10000.{docx,pdf} в data_dir/samples/."""
    samples = Path(data_dir) / "samples"
    docx_path = samples / "Sample_Report_RVS10000.docx"
    pdf_path = samples / "Sample_Report_RVS10000.pdf"
    ver_path = samples / ".ver"
    with _SAMPLE_LOCK:
        if (
            ver_path.exists()
            and ver_path.read_text(encoding="utf-8").strip() == _SAMPLE_VERSION
            and docx_path.exists()
            and pdf_path.exists()
        ):
            return pdf_path, docx_path
        samples.mkdir(parents=True, exist_ok=True)
        bundle = demo_project_bundle()
        _build_sample_docx(bundle, docx_path)
        _build_sample_pdf(bundle, pdf_path)
        ver_path.write_text(_SAMPLE_VERSION, encoding="utf-8")
        return pdf_path, docx_path
