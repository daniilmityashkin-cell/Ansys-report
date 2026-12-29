# -*- coding: utf-8 -*-
# Накладывает нагрузки (loads_data.py) на модель резервуара в Mechanical: на каждый расчётный случай создаётся свой Static Structural,
# в нём - опоры, ускорение свободного падения и блок Commands (APDL) с давлениями (гидростатика, избыточное давление, вакуум, снег, ветер)
# и силами от масс оборудования и теплоизоляции. Запускается через Workbench (как остальные скрипты) или вручную: Automation -> Scripting.
# НЕ ПРОВЕРЕНО в реальном Ansys: проверьте направление стрелок давления (если не так - переменная ANSYS_REPORT_FLIP=1) и журнал log_loads.txt.
import os, io
import System


def _rd(path, enc="utf-8"):
    """Читает файл целиком и сразу закрывает (IronPython не закрывает неявно: повторное чтение даёт «файл занят»)."""
    fh_ = io.open(path, encoding=enc)
    try:
        return fh_.read()
    finally:
        fh_.close()

out = os.environ.get("ANSYS_REPORT_OUT") or os.path.join(os.environ["TEMP"], "ansys_report_out")
System.IO.Directory.CreateDirectory(out)
AXIS = (os.environ.get("ANSYS_REPORT_AXIS") or "Z").upper()       # вертикаль модели: геометрия из «RVS Geometry» - Z
FLIP = os.environ.get("ANSYS_REPORT_FLIP") == "1"                  # поменять направление давления, если нормали оболочек смотрят внутрь
USE_MASSES = os.environ.get("ANSYS_REPORT_NO_MASSES") != "1"
log = []


def say(t):
    log.append(t)
    print(t)

ns_globals = {}
path = os.environ.get("ANSYS_REPORT_LOADS") or os.path.join(out, "loads_data.py")      # при ручном запуске: положите loads_data.py в эту папку
exec(_rd(path), ns_globals)
L = ns_globals["LOADS"]
D = L["geometry"]["diameter_mm"]
H = L["geometry"]["wall_height_mm"]
R = D / 2.0
try:
    ExtAPI.Application.ActiveUnitSystem = MechanicalUnitSystem.StandardNMM
except Exception as e:
    say(u"Единицы: %s" % e)
model = ExtAPI.DataModel.Project.Model
AX = {"X": 0, "Y": 1, "Z": 2}[AXIS]
VERT = ("X", "Y", "Z")[AX]


def vcoord(c):
    return c[AX]


# ---------- 1. Классификация граней: стенка, крыша, днище (по высоте центра и площади) ----------
def faces_of_model():
    res = []
    geo = ExtAPI.DataModel.GeoData
    for asm in geo.Assemblies:
        for part in asm.Parts:
            for body in part.Bodies:
                for f in body.Faces:
                    res.append(f)
    return res

faces = faces_of_model()
if not faces:
    raise Exception(u"в модели нет граней")


def verts_of(f):
    """Координаты вершин грани (GeoData отдаёт метры или мм); если у грани нет вершин - вершины её рёбер."""
    pts = []
    try:
        for v in f.Vertices:
            pts.append([v.X, v.Y, v.Z])
    except Exception:
        pass
    if not pts:
        try:
            for e in f.Edges:
                for v in e.Vertices:
                    pts.append([v.X, v.Y, v.Z])
        except Exception:
            pass
    if not pts:
        c = f.Centroid
        pts.append([c[0], c[1], c[2]])
    return pts

info = []
for f in faces:
    c = f.Centroid
    info.append((f, [c[0], c[1], c[2]], f.Area, verts_of(f)))
allv = [p for _, _, _, vs in info for p in vs]
spans = [max(p[i] for p in allv) - min(p[i] for p in allv) for i in range(3)]
span_all = max(spans)
scale = 1000.0 if span_all < H * 0.05 else 1.0                                      # GeoData отдаёт метры или мм: приводим к мм
# вертикаль модели определяем по геометрии: размер по вертикали = высота стенки (если высота не равна диаметру)
cand = [i for i in range(3) if abs(spans[i] * scale - H) < 0.25 * H]
if len(cand) == 1 and cand[0] != AX:
    say(u"Вертикальная ось по геометрии: %s (в настройках была %s)" % (("X", "Y", "Z")[cand[0]], AXIS))
    AX = cand[0]
    VERT = ("X", "Y", "Z")[AX]
say(u"Грани: %d, масштаб координат к мм: %g, размеры модели по X/Y/Z, мм: %.0f / %.0f / %.0f" % (len(info), scale, spans[0] * scale, spans[1] * scale, spans[2] * scale))
wall_area = 3.14159 * D * H
groups = {"wall": [], "roof": [], "bottom": [], "other": []}
for f, c, a, vs in info:
    zs = [vcoord(p) * scale for p in vs]
    zmin, zmax = min(zs), max(zs)
    area = a * scale * scale
    zc = vcoord(c) * scale
    if area < 0.001 * wall_area:
        kind = "other"
    elif zmax < 0.03 * H:
        kind = "bottom"                                    # днище и окрайка: плоские грани у отметки 0
    elif zmin > 0.97 * H:
        kind = "roof"                                      # купол: начинается на отметке верха стенки
    elif (zmax - zmin) >= 0.01 * H:
        kind = "wall"
    else:
        kind = "other"
    groups[kind].append((zc, f, area))
    say(u"  грань: z %.0f..%.0f мм, площадь %.1f м2 -> %s" % (zmin, zmax, area / 1e6, kind))
for k_ in groups:
    groups[k_] = sorted(groups[k_], key=lambda t: t[0])
groups["annular"] = []
if len(groups["bottom"]) >= 2:                              # самая большая плоская грань - днище, меньшая - окрайка
    b_ = sorted(groups["bottom"], key=lambda t: -t[2])
    groups["bottom"], groups["annular"] = [b_[0]], b_[1:]
for k_ in groups:
    groups[k_] = [t[1] for t in groups[k_]]                 # грани стенки снизу вверх: номер грани = номер пояса
say(u"Стенка: %d, крыша: %d, днище: %d, прочие (патрубки и т.п.): %d" % (len(groups["wall"]), len(groups["roof"]), len(groups["bottom"]), len(groups["other"])))


def named_selection(name, entities):
    if not entities:
        return None
    try:
        for old in model.NamedSelections.GetChildren[Ansys.ACT.Automation.Mechanical.NamedSelection](False):
            if old.Name == name:
                old.Delete()
    except Exception as e:
        say(u"  (не удалось проверить прежние выборки: %s)" % e)
    sel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
    sel.Entities = entities
    ns = model.AddNamedSelection()
    ns.Name = name
    ns.Location = sel
    return ns

ns_wall = named_selection("AR_WALL", groups["wall"])
ns_roof = named_selection("AR_ROOF", groups["roof"])
ns_bottom = named_selection("AR_BOTTOM", groups["bottom"])
ns_annular = named_selection("AR_ANNULAR", groups["annular"])
edges = []
for f in groups["wall"] + groups["bottom"]:
    for e in f.Edges:
        c = e.Centroid
        if abs(vcoord(c) * scale) < 0.005 * H and e.Length * scale > 0.5 * 3.14159 * D:
            edges.append(e)
ns_base = named_selection("AR_BASE_EDGE", edges)
say(u"Именованные выборки: AR_WALL=%s AR_ROOF=%s AR_BOTTOM=%s AR_BASE_EDGE=%d рёбер" % (ns_wall is not None, ns_roof is not None, ns_bottom is not None, len(edges)))


# ---------- 2. APDL для расчётного случая ----------
def fmt(x):
    return repr(float(x))


def apdl_case(case):
    z = ("X", "Y", "Z")[AX]
    h1_ax = (AX + 1) % 3
    h2_ax = (AX + 2) % 3
    h1 = ("X", "Y", "Z")[h1_ax]
    h2 = ("X", "Y", "Z")[h2_ax]
    sign = -1.0 if FLIP else 1.0
    pon_p = float(case.get("pontoon_mpa") or 0.0)
    bot_f = float(case.get("bottom_force_n") or 0.0)
    seis = case.get("seismic")
    s_belts = (seis.get("belts") or []) if seis else []
    t = []
    t.append(u"! ANSYS REPORT: нагрузки случая '%s'. Давление: + изнутри наружу (грань 1, нормали наружу). FLIP=%s" % (case["name"], FLIP))
    if case["gravity"] or seis:
        ac = [0.0, 0.0, 0.0]
        if case["gravity"]:
            ac[AX] = float(L["gravity_mm_s2"])
        if seis:
            ac[h1_ax] = float(seis.get("a_i_g") or 0.0) * float(L["gravity_mm_s2"])
        t.append(u"ACEL,%s,%s,%s" % (fmt(ac[0]), fmt(ac[1]), fmt(ac[2])))
    t.append(u"*DIM,wz_lo,ARRAY,%d\n*DIM,wz_hi,ARRAY,%d\n*DIM,wp,ARRAY,%d" % tuple([max(len(case["wind"]), 1)] * 3))
    for i, w in enumerate(case["wind"], 1):
        t.append(u"wz_lo(%d)=%s\nwz_hi(%d)=%s\nwp(%d)=%s" % (i, fmt(w["z_lo_mm"]), i, fmt(w["z_hi_mm"]), i, fmt(w["p_mpa"])))
    if s_belts:
        t.append(u"*DIM,sz_lo,ARRAY,%d\n*DIM,sz_hi,ARRAY,%d\n*DIM,sp,ARRAY,%d" % tuple([len(s_belts)] * 3))
        for i, sb in enumerate(s_belts, 1):
            t.append(u"sz_lo(%d)=%s\nsz_hi(%d)=%s\nsp(%d)=%s" % (i, fmt(sb["z_lo_mm"]), i, fmt(sb["z_hi_mm"]), i, fmt(sb["p_mpa"])))
    hy = case.get("hydro")
    grad = hy["gradient_mpa_mm"] if hy else 0.0
    zfs = hy["free_surface_mm"] if hy else 0.0
    t.append(u"pu=%s\nproof=%s\ngrad=%s\nzfs=%s\nponp=%s\nnw=%d\nns=%d\nsg=%s" % (
        fmt(case["uniform_mpa"]), fmt(case["roof_extra_mpa"]), fmt(grad), fmt(zfs), fmt(pon_p), len(case["wind"]), len(s_belts), fmt(sign)))
    body = [
        u"ALLSEL,ALL",
        u"%s" % (u"CMSEL,S,AR_WALL,NODE\nESLN,S,1\n" if ns_wall is not None else u""),
        u"*GET,emax,ELEM,0,NUM,MAX",
        u"*DO,ee,1,emax",
        u"*IF,ESEL(ee),EQ,1,THEN",
        u"  *GET,zc,ELEM,ee,CENT,%s" % z,
        u"  pv=pu",
        u"  *IF,grad,GT,0,AND,zc,LT,zfs,THEN",
        u"    pv=pv+grad*(zfs-zc)+ponp",
        u"  *ENDIF",
        u"  *IF,nw,GT,0,THEN",
        u"    *DO,kk,1,nw",
        u"      *IF,zc,GE,wz_lo(kk),AND,zc,LT,wz_hi(kk),THEN",
        u"        pv=pv+wp(kk)",
        u"      *ENDIF",
        u"    *ENDDO",
        u"  *ENDIF",
        u"  *IF,ns,GT,0,THEN",
        u"    *GET,xc_,ELEM,ee,CENT,%s" % h1,
        u"    *GET,yc_,ELEM,ee,CENT,%s" % h2,
        u"    cth_=COS(ATAN2(yc_,xc_))",
        u"    *DO,kk,1,ns",
        u"      *IF,zc,GE,sz_lo(kk),AND,zc,LT,sz_hi(kk),THEN",
        u"        pv=pv+sp(kk)*cth_",
        u"      *ENDIF",
        u"    *ENDDO",
        u"  *ENDIF",
        u"  SFE,ee,1,PRES,,sg*pv",
        u"*ENDIF",
        u"*ENDDO",
    ] if ns_wall is not None else []
    t.extend(body)
    roof_f = float((L.get("model") or {}).get("roof_force_n") or 0.0)
    snow_f = -case["roof_extra_mpa"] * 3.14159265 * R * R if roof_f else 0.0     # схема эталона Т-001: снег Fсн = S·πR² на верхнюю кромку стенки, не на настил
    if ns_roof is not None:
        t += [u"ALLSEL,ALL", u"CMSEL,S,AR_ROOF,NODE", u"ESLN,S,1", u"SFE,ALL,1,PRES,,sg*(pu%s)" % (u"" if roof_f else u"+proof")]
    if ns_bottom is not None and hy:
        t += [u"ALLSEL,ALL", u"CMSEL,S,AR_BOTTOM,NODE", u"ESLN,S,1", u"SFE,ALL,1,PRES,,sg*(pu+grad*zfs+ponp)"]
    # силы от масс оборудования и теплоизоляции (метал. конструкции модели учитываются самой моделью и ускорением)
    t.append(u"FCUM,ADD")                              # силы на общих узлах (кромка, границы поясов) складываются, а не заменяют друг друга
    top_f = snow_f
    if case["masses"] and USE_MASSES:
        g = L["gravity_mm_s2"] / 1000.0
        by_loc = {}
        top_f += roof_f
        for m in L["point_masses"]:
            if roof_f and m["location"] == "roof":        # вес крыши задан силой F (металл и оборудование в ней); изоляция крыши - туда же, на кромку
                if m.get("category") == "insulation":
                    top_f += m["mass_kg"] * g
                continue
            by_loc[m["location"]] = by_loc.get(m["location"], 0.0) + m["mass_kg"]
        for loc, kg in sorted(by_loc.items()):
            if loc == "roof" and ns_roof is not None:
                t += [u"ALLSEL,ALL", u"CMSEL,S,AR_ROOF,NODE"]
            elif loc.startswith("belt_") and ns_wall is not None:
                k = int(loc[5:]) - 1
                lo, hi = L["belt_z_mm"][k]
                t += [u"ALLSEL,ALL", u"CMSEL,S,AR_WALL,NODE", u"NSEL,R,LOC,%s,%s,%s" % (z, fmt(lo - 0.01), fmt(hi + 0.01))]
            else:
                continue
            t += [u"*GET,nn,NODE,0,COUNT", u"*IF,nn,GT,0,THEN", u"fn=%s/nn" % fmt(-kg * g), u"F,ALL,F%s,fn" % z, u"*ENDIF"]
    if bot_f and ns_bottom is not None:                    # вес понтона на стойках (опорожнённый резервуар)
        t += [u"ALLSEL,ALL", u"CMSEL,S,AR_BOTTOM,NODE",
              u"*GET,nn,NODE,0,COUNT", u"*IF,nn,GT,0,THEN", u"fn=%s/nn" % fmt(-bot_f), u"F,ALL,F%s,fn" % z, u"*ENDIF"]
    if top_f and ns_wall is not None:                     # как в эталоне Т-001: F, изоляция крыши и снег - на верхнюю кромку стенки
        t += [u"ALLSEL,ALL", u"CMSEL,S,AR_WALL,NODE", u"NSEL,R,LOC,%s,%s,%s" % (z, fmt(H - 1.0), fmt(H * 10.0)),
              u"*GET,nn,NODE,0,COUNT", u"*IF,nn,GT,0,THEN", u"fn=%s/nn" % fmt(-top_f), u"F,ALL,F%s,fn" % z, u"*ENDIF"]
    t.append(u"FCUM,REPL")
    wv = case.get("wind_vector")
    if wv and ns_wall is not None:                     # ветер-возмущение (эталон Т-001): постоянный вектор давления по всей стенке, SURF154 в глобальных осях
        t += [u"/PREP7", u"*GET,etm_,ETYP,0,NUM,MAX", u"etw_=etm_+1", u"ET,etw_,154", u"KEYOPT,etw_,2,1",
              u"*GET,csm_,CDSY,0,NUM,MAX", u"csw_=MAX(csm_+1,11)", u"LOCAL,csw_,0,0,0,0,0,0,0", u"CSYS,0",        # KEYOPT(2)=1 требует локальную СК (= глобальной, как в ds.dat эталона)
              u"ALLSEL,ALL", u"CMSEL,S,AR_WALL,NODE", u"ESLN,S,1", u"ESEL,R,ENAME,,181", u"TYPE,etw_", u"ESYS,csw_", u"ESURF,,TOP", u"ESYS,0",
              u"ALLSEL,ALL", u"/SOLU", u"ESEL,S,TYPE,,etw_", u"SFE,ALL,%d,PRES,,%s" % (wv["axis"] + 1, fmt(wv["mpa"]))]
    t.append(u"ALLSEL,ALL")
    return u"\n".join(t)


# ---------- 3. Расчётные случаи ----------
base = None
for a in model.Analyses:
    if a.Name.startswith("Static"):
        base = a
        break
REUSE_FIRST = os.environ.get("ANSYS_REPORT_REUSE_FIRST") == "1"
extra_apdl = globals().get("EXTRA_APDL", u"")
statics = {}
for ci, case in enumerate(L["cases"]):
    try:
        an = base if (REUSE_FIRST and ci == 0 and base is not None) else model.AddStaticStructuralAnalysis()
        an.Name = u"AR: " + case["name"]
        if os.environ.get("ANSYS_REPORT_LARGE_DEFLECTION", "0") == "1" and case["id"] != "vacuum":       # вакуум - база для устойчивости: линейный, иначе множитель считается от деформированного состояния и теряет смысл; # по умолчанию выключено: в прогоне с большими перемещениями решения не сходились (Unconverged); ГОСТ Р 58622 п. 7.2.7.1: геометрически нелинейный (большие перемещения) упругий расчёт
            try:
                an.AnalysisSettings.LargeDeflection = True
                an.AnalysisSettings.AutomaticTimeStepping = AutomaticTimeStepping.On
                an.AnalysisSettings.InitialSubsteps = 5
                an.AnalysisSettings.MinimumSubsteps = 5
                an.AnalysisSettings.MaximumSubsteps = 30
            except Exception as e:
                say(u"  большие перемещения для '%s': %s" % (case["name"], e))
        statics[case["id"]] = an
        if ns_bottom is not None or ns_annular is not None:      # закрепление по днищу (как в ГОСТ Р 58622): днище и окрайка закреплены по всем степеням свободы
            for nsx in (ns_bottom, ns_annular):
                if nsx is not None:
                    fx = an.AddFixedSupport()
                    fx.Location = nsx
        elif ns_base is not None:
            fx = an.AddFixedSupport()
            fx.Location = ns_base
        sn = an.AddCommandSnippet()
        sn.Name = u"AR нагрузки: " + case["name"]
        sn.AppendText((extra_apdl + u"\n" if extra_apdl else u"") + apdl_case(case))
        try:                                   # стандартные результаты: попадают в сводку и отчёт без ручных действий
            sol = an.Solution
            td = sol.AddTotalDeformation(); td.Name = u"Total Deformation"
            eq = sol.AddEquivalentStress(); eq.Name = u"Equivalent Stress"
            k = 0
            for f in groups["wall"]:
                k += 1
                sel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
                sel.Entities = [f]
                ez = sol.AddEquivalentStress()
                ez.Location = sel
                ez.Name = u"Equivalent Stress (пояс %d)" % k
        except Exception as e:
            say(u"  результаты не добавлены: %s" % e)
        say(u"Случай '%s': создан, нагрузки заданы" % case["name"])
    except Exception as e:
        say(u"ОШИБКА случая '%s': %s" % (case["name"], e))

# ---------- 4. Устойчивость как в эталоне Т-001 (tools/diag/etalon_T001_wb.md): пустой резервуар, нелинейная статика (большие перемещения)
# с ветром-возмущением - вектор w0 по всей стенке вдоль горизонтальной оси, затем Eigenvalue Buckling от неё (множитель - ко всем нагрузкам).
# Направления подписаны как в эталоне (там вертикаль X): «Y» - первая горизонтальная ось после вертикали, «Z» - вторая (при вертикали Z это X и Y).
def link_prestress(bk, src):
    cands = [bk]
    try:
        for ch in bk.Children:
            cands.append(ch)
    except Exception:
        pass
    for obj in cands:
        for attr in ("PreStressICEnvironment", "PreStressEnvironment"):
            if hasattr(obj, attr):
                try:
                    setattr(obj, attr, src)
                    return True
                except Exception as e:
                    say(u"  связь через %s.%s: %s" % (obj.GetType().Name, attr, e))
    return False


w_dist = float((L.get("model") or {}).get("wind_disturbance_mpa") or 0.0)
base_case = [c for c in L["cases"] if c["id"] == "vacuum"]
if not base_case:
    say(u"Устойчивость не добавлена: нет случая 'vacuum' (пустой резервуар)")
elif w_dist <= 0:
    say(u"Устойчивость не добавлена: нет ветрового давления w0 (LOADS['model']['wind_disturbance_mpa'])")
else:
    for lab, k_ax, sgn in ((u"Y", 1, 1.0), (u"Z", 2, -1.0)):           # как в эталоне: +300 Па по Y, -300 Па по Z
        try:
            c = dict(base_case[0])
            c["id"] = "stab_" + lab
            c["name"] = u"Устойчивость, ветер " + lab
            c["wind"] = []
            c["wind_vector"] = {"axis": (AX + k_ax) % 3, "mpa": sgn * w_dist}
            an = model.AddStaticStructuralAnalysis()
            an.Name = u"AR: " + c["name"]
            st_ = an.AnalysisSettings
            st_.LargeDeflection = True
            try:
                st_.AutomaticTimeStepping = AutomaticTimeStepping.On
                st_.InitialSubsteps = 5
                st_.MinimumSubsteps = 1
                st_.MaximumSubsteps = 50
            except Exception as e:
                say(u"  шаги нелинейной статики: %s" % e)
            for nsx in ((ns_bottom, ns_annular) if (ns_bottom is not None or ns_annular is not None) else (ns_base,)):
                if nsx is not None:
                    fx = an.AddFixedSupport()
                    fx.Location = nsx
            sn = an.AddCommandSnippet()
            sn.Name = u"AR нагрузки: " + c["name"]
            sn.AppendText((extra_apdl + u"\n" if extra_apdl else u"") + apdl_case(c))
            bk = model.AddEigenvalueBucklingAnalysis()
            bk.Name = u"Eigenvalue Buckling: направление ветра " + lab
            say(u"Устойчивость %s: предварительное нагружение %s" % (lab, u"связано" if link_prestress(bk, an) else u"НЕ связано"))
            try:
                bk.AnalysisSettings.MaximumModesToFind = 2
            except Exception as e:
                say(u"  число форм: %s" % e)
            try:
                ast_ = bk.AnalysisSettings
                cur_ = ast_.IncludeNegativeLoadMultiplier
                ast_.IncludeNegativeLoadMultiplier = getattr(type(cur_), "No")
            except Exception as e:
                say(u"  отрицательные множители: %s" % e)
            for mi in (1, 2):
                td = bk.Solution.AddTotalDeformation()
                td.Name = u"Total Deformation" if mi == 1 else u"Total Deformation %d" % mi
                td.Mode = mi
            say(u"Устойчивость: ветер %s, вектор %g МПа по оси %s, большие перемещения" % (lab, sgn * w_dist, ("X", "Y", "Z")[(AX + k_ax) % 3]))
        except Exception as e:
            say(u"ОШИБКА устойчивости (ветер %s): %s" % (lab, e))

f = io.open(os.path.join(out, "log_loads.txt"), "w", encoding="utf-8")
f.write(u"\n".join(log))
f.close()
