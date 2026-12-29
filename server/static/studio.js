// Студия геометрии: пошаговый ввод замеров → восстановленная стенка → конструкция → нагрузки → страница расчёта.
import { modelQuality } from "./model-runtime.js";
let THREE, OrbitControls, modelControls, modelInspector, enginePromise;
function ensure3D() {
  if (!enginePromise) enginePromise = Promise.all([import('three'), import('three/addons/OrbitControls.js'), import('./model-controls.js'), import('./model-inspector.js')]).then(([three, orbit, controls, inspector]) => { THREE=three; OrbitControls=orbit.OrbitControls; modelControls=controls.modelControls; modelInspector=inspector.modelInspector; }).catch(error => {enginePromise=null;throw error;});
  return enginePromise;
}

const root = document.getElementById("studio");
const $ = (id) => document.getElementById(id);
const csrf = root.dataset.csrf;
const STEPS = 7;
function thickOf(v) { const x = parseFloat(String(v === null || v === undefined ? "" : v).replace(",", ".").trim()); return isFinite(x) && x > 0 ? x : null; }
const S = { D: 34.2, H: 12, angles: [], heights: [], values: [], thick: [], defects: [], raw: null, nozzles: [], title: "РВС-10000" };
let step = 1;
let titleTouched = false;                                       // название меняем по имени файла, пока его не правили руками

function num(v, d) { const x = parseFloat(String(v).replace(",", ".").replace("−", "-").trim()); return isFinite(x) ? x : (d === undefined ? 0 : d); }
function showErr(m) { const e = $("st-err"); e.textContent = m || ""; e.hidden = !m; if (m) e.scrollIntoView({ block: "center" }); }
function jet(t) { t = Math.min(1, Math.max(0, t)); const c = (k) => Math.min(1, Math.max(0, 1.5 - Math.abs(4 * t - k))); return [c(3), c(2), c(1)]; }
function rgb(a) { return "rgb(" + a.map((x) => Math.round(x * 255)).join(",") + ")"; }

/* ---------- данные ---------- */
function makeGrid(ng, nz) {
  S.D = num($("p-D").value, 30); S.H = num($("p-H").value, 18);
  S.angles = Array.from({ length: ng }, (_, i) => +(360 * i / ng).toFixed(4));
  S.heights = Array.from({ length: nz + 1 }, (_, k) => +(S.H * k / nz).toFixed(4));
  S.values = Array.from({ length: nz + 1 }, () => Array(ng).fill(0));
  S.thick = Array(nz).fill(null);                                // толщины обязательны: молча подставлять нельзя
}
function resizeTo(ng, nz) {                                   // меняем размер сетки, сохраняя совпадающие ячейки
  const old = S.values, ot = S.thick;
  makeGrid(ng, nz);
  old.forEach((row, j) => { if (j < S.values.length) row.forEach((v, i) => { if (i < ng) S.values[j][i] = v; }); });
  ot.forEach((t, j) => { if (j < nz) S.thick[j] = t; });
}
function readParams() {
  S.title = $("p-title").value; S.D = num($("p-D").value, S.D); S.H = num($("p-H").value, S.H);
  $("st-tank").textContent = S.title + " · " + S.D + " × " + S.H + " м";
}

/* ---------- шаг 1: таблица ---------- */
function drawGrid() {
  const ng = S.angles.length, nz = S.heights.length - 1;
  let mx = 1; S.values.forEach((r) => r.forEach((v) => { mx = Math.max(mx, Math.abs(v)); }));
  let h = "<tr><th>z, м</th>" + S.angles.map((a, i) => "<th>" + (i + 1) + "<br><input data-a=\"" + i + "\" value=\"" + a + "\"></th>").join("") + "<th>t, мм</th></tr>";
  for (let j = 0; j <= nz; j++) {
    h += "<tr><th><input data-z=\"" + j + "\" value=\"" + S.heights[j] + "\"></th>";
    for (let i = 0; i < ng; i++) {
      const v = S.values[j][i], k = v / mx;
      const bg = k > 0 ? "rgba(255,90,70," + Math.min(.75, k * .75) + ")" : k < 0 ? "rgba(70,130,255," + Math.min(.75, -k * .75) + ")" : "transparent";
      h += "<td style=\"background:" + bg + "\"><input data-j=\"" + j + "\" data-i=\"" + i + "\" value=\"" + v + "\"></td>";
    }
    h += j === 0 ? "<td class=\"muted\">—</td>" : "<td><input data-t=\"" + (j - 1) + "\" value=\"" + (S.thick[j - 1] === null || S.thick[j - 1] === undefined ? "" : S.thick[j - 1]) + "\"" + (thickOf(S.thick[j - 1]) === null ? " class=\"need\" placeholder=\"?\"" : "") + "></td>";
    h += "</tr>";
  }
  $("grid").innerHTML = h;
  $("fill-count").textContent = "Заполнено: " + countFilled() + " из " + ng + " образующих";
}
function countFilled() { let c = 0; for (let i = 0; i < S.angles.length; i++) { let any = false; for (let j = 1; j < S.values.length; j++) if (S.values[j][i] !== 0) any = true; if (any) c++; } return c; }
$("grid").addEventListener("change", (e) => {
  const t = e.target, d = t.dataset;
  if (d.j !== undefined) S.values[+d.j][+d.i] = num(t.value);
  else if (d.a !== undefined) S.angles[+d.a] = num(t.value);
  else if (d.z !== undefined) S.heights[+d.z] = num(t.value);
  else if (d.t !== undefined) S.thick[+d.t] = thickOf(t.value);
  drawGrid();
});
/* быстрый ввод толщин: список, диапазоны («1-2=16; 3-4=15») или одно число для всех; столбец из Excel - вставкой в клетку */
function parseThick(text, nz) {
  const t = String(text || "").replace(/мм/gi, " ").replace(/[–—]/g, "-").trim();
  if (!t) throw new Error("Введите толщины поясов.");
  const out = Array(nz).fill(null);
  if (/[=:]/.test(t)) {
    t.split(/[;\n]+/).map((r) => r.trim()).filter((r) => r).forEach((r) => {
      const m = r.match(/^(\d+)\s*(?:-\s*(\d+))?\s*[=:]\s*(\d+(?:[.,]\d+)?)$/);
      if (!m) throw new Error("Не понял «" + r + "». Пример: 1-2=16; 3-4=15");
      const a = +m[1], b = +(m[2] || m[1]), v = thickOf(m[3]);
      if (a < 1 || b > nz || a > b || v === null) throw new Error("Пояса «" + r + "»: номера от 1 до " + nz + ", толщина больше нуля.");
      for (let k = a; k <= b; k++) out[k - 1] = v;
    });
    const miss = out.map((v, k) => v === null ? k + 1 : 0).filter((k) => k);
    if (miss.length) throw new Error("Не заданы пояса: " + miss.join(", "));
    return out;
  }
  const nums = (t.match(/\d+(?:[.,]\d+)?/g) || []).map(thickOf);
  if (nums.some((v) => v === null)) throw new Error("Толщина должна быть больше нуля.");
  if (nums.length === 1) return out.fill(nums[0]);
  if (nums.length !== nz) throw new Error("Указано толщин: " + nums.length + ", а поясов: " + nz + ". Введите ровно " + nz + " чисел, одно число для всех или диапазоны вида 1-2=16.");
  return nums;
}
let thCols = [];
function thMsg(m, bad) { const e = $("th-msg"); e.textContent = m || ""; e.className = "srcmsg" + (bad ? " bad" : ""); }
function thUse(k, src) {
  const c = thCols[k]; if (!c) return;
  S.thick = c.values.slice(); showErr(""); drawGrid(); $("th-pick").hidden = true;
  thMsg("Распознано из " + src + " (" + c.how + (thCols.length > 1 ? ", столбец «" + c.name + "»" : "") + "): " + c.values.length + " поясов. Проверьте значения в таблице.");
}
async function thAuto(file, text, src) {                           // распознавание документа на сервере; результат всегда показывается для проверки
  const fd = new FormData(); fd.append("csrf", csrf); fd.append("nz", S.heights.length - 1); fd.append("text", text || "");
  if (file) fd.append("doc", file);
  thMsg("Читаю документ…");
  const r = await fetch("/studio/thickness", { method: "POST", body: fd, credentials: "same-origin" }), d = await r.json();
  if (!r.ok) { $("th-pick").hidden = true; thMsg(d.error || "Не удалось распознать", true); return false; }
  thCols = d.columns;
  if (thCols.length > 1) {
    $("th-col").innerHTML = thCols.map((c, k) => "<option value=\"" + k + "\">" + c.name + ": " + c.values.join(" ") + "</option>").join(""); $("th-pick").hidden = false;
    thMsg("В документе найдено столбцов: " + thCols.length + ". Выберите нужный (для прочности обычно берут минимальные толщины, для устойчивости — максимальные).");
    thUse(0, src); $("th-pick").hidden = false;
  } else thUse(0, src);
  return true;
}
$("th-use").onclick = () => thUse(+$("th-col").value, "документа");
$("th-file").onchange = async (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) { try { await thAuto(f, "", "«" + f.name + "»"); } catch (er) { thMsg(er.message, true); } } };
$("th-apply").onclick = async () => {
  const txt = $("th-all").value;
  thMsg(""); $("th-pick").hidden = true;
  try { S.thick = parseThick(txt, S.heights.length - 1); showErr(""); drawGrid(); $("th-all").value = ""; return; }
  catch (e) {
    if (txt.trim().length < 25 || /^[\d\s.,;:=\-–]+$/.test(txt)) {                          // только числа и разделители - это список толщин, а не документ
      showErr(e.message + (/Указано толщин/.test(e.message) ? " Число поясов задаётся полем «Отметок по высоте» (сейчас " + (S.heights.length - 1) + "): измените его и нажмите «Создать сетку»." : ""));
      return;
    }                                                                              // иначе это вставленный документ: пробуем распознать на сервере
  }
  try { if (await thAuto(null, txt, "вставленного текста")) $("th-all").value = ""; } catch (er) { thMsg(er.message, true); }
};
$("th-all").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("th-apply").click(); } });
$("grid").addEventListener("paste", (e) => {
  const t = e.target; if (!t.dataset || t.dataset.t === undefined) return;
  const txt = (e.clipboardData || window.clipboardData).getData("text"), nums = (txt.match(/\d+(?:[.,]\d+)?/g) || []).map(thickOf);
  if (nums.length < 2) return;                                    // одно число - обычная вставка в клетку
  e.preventDefault();
  nums.forEach((v, i) => { const k = +t.dataset.t + i; if (k < S.thick.length) S.thick[k] = v; });
  drawGrid();
});
$("b-grid").onclick = () => {
  loaded = false;
  const ng = Math.max(3, Math.min(120, Math.round(num($("p-ng").value, 18)))), nz = Math.max(1, Math.min(60, Math.round(num($("p-nz").value, 9))));
  readParams(); makeGrid(ng, nz); S.raw = null; S.defects = []; drawGrid();
};
function parseBlock(text) {
  return text.split(/\r?\n/).map((r) => r.trim()).filter((r) => r).map((r) => r.split(/[\t;]+|\s{2,}/).map((c) => num(c, NaN)));
}
function applyBlock(rows) {
  rows = rows.filter((r) => r.some((x) => isFinite(x)));
  if ($("paste-rows").value === "gens" && rows.length) rows = rows[0].map((_, i) => rows.map((r) => r[i]));      // строки таблицы - образующие: транспонируем
  if (!rows.length) throw new Error("В буфере нет чисел.");
  const w = Math.max(...rows.map((r) => r.length));
  if (rows.some((r) => r.length !== w)) throw new Error("Строки разной длины: скопируйте прямоугольный блок.");
  let ng = S.angles.length, nz = S.heights.length - 1;
  const hasZ = w === ng + 1;                                  // первый столбец — отметки по высоте
  const body = rows.map((r) => (hasZ ? r.slice(1) : r));
  const withZeroRow = body.length === nz + 1;
  if (!withZeroRow && body.length !== nz) { nz = body.length; }
  if (body[0].length !== ng) ng = body[0].length;
  if (ng !== S.angles.length || nz !== S.heights.length - 1) { readParams(); makeGrid(ng, nz); }
  const off = withZeroRow ? 0 : 1;
  body.forEach((r, j) => r.forEach((v, i) => { S.values[j + off][i] = isFinite(v) ? v : 0; }));
  if (hasZ && withZeroRow) rows.forEach((r, j) => { S.heights[j] = r[0]; });
  $("p-ng").value = ng; $("p-nz").value = nz;
}
$("b-paste").onclick = async () => {
  let txt = "";
  try { txt = await navigator.clipboard.readText(); } catch (e) { txt = window.prompt("Вставьте блок чисел из Excel (Ctrl+V):") || ""; }
  if (!txt.trim()) return;
  try { applyBlock(parseBlock(txt)); S.raw = null; loaded = true; drawGrid(); say("Таблица вставлена: " + S.angles.length + " образующих, " + (S.heights.length - 1) + " поясов."); showErr(""); } catch (e) { showErr(e.message); }
};
document.addEventListener("paste", (e) => {                   // Ctrl+V в сетку
  if (step !== 1 || !e.target.closest || !e.target.closest("#grid")) return;
  const txt = (e.clipboardData || window.clipboardData).getData("text");
  if (!/[\t\n]/.test(txt)) return;
  e.preventDefault();
  try { applyBlock(parseBlock(txt)); S.raw = null; loaded = true; drawGrid(); showErr(""); } catch (er) { showErr(er.message); }
});

/* ---------- загрузка файлов ---------- */
function loadProject(p) {
  S.raw = p;
  S.D = num(p.diameter); S.H = num(p.height);
  S.angles = (p.angles || []).map(v => num(v)); S.heights = (p.heights || []).map(v => num(v));
  S.values = (p.values || []).map((r) => r.map(v => num(v)));
  S.thick = (p.bands || []).map((b) => thickOf(b[1]));
  S.defects = (p.defects || []).map(d => {
    const result = { ...d };
    for (const key of ['anchor', 'height', 'width', 'span_height']) result[key] = num(d[key]);
    if ((d.mode || 'Дуга, м') === 'Дуга, м') result.anchor = result.anchor / (S.D / 2) * 180 / Math.PI;
    result.mode = 'Угол, град';
    result.x = (d.x || []).map(v => num(v)); result.y = (d.y || []).map(v => num(v));
    result.values = (d.values || []).map(row => row.map(v => num(v)));
    return result;
  });
  $("p-D").value = S.D; $("p-H").value = S.H; $("p-ng").value = S.angles.length; $("p-nz").value = S.heights.length - 1;
  const ex = p.export_selection;                              // что входит в модель — видимость на шаге 5
  if (ex) { $("v-nozzles").checked = ex.nozzles !== false; }
  const b = p.bottom; if (b) {
    $("s_bot_on").checked = b.enabled !== false;
    [["s_bot_outside", "outside_mm"], ["s_bot_width", "annular_width_mm"], ["s_bot_overlap", "overlap_mm"], ["s_bot_slope", "slope_denominator"], ["s_bot_plate_t", "plate_thickness_mm"], ["s_bot_ann_t", "annular_thickness_mm"]].forEach(([id, k]) => { if (b[k] !== undefined) $(id).value = b[k]; });
  }
  const r = p.roof; if (r) {
    $("s_roof_on").checked = r.enabled !== false;
    $("s_roof_shape").value = r.shape || "Сферическая";
    [["s_roof_sphere_r", "sphere_radius_m"], ["s_roof_cone_rise", "cone_rise_m"], ["s_roof_central_r", "central_radius_m"], ["s_roof_radial", "radial_count"], ["s_roof_first", "first_angle_deg"],
     ["s_roof_rings", "ring_count"], ["s_roof_deck_t", "deck_thickness_mm"], ["s_roof_band_w", "plate_width_mm"], ["s_roof_band_t", "plate_thickness_mm"], ["s_roof_band_drop", "plate_drop_mm"],
     ["s_roof_beam_drop", "beam_drop_mm"], ["s_roof_deck_inset", "deck_inset_mm"]].forEach(([id, k]) => { if (r[k] !== undefined) $(id).value = r[k]; });
  }
  const n = p.roof_nodes; if (n) {
    $("s_node_on").checked = n.enabled !== false;
    [["s_node_ring_h", "ring_height_mm"], ["s_node_ring_t", "ring_thickness_mm"], ["s_node_up_l", "upper_length_mm"], ["s_node_up_h", "upper_height_mm"], ["s_node_up_t", "upper_thickness_mm"],
     ["s_node_lo_l", "lower_length_mm"], ["s_node_lo_h", "lower_height_mm"], ["s_node_lo_t", "lower_thickness_mm"]].forEach(([id, k]) => { if (n[k] !== undefined) $(id).value = n[k]; });
  }
  const bs = p.beam_sections; if (bs) {
    [["s_beam_radial", "radial"], ["s_beam_central", "central_ring"], ["s_beam_rings", "hoop_1"], ["s_beam_edge", "channel"]].forEach(([id, k]) => { if (bs[k] && bs[k].name) $(id).value = bs[k].name; });
  }
  $("nz-rows").innerHTML = "";
  (p.nozzles || []).forEach((z) => addNozzle({ name: z.name, shape: z.shape, width: z.width_mm, height: z.height_mm, z: z.height_m, angle: z.anchor, t: z.thickness_mm, in: z.inside_mm, out: z.outside_mm }));
  if (p.wind_rings) { $("r-h").value = p.wind_rings.map((x) => x.h).join(" "); }
}
let loaded = false;
function say(msg, bad) { const e = $("src-msg"); e.textContent = msg; e.className = "srcmsg" + (bad ? " bad" : ""); }
function afterLoad(msg, stay) {
  loaded = true; readParams(); drawGrid(); showErr(""); say(msg); if (typeof refreshProfiles === "function") refreshProfiles();
  if (!stay) setTimeout(() => { if (step === 1) go(2); }, 900);             // всё остальное строится само: сразу показываем отклонения образующих
}
let lastFile = null;
async function handleFile(f, sheet) {
  if (!f) return;
  lastFile = f;
  const name = f.name.toLowerCase();
  try {
    if (name.endsWith(".json")) {
      const p = JSON.parse((await f.text()).replace(/^\uFEFF/, "")); if (!p.angles || !p.values) throw new Error("В файле нет замеров (angles / values).");
      loadProject(p); if (!titleTouched || !$("p-title").value.trim()) $("p-title").value = f.name.replace(/\.json$/i, "").replace(/^[0-9a-f]{8}-/, "");
      afterLoad("Проект загружен: " + S.angles.length + " образующих, " + (S.heights.length - 1) + " поясов, вмятин " + S.defects.length + ", патрубков " + $("nz-rows").children.length + ".");
    } else if (name.endsWith(".xlsx")) {
      say("Читаю файл…");
      const fd = new FormData(); fd.append("xlsx", f); fd.append("csrf", csrf); if (sheet) fd.append("sheet", sheet);
      const r = await fetch("/studio/xlsx", { method: "POST", body: fd, credentials: "same-origin" }); const d = await r.json();
      if (!r.ok) throw new Error(d.error || "ошибка");
      if (d.sheets) {                                                   // в файле несколько листов: берём «пустой» (для модели), остальные - в списке
        const pick = d.sheets.find((x) => /пуст/i.test(x)) || d.sheets[0];
        const sel = $("sheet-pick"); sel.innerHTML = d.sheets.map((x) => "<option" + (x === pick ? " selected" : "") + ">" + x + "</option>").join(""); sel.parentNode.hidden = false;
        return handleFile(f, pick);
      }
      if (!d.project) throw new Error("В файле не найдена таблица замеров.");
      const keepD = d.need_dims ? $("p-D").value : d.diameter, keepH = d.need_dims ? $("p-H").value : d.height;
      loadProject(d.project); S.raw = null; S.D = num(keepD); S.H = num(keepH); $("p-D").value = keepD; $("p-H").value = keepH;
      S.heights = S.heights.map((_, k) => +(S.H * k / (S.heights.length - 1)).toFixed(4));
      if (!titleTouched || !$("p-title").value.trim()) $("p-title").value = f.name.replace(/\.xlsx$/i, "").replace(/^[0-9a-f]{8}-/, "");
      if (d.need_thickness) S.thick = S.thick.map(() => null);
      afterLoad("Геодезия загружена: " + S.angles.length + " образующих, " + (S.heights.length - 1) + " поясов." + (d.need_dims ? " Проверьте диаметр, высоту и толщины поясов." : "") + (sheet ? " Лист «" + sheet + "» (можно выбрать другой ниже)." : ""), !!sheet || d.need_dims);
    } else throw new Error("Нужен файл .json (проект) или .xlsx (геодезия).");
  } catch (er) { say(er.message, true); showErr(er.message); }
}
$("f-any").onchange = (e) => { handleFile(e.target.files[0]); e.target.value = ""; };
const dz = $("drop");
["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
dz.addEventListener("drop", (e) => { handleFile(e.dataTransfer.files[0]); });
$("sheet-pick").onchange = (e) => { loaded = false; handleFile(lastFile, e.target.value); };
$("b-ideal").onclick = () => { loaded = true; say("Идеальный резервуар: все отклонения равны нулю."); };

/* ---------- шаг 2: профили образующих ---------- */
function drawProfiles() {
  $("profiles").style.setProperty("--profile-columns", Math.ceil(S.angles.length / Math.max(1, Math.ceil(S.angles.length / 9))));
  const box = $("profiles"); box.innerHTML = "";
  let mx = 1; S.values.forEach((r) => r.forEach((v) => { mx = Math.max(mx, Math.abs(v)); }));
  const nz = S.heights.length;
  S.angles.forEach((a, i) => {
    const wrap = document.createElement("div"); wrap.className = "prof";
    const c = document.createElement("canvas"); c.width = 300; c.height = 480; wrap.appendChild(c);
    const lab = document.createElement("div"); lab.textContent = "№" + (i + 1) + " · " + a + "°"; wrap.appendChild(lab); box.appendChild(wrap);
    const g = c.getContext("2d"), X = (v) => 150 + v / mx * 120, Y = (z) => 456 - z / S.H * 428;
    g.strokeStyle = "#2a2e35"; g.beginPath(); g.moveTo(150, 16); g.lineTo(150, 464); g.stroke();
    g.strokeStyle = "#ffb71b"; g.lineWidth = 3; g.beginPath();
    for (let j = 0; j < nz; j++) { const x = X(S.values[j][i]), y = Y(S.heights[j]); j ? g.lineTo(x, y) : g.moveTo(x, y); }
    g.stroke(); g.fillStyle = "#ff6b6b";
    for (let j = 0; j < nz; j++) { g.beginPath(); g.arc(X(S.values[j][i]), Y(S.heights[j]), 4.2, 0, 6.3); g.fill(); }
  });
}

/* ---------- шаг 3: вмятины (измерения 9 x 11 относительно центра) ---------- */
let selDent = 0;
function lin(a, b, n) { return Array.from({ length: n }, (_, i) => +(n > 1 ? a + (b - a) * i / (n - 1) : 0).toFixed(5)); }
function newDent() {
  const n = S.defects.length + 1, w = 2.8, h = 3.1, nx = 9, ny = 11;
  return { name: "Вмятина " + n, mode: "Угол, град", anchor: 0, height: +(S.H / 2).toFixed(2), width: w, span_height: h, nx, ny, x: lin(-w / 2, w / 2, nx), y: lin(-h / 2, h / 2, ny), values: Array.from({ length: ny }, () => Array(nx).fill(0)) };
}
function dentExtent(d) { let mn = 0, mx = 1e-9; (d.values || []).forEach((r) => r.forEach((v) => { mn = Math.min(mn, v); mx = Math.max(mx, Math.abs(v)); })); return [mn, mx]; }
function drawDentMap(d) {
  const c = $("d-map"), g = c.getContext("2d"), ny = d.values.length, nx = d.values[0].length, [mn, mx] = dentExtent(d);
  g.clearRect(0, 0, c.width, c.height);
  const W = c.width, Hh = c.height, f = (x, y) => {                       // билинейно по сетке измерений
    const fx = x * (nx - 1), fy = y * (ny - 1), i = Math.min(nx - 2, Math.floor(fx)), j = Math.min(ny - 2, Math.floor(fy)), tx = fx - i, ty = fy - j;
    if (nx < 2 || ny < 2) return 0;
    return (d.values[j][i] * (1 - tx) + d.values[j][i + 1] * tx) * (1 - ty) + (d.values[j + 1][i] * (1 - tx) + d.values[j + 1][i + 1] * tx) * ty;
  };
  const img = g.createImageData(W, Hh);
  for (let py = 0; py < Hh; py++) for (let px = 0; px < W; px++) { const v = Math.abs(f(px / (W - 1), 1 - py / (Hh - 1))) / mx, col = jet(v), k = 4 * (py * W + px); img.data[k] = col[0] * 255; img.data[k + 1] = col[1] * 255; img.data[k + 2] = col[2] * 255; img.data[k + 3] = 255; }
  g.putImageData(img, 0, 0);
  g.fillStyle = "rgba(255,255,255,.9)";                                   // точки измерений
  for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) { g.beginPath(); g.arc(i / (nx - 1) * (W - 1), (1 - j / (ny - 1)) * (Hh - 1), 3.6, 0, 6.3); g.fill(); }
  $("d-max").textContent = mx.toFixed(1) + " мм";
}
function r2(v) { const x = Number(v); return isFinite(x) ? String(Math.round(x * 100) / 100) : v; }
function r4(v) { const x = Number(v); return isFinite(x) ? String(Math.round(x * 10000) / 10000) : v; }
function drawDentGrid(d) {
  const ny = d.y.length, nx = d.x.length;
  let h = "<tr><th>Z, м \\ x, м</th>" + d.x.map((x, i) => "<th>" + (i + 1) + "<br><span>" + r4(x) + "</span></th>").join("") + "</tr>";
  for (let j = 0; j < ny; j++) { h += "<tr><th>" + r4(d.y[j]) + "</th>"; for (let i = 0; i < nx; i++) h += "<td><input data-j=\"" + j + "\" data-i=\"" + i + "\" value=\"" + r2(d.values[j][i]) + "\"></td>"; h += "</tr>"; }
  $("d-grid").innerHTML = h;
}
function drawDents() {
  const tabs = $("dent-tabs"); tabs.innerHTML = "";
  S.defects.forEach((d, k) => { const b = document.createElement("button"); b.type = "button"; b.className = "dtab" + (k === selDent ? " on" : ""); b.textContent = d.name || "Вмятина " + (k + 1); b.onclick = () => { selDent = k; drawDents(); }; tabs.appendChild(b); });
  const add = document.createElement("button"); add.type = "button"; add.className = "dtab add"; add.textContent = "+ Вмятина"; add.onclick = () => { S.defects.push(newDent()); selDent = S.defects.length - 1; drawDents(); }; tabs.appendChild(add);
  const has = S.defects.length > 0; $("dent-empty").hidden = has; $("dent-edit").hidden = !has;
  if (!has) return;
  selDent = Math.min(selDent, S.defects.length - 1); const d = S.defects[selDent];
  $("d-name").value = d.name || ""; $("d-ang").value = d.anchor; $("d-z").value = d.height; $("d-w").value = d.width; $("d-h").value = d.span_height; $("d-nx").value = d.x.length; $("d-ny").value = d.y.length;
  drawDentGrid(d); drawDentMap(d);
  const [mn] = dentExtent(d); $("d-info").textContent = d.x.length + " × " + d.y.length + " измерительных линий · точка P: φ = " + d.anchor + "°, Z = " + d.height + " м · макс. отклонение " + mn.toFixed(1) + " мм";
}
function dentParams() {
  const d = S.defects[selDent]; if (!d) return;
  d.name = $("d-name").value; d.anchor = num($("d-ang").value); d.height = num($("d-z").value);
  const w = Math.max(.1, num($("d-w").value, d.width)), h = Math.max(.1, num($("d-h").value, d.span_height)), nx = Math.max(2, Math.min(40, Math.round(num($("d-nx").value, d.x.length)))), ny = Math.max(2, Math.min(40, Math.round(num($("d-ny").value, d.y.length))));
  const old = d.values; d.width = w; d.span_height = h; d.nx = nx; d.ny = ny; d.x = lin(-w / 2, w / 2, nx); d.y = lin(-h / 2, h / 2, ny);
  d.values = Array.from({ length: ny }, (_, j) => Array.from({ length: nx }, (_, i) => (old[j] && old[j][i] !== undefined ? old[j][i] : 0)));
  drawDents();
}
["d-name", "d-ang", "d-z", "d-w", "d-h", "d-nx", "d-ny"].forEach((id) => { $(id).onchange = dentParams; });
$("d-grid").addEventListener("change", (e) => { const t = e.target, d = S.defects[selDent]; if (t.dataset.j === undefined) return; d.values[+t.dataset.j][+t.dataset.i] = num(t.value); drawDentMap(d); const [mn] = dentExtent(d); $("d-info").textContent = d.x.length + " × " + d.y.length + " измерительных линий · точка P: φ = " + d.anchor + "°, Z = " + d.height + " м · макс. отклонение " + mn.toFixed(1) + " мм"; });
$("d-del").onclick = () => { S.defects.splice(selDent, 1); selDent = 0; drawDents(); };
$("d-bell").onclick = () => { const d = S.defects[selDent]; if (!d) return; const depth = num($("d-depth").value, -30), w = d.width, h = d.span_height;
  d.values = d.y.map((yy) => d.x.map((xx) => +(depth * Math.exp(-((xx / (w / 2.6)) ** 2 + (yy / (h / 2.6)) ** 2))).toFixed(2))); drawDents(); };
$("d-paste").onclick = async () => {
  const d = S.defects[selDent]; if (!d) return; let txt = "";
  try { txt = await navigator.clipboard.readText(); } catch (e) { txt = window.prompt("Вставьте блок измерений из Excel (Ctrl+V):") || ""; }
  if (!txt.trim()) return;
  try {
    const rows = parseBlock(txt).filter((r) => r.some((x) => isFinite(x))); if (!rows.length) throw new Error("В буфере нет чисел.");
    const w = Math.max(...rows.map((r) => r.length)); if (rows.some((r) => r.length !== w)) throw new Error("Строки разной длины: скопируйте прямоугольный блок.");
    $("d-nx").value = w; $("d-ny").value = rows.length; dentParams();
    S.defects[selDent].values = rows.map((r) => r.map((v) => (isFinite(v) ? v : 0))); drawDents(); showErr("");
  } catch (er) { showErr(er.message); }
};

/* ---------- 3D ---------- */
const views = {};
function makeView(id, target, cam) {
  if (views[id]) return views[id];
  const canvas = $(id); canvas.dataset.modelQuality = modelQuality().compact ? "compact" : "full";
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true }); renderer.setPixelRatio(modelQuality().pixelRatio);
  const scene = new THREE.Scene(); scene.background = new THREE.Color(0x0b0d10);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 2000); camera.up.set(0, 0, 1);
  const controls = new OrbitControls(camera, canvas); controls.enableDamping = true;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x333344, 1.1)); const sun = new THREE.DirectionalLight(0xffffff, 1.0); sun.position.set(1, -1, 2); scene.add(sun);
  const interaction = modelControls(controls, canvas, camera);
  const v = { interaction, id, canvas, renderer, scene, camera, controls, group: new THREE.Group(), home: null };
  scene.add(v.group);
  v.inspection = modelInspector({THREE,renderer,scene,camera,canvas,scope:canvas.parentElement,R:S.D/2,H:S.H,objects:()=>[v.group],describe:(hit,angle)=>hit.object.userData.presentation==='measurements' ? `Исходный замер: образующая ${hit.index%S.angles.length+1} · Z = ${S.heights[Math.floor(hit.index/S.angles.length)].toFixed(3)} м · Δr = ${S.values[Math.floor(hit.index/S.angles.length)][hit.index%S.angles.length].toFixed(1)} мм` : `φ = ${angle.toFixed(1)}° · Z = ${hit.point.z.toFixed(3)} м`+(id==='cv-wall'||id==='cv-rings' ? ` · Δr ≈ ${fieldFn()(angle,hit.point.z).toFixed(1)} мм (интерполяция)` : ' · конструктивная поверхность')});
  v.setHome = (t, c) => {
    v.inspection?.setBounds(S.D/2,S.H);
    const r=Math.hypot(...c.map((x,i)=>x-t[i]));controls.minDistance=r*.15;controls.maxDistance=r*5;v.home={t,c};
    const dimensions=JSON.stringify([S.D,S.H]);
    if(v.dimensions!==dimensions){v.dimensions=dimensions;camera.position.set(...c);controls.target.set(...t);controls.update();}
  };
  v.setHome(target, cam);
  v.clear = () => { while (v.group.children.length) { const o = v.group.children[0]; v.group.remove(o); o.traverse && o.traverse((m) => { if (m.geometry) m.geometry.dispose(); if (m.material) m.material.dispose(); }); } };
  views[id] = v; return v;
}
function loop() {
  requestAnimationFrame(loop);
  for (const k in views) {
    const v = views[k]; if (!v.canvas.offsetParent) continue;
    const w = v.canvas.clientWidth, h = v.canvas.clientHeight;
    if (v.canvas.width !== Math.round(w * v.renderer.getPixelRatio()) || v.canvas.height !== Math.round(h * v.renderer.getPixelRatio())) { v.renderer.setSize(w, h, false); v.camera.aspect = w / h; v.camera.updateProjectionMatrix(); }
    if (v.interaction.update()) v.renderer.render(v.scene, v.camera);
  }
}
loop();

function catmull(p0, p1, p2, p3, t) { return 0.5 * ((2 * p1) + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t * t + (-p0 + 3 * p1 - 3 * p2 + p3) * t * t * t); }
function fieldFn() {                                          // δr(θ, z), мм: бикубическая интерполяция сетки + вмятины
  const ng = S.angles.length, nz = S.heights.length, vals = S.values, hs = S.heights, an = S.angles;
  const D = S.D;
  function atTheta(row, th) {                                  // периодически по углу
    let a = ((th % 360) + 360) % 360, i = 0;
    for (let k = 0; k < ng; k++) if (an[k] <= a) i = k;
    const a0 = an[i], a1 = i + 1 < ng ? an[i + 1] : an[0] + 360, t = a1 > a0 ? (a - a0) / (a1 - a0) : 0;
    const g = (k) => row[((k % ng) + ng) % ng];
    return catmull(g(i - 1), g(i), g(i + 1), g(i + 2), t);
  }
  return (th, z) => {
    let j = 0; for (let k = 0; k < nz; k++) if (hs[k] <= z) j = k; j = Math.min(j, nz - 2);
    const z0 = hs[j], z1 = hs[j + 1], t = z1 > z0 ? (z - z0) / (z1 - z0) : 0;
    const r = (k) => atTheta(vals[Math.max(0, Math.min(nz - 1, k))], th);
    let v = catmull(r(j - 1), r(j), r(j + 1), r(j + 2), Math.min(1, Math.max(0, t)));
    for (const d of S.defects) {                               // локальные вмятины поверх основных замеров
      let dth = ((th - d.anchor + 540) % 360) - 180, x = dth * Math.PI / 180 * D / 2, y = z - d.height;
      if (Math.abs(x) > d.width / 2 || Math.abs(y) > d.span_height / 2 || !d.values) continue;
      const nx = d.x.length, ny = d.y.length, fx = (x - d.x[0]) / (d.x[nx - 1] - d.x[0]) * (nx - 1), fy = (y - d.y[0]) / (d.y[ny - 1] - d.y[0]) * (ny - 1);
      const i0 = Math.max(0, Math.min(nx - 2, Math.floor(fx))), j0 = Math.max(0, Math.min(ny - 2, Math.floor(fy))), tx = fx - i0, ty = fy - j0;
      const dv = (d.values[j0][i0] * (1 - tx) + d.values[j0][i0 + 1] * tx) * (1 - ty) + (d.values[j0 + 1][i0] * (1 - tx) + d.values[j0 + 1][i0 + 1] * tx) * ty;
      v += dv;
    }
    return v;
  };
}
const wallFieldCache = new Map();
function buildWall(view, amp, rings) {
  view.clear();
  const R = S.D / 2, H = S.H, NT = modelQuality().wallTheta, NZ = modelQuality().wallZ, f = fieldFn();
  const key=JSON.stringify([S.D,S.H,S.angles,S.heights,S.values,S.defects,NT,NZ]);
  let cached=wallFieldCache.get(key);
  if(!cached){const values=[];let max=1e-9;for(let j=0;j<=NZ;j++)for(let i=0;i<=NT;i++){const v=f(360*(i%NT)/NT,H*j/NZ);values.push(v);max=Math.max(max,Math.abs(v));}cached={values,max};wallFieldCache.set(key,cached);if(wallFieldCache.size>2)wallFieldCache.delete(wallFieldCache.keys().next().value);}
  const pos = [], col = [], idx = [], vals=cached.values, mxAbs=cached.max;
  let q = 0;
  for (let j = 0; j <= NZ; j++) for (let i = 0; i <= NT; i++) {
    const th = 2 * Math.PI * (i % NT) / NT, v = vals[q++], r = R + amp * v / 1000, c = jet(Math.abs(v) / mxAbs);
    pos.push(r * Math.cos(th), r * Math.sin(th), H * j / NZ); col.push(c[0], c[1], c[2]);
  }
  for (let j = 0; j < NZ; j++) for (let i = 0; i < NT; i++) { const a = j * (NT + 1) + i, b = a + 1, c = a + NT + 1, d = c + 1; idx.push(a, b, c, b, d, c); }
  const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(col, 3)); g.setIndex(idx); g.computeVertexNormals();
  const surface=new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, side: THREE.DoubleSide, roughness: .7, metalness: .05 }));surface.userData.presentation='surface';view.group.add(surface);
  if(view.id==='cv-wall'){
    const measured=[];
    S.heights.forEach((z,j)=>S.angles.forEach((a,i)=>{const t=a*Math.PI/180,r=R+S.values[j][i]*amp/1000;measured.push(r*Math.cos(t),r*Math.sin(t),z);}));
    const pts=new THREE.Points(new THREE.BufferGeometry().setAttribute('position',new THREE.Float32BufferAttribute(measured,3)),new THREE.PointsMaterial({color:0xffc5d0,size:7,sizeAttenuation:false,depthTest:false}));pts.userData.presentation='measurements';view.group.add(pts);
    if(!view.comparison){
      const bar=document.createElement('div');bar.className='comparison-tools';bar.innerHTML='<label>Сравнение <select><option value="surface">Восстановленная поверхность</option><option value="measurements">Исходные замеры</option><option value="overlay">Поверхность и замеры</option></select></label><p>Точки — исходные замеры, поверхность — восстановление по замерам и локальным вмятинам.</p>';view.canvas.parentElement.append(bar);
      view.comparison=bar.querySelector('select');view.comparison.onchange=()=>{view.interaction.stop();view.group.children.forEach(o=>{o.visible=view.comparison.value==='overlay'||o.userData.presentation===view.comparison.value;});};
    }
    view.group.children.forEach(o=>{o.visible=view.comparison.value==='overlay'||o.userData.presentation===view.comparison.value;});
  }
  view.setHome([0, 0, H / 2], [R * 2.4, -R * 2.6, H * 0.95 + R * 0.7]);
  return mxAbs;
}
function showWall() {
  const v = makeView("cv-wall", [0, 0, S.H / 2], [S.D * 1.2, -S.D * 1.3, S.H + S.D * .35]), amp = num($("amp").value, 10);
  const mx = buildWall(v, amp); $("lg-max").textContent = mx.toFixed(0) + " мм"; $("amp-v").textContent = amp; $("amp-l").textContent = amp;
}
$("amp").oninput = showWall;
$("v-reset").onclick = () => { const v = views["cv-wall"]; if (v && v.home) { v.camera.position.set(...v.home.c); v.controls.target.set(...v.home.t); } };

/* ---------- шаг 5: конструкция ---------- */
function addNozzle(r) {
  r = r || { name: "", shape: "Круглый", width: 426, height: 426, z: 1.1, angle: 0, t: 11, in: 200, out: 500 };
  const d = document.createElement("div"); d.className = "nzrow";
  const f = (k, label, val) => "<label>" + label + "<input data-k=\"" + k + "\" value=\"" + (val === undefined || val === null ? "" : val) + "\"></label>";
  d.innerHTML = "<div class=\"nzhead\"><input data-k=\"name\" placeholder=\"Название патрубка\" value=\"" + (r.name || "") + "\"><button type=\"button\" class=\"x\" title=\"Удалить патрубок\">×</button></div><div class=\"nzgrid\">" +
    "<label>Сечение<select data-k=\"shape\"><option" + (r.shape === "Овальный" ? "" : " selected") + ">Круглый</option><option" + (r.shape === "Овальный" ? " selected" : "") + ">Овальный</option></select></label>" +
    f("width", "Ø / ширина, мм", r.width) + f("height", "Высота овала, мм", r.height) + f("z", "Высота центра, м", r.z) + f("angle", "Угол, °", r.angle) + f("t", "Толщина, мм", r.t) + f("in", "Внутрь, мм", r.in) + f("out", "Наружу, мм", r.out) + "</div>";
  $("nz-rows").appendChild(d);
}
$("nz-add").onclick = () => { addNozzle(); showStruct(); };
$("nz-rows").addEventListener("click", (e) => { if (e.target.classList.contains("x")) { e.target.parentNode.remove(); showStruct(); } });
function nozzles() { return [...$("nz-rows").children].map((d) => { const o = {}; d.querySelectorAll("[data-k]").forEach((i) => { o[i.dataset.k] = i.value; }); return o; }); }
function structFields() {
  const f = {};
  document.querySelectorAll(".st-step[data-step='5'] input[id^='s_'], .st-step[data-step='5'] select[id^='s_']").forEach((el) => {
    if (!el.id || !el.id.startsWith("s_")) return;
    if (el.type === "checkbox") { if (el.checked) f[el.id] = "1"; } else f[el.id] = el.value;
  });
  const nz = nozzles(), keys = { s_nz_name: "name", s_nz_shape: "shape", s_nz_width: "width", s_nz_height: "height", s_nz_z: "z", s_nz_angle: "angle", s_nz_t: "t", s_nz_in: "in", s_nz_out: "out" };
  for (const k in keys) f[k] = nz.map((n) => n[keys[k]]);
  return f;
}
function showStruct() {
  if(!THREE || step!==5)return;
  readParams();
  const R = S.D / 2, H = S.H, v = makeView("cv-struct", [0, 0, H / 2], [R * 2.6, -R * 2.8, H + R * 1.1]); v.clear();
  const f = structFields(), G = v.group;
  const wall = new THREE.Mesh(new THREE.CylinderGeometry(R, R, H, modelQuality().radial, 1, true).rotateX(Math.PI / 2).translate(0, 0, H / 2), new THREE.MeshStandardMaterial({ color: 0x4f86c6, side: THREE.DoubleSide, transparent: true, opacity: .72 })); wall.userData.k = "wall"; G.add(wall);
  const gb = new THREE.Group(); gb.userData.k = "bottom";
  if (f.s_bot_on) {
    const out = num(f.s_bot_outside, 200) / 1000, disc = new THREE.Mesh(new THREE.CircleGeometry(R - 0.1, 96), new THREE.MeshStandardMaterial({ color: 0x7c8a6a, side: THREE.DoubleSide })), ann = new THREE.Mesh(new THREE.RingGeometry(R - num(f.s_bot_width, 1500) / 1000 + out, R + out, 96), new THREE.MeshStandardMaterial({ color: 0x9aa0a6, side: THREE.DoubleSide }));
    ann.position.z = -0.01; gb.add(disc, ann);
  }
  G.add(gb);
  const gr = new THREE.Group(); gr.userData.k = "roof";
  if (f.s_roof_on) {
    const cone = f.s_roof_shape === "Коническая", SR = num(f.s_roof_sphere_r, 50), rise = cone ? num(f.s_roof_cone_rise, 2) : SR - Math.sqrt(Math.max(SR * SR - R * R, 0)), cr = num(f.s_roof_central_r, 1.3);
    const zr = (r) => H + (cone ? rise * (1 - r / R) : (Math.sqrt(Math.max(SR * SR - r * r, 0)) - Math.sqrt(Math.max(SR * SR - R * R, 0))));
    const pts = []; for (let k = 0; k <= 24; k++) { const r = R * k / 24; pts.push(new THREE.Vector2(r, zr(r))); }
    const lp = pts.map((p) => new THREE.Vector3(p.x, 0, p.y)); void lp;
    const geo = new THREE.LatheGeometry(pts, 96); geo.rotateX(Math.PI / 2);
    gr.add(new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: 0xc9a14a, side: THREE.DoubleSide, transparent: true, opacity: .55 })));
    const nr = Math.round(num(f.s_roof_radial, 24)), a0 = num(f.s_roof_first, 0) * Math.PI / 180, lm = new THREE.LineBasicMaterial({ color: 0xffd36e });
    for (let k = 0; k < nr; k++) { const a = a0 + 2 * Math.PI * k / nr, p = []; for (let s = 0; s <= 16; s++) { const r = cr + (R - cr) * s / 16; p.push(new THREE.Vector3(r * Math.cos(a), r * Math.sin(a), zr(r) + .02)); } gr.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(p), lm)); }
    const nrg = Math.round(num(f.s_roof_rings, 10));
    for (let k = 0; k <= nrg + 1; k++) { const r = cr + (R - cr) * k / (nrg + 1), p = []; for (let s = 0; s <= 96; s++) { const a = 2 * Math.PI * s / 96; p.push(new THREE.Vector3(r * Math.cos(a), r * Math.sin(a), zr(r) + .02)); } gr.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(p), lm)); }
  }
  G.add(gr);
  const gn = new THREE.Group(); gn.userData.k = "nozzles";
  nozzles().forEach((n) => {
    const w = num(n.width, 400) / 1000, len = (num(n.in, 0) + num(n.out, 500)) / 1000 + .1, a = num(n.angle) * Math.PI / 180;
    const c = new THREE.Mesh(new THREE.CylinderGeometry(w / 2, w / 2, len, 24), new THREE.MeshStandardMaterial({ color: 0xffb71b }));
    c.rotation.set(0, 0, 0); c.rotateZ(a + Math.PI / 2); c.position.set((R + (num(n.out, 500) - num(n.in, 0)) / 2000) * Math.cos(a), (R + (num(n.out, 500) - num(n.in, 0)) / 2000) * Math.sin(a), num(n.z));
    gn.add(c);
  });
  G.add(gn); applyVis();
}
function applyVis() { const v = views["cv-struct"]; if (!v) return; const map = { wall: "v-wall", roof: "v-roof", bottom: "v-bottom", nozzles: "v-nozzles" }; v.group.children.forEach((o) => { if (o.userData.k) o.visible = $(map[o.userData.k]).checked; }); }
["v-wall", "v-roof", "v-bottom", "v-nozzles"].forEach((id) => { $(id).onchange = applyVis; });
document.querySelector(".st-step[data-step='5']").addEventListener("change", (e) => { if (e.target.id !== undefined && !e.target.id.startsWith("v-")) showStruct(); });

/* ---------- сечения балок: каталог профилей ---------- */
const BEAM_IDS = ["s_beam_radial", "s_beam_central", "s_beam_rings", "s_beam_edge"];
function fmtN(v) { return String(Math.round(v * 100) / 100).replace(".", ","); }
async function profInfo(id) {
  const el = $(id), out = $("pi_" + id); if (!el || !out) return;
  const label = el.value.trim(); out.className = "prof-info";
  if (!label) { out.textContent = "Выберите профиль из списка или задайте габариты"; out.classList.add("bad"); return; }
  const own = S.raw && S.raw.beam_sections ? Object.values(S.raw.beam_sections).find((x) => x && (x.name === label || x.label === label)) : null;
  if (own) { const c = own.computed || own.reference || {}; out.textContent = "из файла проекта: A = " + fmtN(c.area_cm2) + " см², Ix = " + fmtN(c.Ix_cm4) + " см⁴, Iy = " + fmtN(c.Iy_cm4) + " см⁴"; return; }
  try {
    const r = await fetch("/studio/profile?label=" + encodeURIComponent(label), { credentials: "same-origin" }), d = await r.json();
    if (el.value.trim() !== label) return;
    if (!r.ok) { out.textContent = d.error || "Профиль не распознан"; out.classList.add("bad"); return; }
    out.textContent = d.name + ": A = " + fmtN(d.area_cm2) + " см², Ix = " + fmtN(d.Ix_cm4) + " см⁴, Iy = " + fmtN(d.Iy_cm4) + " см⁴ · " + d.source;
  } catch (e) { out.textContent = ""; }
}
BEAM_IDS.forEach((id) => { const el = $(id); if (el) { el.addEventListener("change", () => profInfo(id)); el.addEventListener("input", () => { clearTimeout(el._t); el._t = setTimeout(() => profInfo(id), 450); }); } });
fetch("/studio/profiles.json", { credentials: "same-origin" }).then((r) => r.json()).then((d) => { $("prof-list").innerHTML = (d.names || []).map((n) => "<option value=\"" + n + "\">").join(""); }).catch(() => {});
function refreshProfiles() { BEAM_IDS.forEach(profInfo); }

/* ---------- шаг 6: ветровые кольца ---------- */
function ringHeights() { return $("r-h").value.split(/[\s;,]+/).map((x) => num(x, NaN)).filter((x) => isFinite(x) && x > 0 && x < S.H); }
function showRings() {
  const v = makeView("cv-rings", [0, 0, S.H / 2], [S.D * 1.2, -S.D * 1.3, S.H + S.D * .35]); buildWall(v, 1);
  const R = S.D / 2, f = fieldFn();
  ringHeights().forEach((z) => {
    const p = []; for (let s = 0; s <= 160; s++) { const th = 360 * s / 160, r = R + f(th, z) / 1000 + 0.05, a = th * Math.PI / 180; p.push(new THREE.Vector3(r * Math.cos(a), r * Math.sin(a), z)); }
    v.group.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(p), new THREE.LineBasicMaterial({ color: 0xffffff })));
  });
}
$("r-h").oninput = showRings;

/* ---------- шаг 7: STEP ---------- */
function showStepSummary() {
  const nz = S.heights.length - 1, f = structFields();
  $("step-sum").innerHTML = "<table><tr><td>Стенка</td><td>Ø" + S.D + " × " + S.H + " м, " + nz + " поясов, " + S.angles.length + " образующих</td></tr><tr><td>Вмятины</td><td>" + S.defects.length + "</td></tr>" +
    "<tr><td>Днище и окрайка</td><td>" + (f.s_bot_on ? "да" : "нет") + "</td></tr><tr><td>Крыша</td><td>" + (f.s_roof_on ? "да" : "нет") + "</td></tr><tr><td>Патрубки</td><td>" + nozzles().length + "</td></tr><tr><td>Ветровые кольца</td><td>" + ringHeights().length + "</td></tr></table>";
}
$("b-step").onclick = async () => {
  const b = $("b-step"); b.disabled = true; $("step-files").innerHTML = ""; $("step-msg").textContent = "Строю геометрию… обычно 20–60 секунд"; showErr("");
  try {
    const r = await fetch("/studio/step", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf, project: buildProject(), structure: structFields() }) });
    if (r.status === 401) throw new Error("Для построения STEP войдите или зарегистрируйтесь (бесплатно): /register или /login.");
    const d = await r.json(); if (!r.ok) throw new Error(d.error || "ошибка");
    for (let k = 0; k < 400; k++) {
      await new Promise((ok) => setTimeout(ok, 2000));
      const q = await (await fetch("/studio/step/" + d.token, { credentials: "same-origin" })).json();
      if (q.state === "error") throw new Error(q.error);
      if (q.state === "done") {
        $("step-msg").textContent = "Готово.";
        $("step-files").innerHTML = q.files.map((f) => "<div class=\"stfile\"><span><b>" + f.name + "</b> <small class=\"muted\">" + f.mb + " МБ</small></span><a class=\"btn light\" href=\"/studio/step/" + d.token + "/file/" + encodeURIComponent(f.name) + "\">Скачать</a></div>").join("");
        b.disabled = false; return;
      }
    }
    throw new Error("Слишком долго. Попробуйте ещё раз.");
  } catch (e) { b.disabled = false; $("step-msg").textContent = ""; showErr(e.message); }
};

/* ---------- шаг 8: нагрузки и сборка ---------- */
function loadFields() {
  const l = { l_on: "1" };
  document.querySelectorAll(".st-step[data-step='8'] [id^='l_']").forEach((e) => { l[e.id] = e.value; });
  return l;
}
function buildProject() {
  readParams();
  const nz = S.heights.length - 1;
  const p = Object.assign({}, S.raw || {}, {
    version: S.raw ? S.raw.version : "1.0", diameter: String(S.D), height: String(S.H), angles: S.angles, heights: S.heights,
    values: S.values.map((r) => r.map((v) => String(v))),
    bands: Array.from({ length: nz }, (_, k) => [String(+(S.heights[k + 1] - S.heights[k]).toFixed(6)), String(thickOf(S.thick[k]) === null ? "" : S.thick[k])]),
    defects: S.defects, contour_threshold: S.raw ? S.raw.contour_threshold : "0.1", wall_includes_defects: S.raw ? S.raw.wall_includes_defects : !S.defects.length
  });
  const rg = ringHeights(); if (rg.length) p.wind_rings = rg.map((h) => ({ h, flange: $("r-fl").value })); else delete p.wind_rings;
  if (p.roof) {                                                // правки на шаге 5 переносим в файл проекта (каркас)
    const f = structFields(); p.roof = Object.assign({}, p.roof, { radial_count: Math.round(num(f.s_roof_radial, p.roof.radial_count)), ring_count: Math.round(num(f.s_roof_rings, p.roof.ring_count)),
      central_radius_m: String(f.s_roof_central_r), first_angle_deg: num(f.s_roof_first), enabled: !!f.s_roof_on });
  }
  return p;
}
function showSummary() {
  const nz = S.heights.length - 1, f = structFields();
  let mx = 0; S.values.forEach((r) => r.forEach((v) => { mx = Math.max(mx, Math.abs(v)); }));
  $("summary").innerHTML = "<table><tr><td>Резервуар</td><td>" + S.title + ": Ø" + S.D + " × " + S.H + " м, " + nz + " поясов</td></tr><tr><td>Замеры</td><td>" + S.angles.length + " образующих, макс. отклонение " + mx.toFixed(1) + " мм, вмятин: " + S.defects.length + "</td></tr>" +
    "<tr><td>Конструкция</td><td>патрубков " + nozzles().length + "; днище " + (f.s_bot_on ? "да" : "нет") + "; крыша " + (f.s_roof_on ? "да" : "нет") + "; ветровых колец " + ringHeights().length + "</td></tr></table>";
}
$("b-create").onclick = async () => {
  const b = $("b-create"); b.disabled = true; $("create-msg").textContent = "Строю модель…"; showErr("");
  try {
    const r = await fetch("/studio/create", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ csrf, title: S.title, project: buildProject(), structure: structFields(), loads: {}, from_gid: (editId && /^\d+$/.test(editId)) ? Number(editId) : null }) });
    if (r.status === 401) throw new Error("Чтобы сохранить модель и перейти к нагрузкам, зарегистрируйтесь (бесплатно) или войдите: /register или /login.");
    const d = await r.json(); if (!r.ok) throw new Error(d.error || "ошибка");
    location.href = d.url;
  } catch (e) { b.disabled = false; $("create-msg").textContent = ""; showErr(e.message); }
};

/* ---------- навигация ---------- */
function validate1() {
  readParams();
  if (S.angles.length < 3) throw new Error("Нужно минимум 3 образующие. Нажмите «Создать сетку» или загрузите данные.");
  if (!(S.D > 0 && S.H > 0)) throw new Error("Укажите диаметр и высоту.");
  const bad = S.thick.map((t, k) => thickOf(t) === null ? k + 1 : 0).filter((k) => k);
  if (bad.length) { drawGrid(); throw new Error("Введите толщину каждого пояса, мм (колонка «t, мм» справа в таблице): не заполнены пояса " + bad.join(", ") + ". Толщины берутся из паспорта резервуара или толщинометрии — от них зависят напряжения в отчёте."); }
  if (countFilled() === 0 && !loaded) throw new Error("Замеры не заданы. Перетащите файл (проект .json или геодезию .xlsx), вставьте таблицу из Excel или нажмите «Идеальный резервуар».");
}
async function go(n) {
  if (n > step && step === 1) { try { validate1(); } catch (e) { showErr(e.message); return; } }
  showErr(""); step = Math.max(1, Math.min(STEPS, n));
  document.querySelectorAll(".st-step").forEach((s) => { s.hidden = +s.dataset.step !== step; });
  $("b-prev").style.visibility = step === 1 ? "hidden" : "visible"; $("b-next").style.display = step === STEPS ? "none" : "";
  $("dots").innerHTML = Array.from({ length: STEPS }, (_, i) => "<i class=\"" + (i + 1 === step ? "on" : i + 1 < step ? "done" : "") + "\"></i>").join("");
  const stage = step === 1 ? 1 : step <= 4 ? 2 : step <= 6 ? 3 : 4;
  document.querySelectorAll(".st-stages span").forEach((s) => s.classList.toggle("on", +s.dataset.st === stage));
  if (step === 2) drawProfiles(); if (step === 3) drawDents(); if (step >= 4 && step <= 6) {
    const requested = step;
    try { await ensure3D(); if(step!==requested)return; if(step===4)showWall();if(step===5)showStruct();if(step===6)showRings(); }
    catch(error){showErr('3D не загрузилось: '+error.message);}
  } if (step === 7) showStepSummary();
  window.scrollTo({ top: 0, behavior: "smooth" });
}
$("b-next").onclick = () => go(step + 1); $("b-prev").onclick = () => go(step - 1);
$("p-title").oninput = () => { titleTouched = true; }; $("p-title").onchange = readParams; $("p-D").onchange = readParams;
$("p-H").onchange = () => {                                    // меняем высоту: отметки пропорционально
  const old = S.H; readParams();
  if (old > 0 && S.H > 0 && S.H !== old) { S.heights = S.heights.map((z) => +(z * S.H / old).toFixed(4)); drawGrid(); }
};
makeGrid(18, 9); drawGrid(); readParams(); go(1);

/* ---------- «Изменить геометрию»: возвращаем замеры и конструкцию сохранённой генерации в студию ---------- */
function applyStructure(st) {
  const bt = st.bottom, rf = st.roof;
  $("s_bot_on").checked = !!bt; $("s_roof_on").checked = !!rf; $("s_node_on").checked = !!st.roof_nodes;
  loadProject(Object.assign({}, S.raw, { bottom: bt || undefined, roof: rf || undefined, roof_nodes: st.roof_nodes || undefined, beam_sections: undefined }));
  const lab = {}; (st.beam_sections || []).forEach((g) => { lab[g.group] = g.section; });
  [["s_beam_radial", "Радиальные балки"], ["s_beam_central", "Центральное кольцо"], ["s_beam_rings", "Кольцевые балки"], ["s_beam_edge", "Периферийный швеллер"]].forEach(([id, g]) => { if (lab[g]) $(id).value = lab[g]; });
  $("nz-rows").innerHTML = "";
  (st.nozzles || []).forEach((z) => addNozzle({ name: z.name, shape: z.shape, width: z.width_mm, height: z.height_mm, z: z.height_m, angle: z.angle, t: z.thickness_mm, in: z.inside_mm, out: z.outside_mm }));
}
async function loadDemo() {
  try {
    say("Загружаю демо-проект РВС-10000…");
    const r = await fetch("/demo/project.json", { credentials: "same-origin" });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || "Не удалось загрузить демо-проект");
    loadProject(d.project);
    if (d.title) $("p-title").value = d.title;
    if (d.structure) {
      const keep = d.project.beam_sections;
      S.raw = Object.assign({}, S.raw, { beam_sections: keep });
      applyStructure(d.structure);
      S.raw = Object.assign({}, d.project);
    }
    loaded = true; titleTouched = true; readParams(); drawGrid(); refreshProfiles();
    say("Загружен демо-проект «" + (d.title || "РВС-10000") + "» (12 поясов, локальная вмятина, патрубки и крыша). Переходите по шагам «Далее →».");
  } catch (e) { say(e.message, true); showErr(e.message); }
}
const bDemo = $("b-demo");
if (bDemo) bDemo.onclick = loadDemo;

const qs = new URLSearchParams(location.search);
const editId = qs.get("edit");
if (editId && /^\d+$/.test(editId)) {
  fetch("/studio/edit/" + editId, { credentials: "same-origin" }).then((r) => r.json().then((d) => ({ ok: r.ok, d }))).then(({ ok, d }) => {
    if (!ok) throw new Error(d.error || "Не удалось загрузить генерацию");
    const raw = d.project, keep = raw.beam_sections;
    loadProject(raw); if (d.title) $("p-title").value = d.title;
    if (d.structure) { S.raw = Object.assign({}, S.raw, { beam_sections: keep }); applyStructure(d.structure); S.raw = Object.assign({}, raw); }
    loaded = true; readParams(); drawGrid(); refreshProfiles();
    say("Загружена генерация №" + editId + ": правьте данные и нажмите «Создать модель» на последнем шаге — будет создана новая генерация, прежняя останется без изменений.");
  }).catch((e) => { say(e.message, true); showErr(e.message); });
} else if (qs.get("demo") === "1") {
  loadDemo();
}
refreshProfiles();
