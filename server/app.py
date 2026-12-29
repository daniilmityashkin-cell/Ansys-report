"""Сайт: регистрация и вход, кабинет, замеры → проверка → оплата → геометрия, пакеты генераций."""
from __future__ import annotations
import contextlib
import datetime as dt
import io
import json
import os
import re
import threading
import time
import zipfile
from pathlib import Path

from fastapi import FastAPI, Form, Request, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import select, func, update

from .config import Settings
from .db import make_session_factory
from .models import User, Generation, Payment, InvoiceRequest, now
from .auth import (hash_password, verify_password, normalize_email, valid_email, csrf_token, csrf_ok, LoginLimiter,
                   canonical_email, is_disposable, make_reset_token, parse_reset_token, make_verify_token,
                   parse_verify_token, password_tag, tag_matches)
from .cleanup import cleanup_data_dir
from .mailer import Mailer
from .fingerprint import data_key
from .loadsinput import DEFAULTS, SNOW, WIND, TERRAINS, SEISMIC_POINTS, SEISMIC_SOILS, form_from_loads_input
from ansys_report.loads.rvs_loads import PONTOON_LABELS
from ansys_report import report_input as RI
from .structinput import DEFAULTS as SDEFAULTS, SHAPES, ROOF_SHAPES
from .payments import get_provider, settle
from .jobs import JobRunner
from . import crm

HERE = Path(__file__).parent
PUBLIC_FILE_EXT = {".docx", ".step", ".igs", ".csv", ".json", ".html", ".png", ".py", ".txt", ".bat", ".wbjn"}


def _write_json_atomic(path: Path, data: dict) -> None:
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def create_app(settings: Settings | None = None) -> FastAPI:
    st = settings or Settings()
    engine, Session = make_session_factory(st.db_url)
    app = FastAPI(title="ANSYS REPORT", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=st.secret_key, https_only=st.https_only, same_site="lax", max_age=14 * 86400)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["asset_v"] = max((HERE / "static" / name).stat().st_mtime_ns for name in ("style.css", "admin.css", "redsun.css", "motion.js", "model-controls.js", "loads3d.js", "viewer3d.js", "structure3d.js", "studio.js", "model-runtime.js", "model-loader.js", "model-inspector.js", "tank-particles.js", "industry-particles.js"))    # сброс кэша стилей при обновлении
    templates.env.filters["rub"] = lambda n: f"{int(n):,}".replace(",", "\u00a0")       # 12000 -> 12 000
    templates.env.globals["min_unit"] = min((p // n for n, p in st.packs.items()), default=0)    # самая низкая цена генерации в пакетах
    limiter = LoginLimiter()
    ip_limiter = LoginLimiter(limit=20, window=300.0)
    reset_limiter = LoginLimiter(limit=5, window=600.0)
    reset_ip_limiter = LoginLimiter(limit=10, window=600.0)
    verify_limiter = LoginLimiter(limit=3, window=600.0)
    mailer = Mailer(st)
    app.state.mailer, app.state.mail_outbox = mailer, mailer.outbox
    q_thread_lock = threading.Lock()

    @contextlib.contextmanager
    def _queue_lock():
        lock_path = st.data_dir / "worker_queue.lock"
        with q_thread_lock:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with open(lock_path, "a+b") as lf:
                if os.name == "nt":
                    import msvcrt
                    lf.seek(0)
                    lf.write(b"0")
                    lf.flush()
                    lf.seek(0)
                    msvcrt.locking(lf.fileno(), msvcrt.LK_LOCK, 1)
                    try:
                        yield
                    finally:
                        lf.seek(0)
                        msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _write_agent_status(gid: int, rec: dict, db=None) -> None:
        ad = gen_dir(gid) / "agent"
        ad.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(ad / "status.json", rec)
        stage = rec.get("stage") or None
        updated = rec.get("updated")
        if db is not None:
            db.execute(update(Generation).where(Generation.id == gid).values(agent_stage=stage, agent_updated=updated))
        else:
            with Session() as s:
                s.execute(update(Generation).where(Generation.id == gid).values(agent_stage=stage, agent_updated=updated))
                s.commit()

    def _refund_generation_credit(db, gid: int) -> bool:
        res = db.execute(
            update(Generation)
            .where(Generation.id == gid, Generation.charged.in_(("credit", "payment")))
            .values(charged="refunded")
        )
        if res.rowcount != 1:
            return False
        g = db.get(Generation, gid)
        if g:
            db.execute(
                update(User)
                .where(User.id == g.user_id)
                .values(credits=func.coalesce(User.credits, 0) + 1)
            )
            crm.log(db, "credit_refund", user_id=g.user_id, commit=False, generation=gid)
        return True

    SCTX = {"shapes": SHAPES, "roof_shapes": ROOF_SHAPES}

    def preview_ready(gid: int) -> bool:
        pv = gen_dir(gid) / "preview"
        if (pv / "ready").exists() or (pv / "viewer.json").exists():      # 3D-данные пишутся первыми: страница показывает их сразу, картинки догружаются сами
            return True
        u = pv / "prev_unfold.png"          # генерации, созданные до появления признака готовности
        return u.exists() and time.time() - u.stat().st_mtime > 120

    def gen_dir(gid: int) -> Path:
        return st.data_dir / "generations" / str(gid)

    def on_done(gid: int, result, error: str):
        with Session() as db:
            g = db.get(Generation, gid)
            if not g:
                return
            g.status, g.error = ("done", "") if not error else ("error", error)
            crm.log(db, "job_error" if error else "files_ready", user_id=g.user_id, commit=False, generation=gid, error=error[:200] if error else "")
            if not error and (gen_dir(gid) / "result" / "ansys_model").exists():     # отчёт считает наш расчётный сервер
                _write_agent_status(gid, {"stage": "queued", "message": "", "updated": time.time()}, db)
            if error:                                                  # ошибка расчёта: генерация возвращается в пакет
                _refund_generation_credit(db, gid)
            db.commit()
    runner = JobRunner(st.workers, st.inline_jobs, on_done)
    app.state.settings, app.state.Session, app.state.runner = st, Session, runner

    def start_job(db, g: Generation):
        g.status = "running"
        db.commit()
        runner.submit(g.id, gen_dir(g.id), g.title)

    # --- вспомогательное ---
    def client_ip(request: Request) -> str:
        if st.trust_proxy:                                         # за прокси (Caddy, nginx): реальный адрес в первом значении заголовка
            fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            if fwd:
                return fwd[:64]
        return (request.client.host if request.client else "")[:64]

    def is_unlimited(u: User) -> bool:
        return bool(st.unlimited_emails) and (u.email.lower() in st.unlimited_emails or (u.email_key or "") in {canonical_email(e) for e in st.unlimited_emails})

    def pay_mode(db, u: User, g: Generation) -> tuple[str, str]:
        """Как оформляется эта генерация: credit - из пакета, free - первая бесплатная, pay - разовая оплата, blocked - нужен пакет."""
        if is_unlimited(u):
            return "unlimited", ""
        if u.credit_count > 0:
            return "credit", ""
        used = db.scalar(select(func.count()).select_from(Generation).where(
            Generation.user_id == u.id, Generation.id != g.id, Generation.status.in_(("paid", "running", "done"))))
        if used:
            return "blocked", "Разовая генерация на этом аккаунте уже использована. Дальше генерации доступны в пакетах."
        if g.data_key and db.scalar(select(func.count()).select_from(Generation).where(
                Generation.data_key == g.data_key, Generation.user_id != u.id, Generation.status.in_(("paid", "running", "done")))):
            return "blocked", "Эти замеры уже обрабатывались на другом аккаунте. Для повторной генерации нужен пакет."
        return ("free" if st.first_generation_free else "pay"), ""

    def current_user(request: Request, db) -> User | None:
        uid = request.session.get("uid")
        return db.get(User, uid) if uid else None

    def render(request: Request, name: str, user=None, status_code: int = 200, **ctx):
        if request.method == "GET":                                   # CRM: источник первого захода и визит (раз в сутки)
            if "vid" not in request.session or request.session.get("vday") != now().date().isoformat():
                with Session() as db:
                    crm.touch(request, db)
        is_admin = bool(user and user.email.lower() in st.admin_emails)
        return templates.TemplateResponse(request, name, {"user": user, "csrf": csrf_token(request.session), "st": st, "is_admin": is_admin, **ctx},
                                          status_code=status_code)

    def keep_tracking(request: Request) -> dict:
        """Сессия очищается при входе - источник и id посетителя сохраняем."""
        return {k: request.session[k] for k in ("vid", "src", "vday") if k in request.session}

    def deny_csrf(request: Request, token: str | None):
        return None if csrf_ok(request.session, token) else HTMLResponse("Сессия устарела. Обновите страницу.", status_code=400)

    # --- общие страницы ---
    @app.api_route("/health", methods=["GET", "HEAD"])          # HEAD: так стучатся бесплатные мониторы (UptimeRobot)
    def health():
        """Для мониторинга доступности (UptimeRobot и т. п.): отвечает 200 только если база читается."""
        try:
            with Session() as db:
                db.execute(select(User.id).limit(1))
            return {"ok": True}
        except Exception:   # noqa: BLE001
            return JSONResponse({"ok": False}, status_code=503)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        with Session() as db:
            return render(request, "index.html", current_user(request, db))

    def _site_origin(request: Request) -> str:
        return (st.public_url or st.base_url or str(request.base_url)).rstrip("/")

    def _send_verify_email(u: User, request: Request) -> bool:
        tok = make_verify_token(st.secret_key, u.id, u.email)
        link = f"{_site_origin(request)}/verify-email/{tok}"
        return mailer.send(
            u.email,
            "Подтвердите почту — ANSYS REPORT",
            f"Здравствуйте!\n\nЧтобы подтвердить адрес электронной почты в ANSYS REPORT, перейдите по ссылке:\n{link}\n\n"
            "Ссылка действует 7 дней. Если вы не регистрировались, просто проигнорируйте это письмо.\n\nANSYS REPORT",
        )

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request):
        with Session() as db:
            return render(request, "privacy.html", current_user(request, db))

    @app.get("/offer", response_class=HTMLResponse)
    def offer(request: Request):
        with Session() as db:
            return render(request, "offer.html", current_user(request, db))

    # --- регистрация / вход ---
    @app.get("/register", response_class=HTMLResponse)
    def register_form(request: Request):
        return render(request, "register.html")

    @app.post("/register")
    def register(request: Request, email: str = Form(""), password: str = Form(""), consent: str = Form(""), csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        email = normalize_email(email)
        err = ""
        if not valid_email(email):
            err = "Введите корректный адрес почты."
        elif len(password) < 8:
            err = "Пароль должен быть не короче 8 символов."
        elif not consent:
            err = "Нужно согласие на обработку персональных данных."
        if not err and is_disposable(email):
            err = "Временные адреса почты не принимаются. Укажите постоянный адрес."
        key, ip = canonical_email(email), client_ip(request)
        with Session() as db:
            if not err and db.scalar(select(User).where((User.email == email) | (User.email_key == key))):
                err = "Этот адрес уже зарегистрирован."
            if not err and db.scalar(select(func.count()).select_from(User).where(
                    User.reg_ip == ip, User.created > now() - dt.timedelta(days=1))) >= st.max_reg_per_ip:
                err = "С вашего адреса уже создано несколько аккаунтов. Попробуйте позже или напишите в поддержку."
            if err:
                return render(request, "register.html", error=err, email=email, status_code=400)
            u = User(email=email, email_key=key, reg_ip=ip, password_hash=hash_password(password), consent_at=now())
            crm.apply_source(u, request)
            db.add(u)
            db.commit()
            _send_verify_email(u, request)
            keep = keep_tracking(request)
            request.session.clear()
            request.session.update(keep)
            request.session["uid"] = u.id
            crm.log(db, "register", user_id=u.id, request=request, path="/register")
        return RedirectResponse("/cabinet", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return render(
            request,
            "login.html",
            reset_ok=request.query_params.get("reset") == "1",
            verified_ok=request.query_params.get("verified") == "1",
        )

    @app.post("/login")
    def login(request: Request, email: str = Form(""), password: str = Form(""), csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        email = normalize_email(email)
        ip = client_ip(request) or "-"
        key = f"{ip}|{email}"
        if limiter.blocked(key) or ip_limiter.blocked(ip):
            return render(request, "login.html", error="Слишком много попыток. Подождите 5 минут.", status_code=429)
        with Session() as db:
            u = db.scalar(select(User).where(User.email == email))
            if not u or not verify_password(password, u.password_hash):
                limiter.fail(key)
                ip_limiter.fail(ip)
                return render(request, "login.html", error="Неверная почта или пароль.", email=email, status_code=400)
            limiter.ok(key)
            ip_limiter.ok(ip)
            keep = keep_tracking(request)
            request.session.clear()
            request.session.update(keep)
            request.session["uid"] = u.id
            crm.log(db, "login", user_id=u.id, request=request, path="/login")
        return RedirectResponse("/cabinet", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    # --- сброс пароля и подтверждение почты ---
    @app.get("/forgot", response_class=HTMLResponse)
    def forgot_form(request: Request):
        with Session() as db:
            return render(request, "forgot.html", current_user(request, db))

    @app.post("/forgot", response_class=HTMLResponse)
    def forgot_submit(request: Request, email: str = Form(""), csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        email = normalize_email(email)
        if not valid_email(email):
            return render(request, "forgot.html", error="Введите корректный адрес почты.", email=email, status_code=400)
        ip = client_ip(request) or "-"
        if reset_limiter.blocked(email) or reset_ip_limiter.blocked(ip):
            return render(request, "forgot.html", error="Слишком много запросов. Подождите 10 минут.", email=email, status_code=429)
        reset_limiter.fail(email)
        reset_ip_limiter.fail(ip)
        with Session() as db:
            u = db.scalar(select(User).where(User.email == email))
            if u:
                tok = make_reset_token(st.secret_key, u.id, u.password_hash)
                link = f"{_site_origin(request)}/reset/{tok}"
                mailer.send(
                    u.email,
                    "Сброс пароля — ANSYS REPORT",
                    f"Здравствуйте!\n\nЧтобы задать новый пароль для аккаунта {u.email}, перейдите по ссылке:\n{link}\n\n"
                    "Ссылка действует 1 час и работает один раз. Если вы не запрашивали сброс, просто проигнорируйте это письмо.\n\nANSYS REPORT",
                )
                crm.log(db, "password_reset_request", user_id=u.id, request=request, path="/forgot")
        return render(request, "forgot.html", sent=True, email=email, mailer_configured=mailer.configured)

    @app.get("/reset/{token}", response_class=HTMLResponse)
    def reset_form(request: Request, token: str):
        parsed = parse_reset_token(st.secret_key, token)
        if not parsed:
            return render(request, "reset.html", invalid=True, status_code=400)
        uid, ph = parsed
        with Session() as db:
            u = db.get(User, uid)
            if not u or not tag_matches(password_tag(u.password_hash), ph):
                return render(request, "reset.html", invalid=True, status_code=400)
            return render(request, "reset.html", token=token, email=u.email)

    @app.post("/reset/{token}", response_class=HTMLResponse)
    def reset_submit(request: Request, token: str, password: str = Form(""), password2: str = Form(""), csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        parsed = parse_reset_token(st.secret_key, token)
        if not parsed:
            return render(request, "reset.html", invalid=True, status_code=400)
        uid, ph = parsed
        with Session() as db:
            u = db.get(User, uid)
            if not u or not tag_matches(password_tag(u.password_hash), ph):
                return render(request, "reset.html", invalid=True, status_code=400)
            if len(password) < 8:
                return render(request, "reset.html", token=token, email=u.email, error="Пароль должен быть не короче 8 символов.", status_code=400)
            if password != password2:
                return render(request, "reset.html", token=token, email=u.email, error="Пароли не совпадают.", status_code=400)
            u.password_hash = hash_password(password)
            if not u.email_verified:
                u.email_verified = True
                u.email_verified_at = now()
            ip = client_ip(request) or "-"
            limiter.ok(f"{ip}|{u.email}")
            crm.log(db, "password_reset", user_id=u.id, request=request, path="/reset", commit=False)
            db.commit()
        return RedirectResponse("/login?reset=1", status_code=303)

    @app.get("/verify-email/{token}")
    def verify_email(request: Request, token: str):
        parsed = parse_verify_token(st.secret_key, token)
        if not parsed:
            with Session() as db:
                return render(request, "login.html", current_user(request, db), error="Ссылка подтверждения недействительна или устарела.", status_code=400)
        uid, em = parsed
        with Session() as db:
            u = db.get(User, uid)
            if not u or normalize_email(u.email) != em:
                return render(request, "login.html", current_user(request, db), error="Ссылка подтверждения недействительна или устарела.", status_code=400)
            if not u.email_verified:
                u.email_verified = True
                u.email_verified_at = now()
                crm.log(db, "email_verified", user_id=u.id, request=request, path="/verify-email", commit=False)
                db.commit()
            same_user = request.session.get("uid") == u.id
        return RedirectResponse("/cabinet?verified=1" if same_user else "/login?verified=1", status_code=303)

    @app.post("/verify-email/resend")
    def verify_email_resend(request: Request, csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/login", status_code=303)
            if u.email_verified:
                return RedirectResponse("/cabinet?verified=1", status_code=303)
            key = str(u.id)
            if verify_limiter.blocked(key):
                return RedirectResponse("/cabinet?verify_wait=1", status_code=303)
            verify_limiter.fail(key)
            _send_verify_email(u, request)
        return RedirectResponse("/cabinet?verify_sent=1", status_code=303)

    # --- запрос счёта / КП для юрлиц (B2B) ---
    def _invoice_plans() -> list[dict]:
        plans = [{"value": "generation", "label": f"Разовая генерация — {st.price_generation_rub:,}".replace(",", "\u00a0") + " ₽", "kind": "generation", "qty": 1, "amount": st.price_generation_rub}]
        for n, price in st.packs.items():
            plans.append({"value": f"pack:{n}", "label": f"Пакет {n} генераций — {price:,}".replace(",", "\u00a0") + " ₽", "kind": "pack", "qty": int(n), "amount": int(price)})
        plans.append({"value": "custom", "label": "Индивидуальный объём / договор / КП", "kind": "custom", "qty": None, "amount": None})
        return plans

    @app.get("/invoice", response_class=HTMLResponse)
    def invoice_form(request: Request, pack: str = "", g: str = ""):
        plans = _invoice_plans()
        default_plan = f"pack:{pack}" if pack.isdigit() and int(pack) in st.packs else ("generation" if g.isdigit() else (f"pack:{next(iter(st.packs))}" if st.packs else "generation"))
        with Session() as db:
            u = current_user(request, db)
            gid_val = ""
            if u and g.isdigit():
                gen = db.get(Generation, int(g))
                if gen and gen.user_id == u.id:
                    gid_val = str(gen.id)
            form_data = {
                "plan": default_plan,
                "generation_id": gid_val,
                "company": (u.company or "") if u else "",
                "inn": "",
                "kpp": "",
                "contact_name": "",
                "email": u.email if u else "",
                "phone": (u.phone or "") if u else "",
                "comment": "",
            }
            return render(
                request, "invoice.html", u, plans=plans, f=form_data,
                sent=request.query_params.get("sent") == "1",
                req_id=request.query_params.get("req", "")[:12],
            )

    @app.post("/invoice", response_class=HTMLResponse)
    def invoice_submit(
        request: Request,
        csrf: str = Form(""),
        plan: str = Form(""),
        generation_id: str = Form(""),
        company: str = Form(""),
        inn: str = Form(""),
        kpp: str = Form(""),
        contact_name: str = Form(""),
        email: str = Form(""),
        phone: str = Form(""),
        comment: str = Form(""),
        website: str = Form(""),
    ):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        if website or request.session.get("invoices", 0) >= 5:
            return RedirectResponse("/invoice?sent=1", status_code=303)
        plans = _invoice_plans()
        plan_map = {p["value"]: p for p in plans}
        company_clean = company.strip()[:200]
        inn_clean = re.sub(r"\s+", "", inn)
        kpp_clean = re.sub(r"\s+", "", kpp)
        email_clean = normalize_email(email)[:254]
        phone_clean = phone.strip()[:40]
        name_clean = contact_name.strip()[:200]
        comment_clean = comment.strip()[:2000]
        form_data = {
            "plan": plan, "generation_id": generation_id.strip(), "company": company_clean, "inn": inn_clean,
            "kpp": kpp_clean, "contact_name": name_clean, "email": email_clean, "phone": phone_clean, "comment": comment_clean,
        }
        err = ""
        if len(company_clean) < 2:
            err = "Укажите наименование организации или ИП."
        elif not re.fullmatch(r"\d{10}|\d{12}", inn_clean):
            err = "ИНН должен содержать 10 цифр (юрлицо) или 12 цифр (ИП)."
        elif kpp_clean and not re.fullmatch(r"\d{9}", kpp_clean):
            err = "КПП должен содержать 9 цифр (или оставьте поле пустым для ИП)."
        elif not valid_email(email_clean):
            err = "Введите корректный адрес электронной почты для отправки счёта."
        elif plan not in plan_map:
            err = "Выберите тариф или пакет генераций."
        with Session() as db:
            u = current_user(request, db)
            if err:
                return render(request, "invoice.html", u, plans=plans, f=form_data, error=err, status_code=400)
            chosen = plan_map[plan]
            gid_int = None
            if u and generation_id.strip().isdigit():
                gen = db.get(Generation, int(generation_id.strip()))
                if gen and gen.user_id == u.id:
                    gid_int = gen.id
            ir = InvoiceRequest(
                user_id=u.id if u else None,
                status="new",
                kind=chosen["kind"],
                qty=chosen["qty"],
                amount_rub=chosen["amount"],
                generation_id=gid_int,
                company=company_clean,
                inn=inn_clean,
                kpp=kpp_clean,
                contact_name=name_clean,
                email=email_clean,
                phone=phone_clean,
                comment=comment_clean,
            )
            db.add(ir)
            db.flush()
            if u:
                if not u.company:
                    u.company = company_clean
                if phone_clean and not u.phone:
                    u.phone = phone_clean
            src = request.session.get("src") or {}
            msg = f"Запрос счёта/КП: {chosen['label']}; ИНН {inn_clean}" + (f", КПП {kpp_clean}" if kpp_clean else "") + (f" · {comment_clean}" if comment_clean else "")
            crm.log(
                db, "lead", user_id=u.id if u else None, request=request, path="/invoice", commit=False,
                form="счёт для юрлиц (B2B)", company=company_clean, name=name_clean, email=email_clean, phone=phone_clean,
                inn=inn_clean, kpp=kpp_clean, plan=chosen["label"], qty=chosen["qty"], amount=chosen["amount"],
                invoice_request=ir.id, message=msg, utm_source=src.get("source"), utm_medium=src.get("medium"),
                utm_campaign=src.get("campaign"), referrer=src.get("referrer"),
            )
            db.commit()
            req_id = ir.id
        request.session["invoices"] = request.session.get("invoices", 0) + 1
        return RedirectResponse(f"/invoice?sent=1&req={req_id}", status_code=303)

    # --- кабинет ---
    PROFILE_KEYS = (
        "org_name", "number_prefix", "executor_position", "executor_name", "contractor", "phone",
        "steel_name", "steel_standard", "steel_density", "steel_e_mpa", "steel_poisson",
        "steel_ultimate_mpa", "steel_yield_mpa", "elongation_pct", "steel_thickness_range",
    )

    def _user_profile(u: User | None) -> dict:
        if not u or not u.report_profile:
            return {}
        try:
            data = json.loads(u.report_profile)
            return {k: str(data.get(k) or "") for k in PROFILE_KEYS} if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            return {}

    @app.get("/cabinet", response_class=HTMLResponse)
    def cabinet(request: Request):
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/login", status_code=303)
            gens = db.scalars(select(Generation).where(Generation.user_id == u.id).order_by(Generation.id.desc())).all()
            invoices = db.scalars(
                select(InvoiceRequest).where(InvoiceRequest.user_id == u.id).order_by(InvoiceRequest.id.desc()).limit(20)
            ).all()
            rows = []
            for g in gens:
                st_tag, st_label = g.status, {"draft": "замеры приняты", "paid": "оплачено", "running": "подготовка модели", "done": "геометрия готова", "error": "ошибка"}.get(g.status, g.status)
                report_files: list[tuple[str, str]] = []
                if g.status == "done":
                    a = agent_state(g.id)
                    stage = a.get("stage") or ""
                    for fn in a.get("files") or []:
                        fl = fn.lower()
                        if fl.endswith(".docx"):
                            report_files.append((fn, "Word"))
                        elif fl.endswith(".pdf"):
                            report_files.append((fn, "PDF"))
                        elif fl.endswith(".xlsx"):
                            report_files.append((fn, "Excel"))
                    if stage == "done" or report_files:
                        st_tag, st_label = "done", "отчёт готов"
                    elif stage == "error":
                        st_tag, st_label = "error", "ошибка расчёта"
                    elif stage == "queued":
                        st_tag, st_label = "running", "в очереди Ansys"
                    elif stage in ("taken", "download", "build", "solve", "upload"):
                        st_tag, st_label = "running", "считается в Ansys"
                rows.append({"g": g, "tag": st_tag, "label": st_label, "report_files": report_files})
            return render(
                request, "cabinet.html", u, gens=gens, rows=rows, invoices=invoices, unlimited=is_unlimited(u),
                mailer_configured=mailer.configured,
                verified_ok=request.query_params.get("verified") == "1",
                verify_sent=request.query_params.get("verify_sent") == "1",
                verify_wait=request.query_params.get("verify_wait") == "1",
                profile=_user_profile(u),
                profile_saved=request.query_params.get("profile_saved") == "1",
                profile_error=request.query_params.get("profile_error", "")[:400],
            )

    @app.post("/cabinet/profile")
    async def save_profile(request: Request):
        raw_form = await request.form()
        bad = deny_csrf(request, str(raw_form.get("csrf", "")))
        if bad:
            return bad
        from urllib.parse import quote
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/login", status_code=303)
            prof = {k: str(raw_form.get(k, "")).strip()[:400 if k == "contractor" else 200] for k in PROFILE_KEYS}
            steel_form = {k: prof[k] for k in PROFILE_KEYS if k.startswith("steel_") or k == "elongation_pct"}
            _, errors = RI.parse(steel_form)
            if errors:
                return RedirectResponse(f"/cabinet?profile_error={quote(' '.join(errors)[:360])}#profile-box", status_code=303)
            u.report_profile = json.dumps(prof, ensure_ascii=False)
            if prof["org_name"] and not (u.company or "").strip():
                u.company = prof["org_name"][:200]
            if prof["phone"] and not (u.phone or "").strip():
                u.phone = prof["phone"][:40]
            crm.log(db, "profile_save", user_id=u.id, request=request, commit=False, org_name=prof["org_name"][:120])
            db.commit()
        return RedirectResponse("/cabinet?profile_saved=1#profile-box", status_code=303)

    @app.post("/g/{gid}/delete")
    def delete_draft(request: Request, gid: int, csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        import shutil
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u:
                return RedirectResponse("/login", status_code=303)
            if not g:
                return HTMLResponse("Не найдено", status_code=404)
            if g.status != "draft":
                return HTMLResponse("Удалить можно только неоплаченный черновик.", status_code=400)
            title = g.title
            db.delete(g)
            crm.log(db, "generation_delete", user_id=u.id, request=request, commit=False, generation=gid, title=title)
            db.commit()
        shutil.rmtree(gen_dir(gid), ignore_errors=True)
        return RedirectResponse("/cabinet", status_code=303)

    @app.post("/g/{gid}/clone")
    async def clone_generation(request: Request, gid: int):
        raw_form = await request.form()
        bad = deny_csrf(request, str(raw_form.get("csrf", "")))
        if bad:
            return bad
        import shutil
        from urllib.parse import quote
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u:
                return RedirectResponse("/login", status_code=303)
            if not g:
                return HTMLResponse("Не найдено", status_code=404)
            src = gen_dir(g.id)
            ip = src / "input.json"
            if not ip.exists():
                return RedirectResponse(f"/g/{gid}?clone_error={quote('Исходные замеры не найдены')}#clone-box", status_code=303)
            try:
                from ansys_report.geometry.rvs_core import number
                from ansys_report.loads.rvs_loads import compute as compute_loads
                from .tableinput import _apply_thickness_text
                project = json.loads(ip.read_text(encoding="utf-8-sig"))
                sp = src / "structure.json"
                structure = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else None
                lp = src / "loads_input.json"
                loads_in = json.loads(lp.read_text(encoding="utf-8")) if lp.exists() else None
                thick_txt = str(raw_form.get("thicknesses", "")).strip()
                if thick_txt:
                    _apply_thickness_text(project, thick_txt)
                fill_txt = str(raw_form.get("fill_m", "")).strip()
                dens_txt = str(raw_form.get("density_t_m3", "")).strip()
                H = number(project["height"], "Высота")
                if loads_in is not None:
                    loads_in["thicknesses_mm"] = [number(b[1], "Толщина пояса") for b in project["bands"]]
                    if fill_txt:
                        fv = number(fill_txt, "Уровень налива")
                        if fv <= 0 or fv > H:
                            raise ValueError(f"Уровень налива должен быть в пределах 0…{H:g} м.")
                        loads_in["fill_height_m"] = fv
                        loads_in["max_fill_height_m"] = fv
                        loads_in["hydrotest_height_m"] = max(float(loads_in.get("hydrotest_height_m") or fv), fv)
                    if dens_txt:
                        dv = number(dens_txt, "Плотность продукта")
                        if dv <= 0:
                            raise ValueError("Плотность продукта должна быть положительной.")
                        loads_in["product_density_t_m3"] = dv
                    compute_loads(loads_in)
                elif fill_txt or dens_txt:
                    raise ValueError("В исходном заказе не заданы нагрузки — сначала сохраните нагрузки в копии.")
                summary = _preview(project)
                new_title = str(raw_form.get("title", "")).strip() or f"{g.title} (пересчёт)"
                ng = _create_generation(db, u, new_title, project, summary, loads_in, structure)
                dst = gen_dir(ng.id)
                rp = src / "report_input.json"
                if rp.exists():
                    shutil.copy2(rp, dst / "report_input.json")
                sf_src = src / "survey_full.csv"
                sf_dst = dst / "survey_full.csv"
                if sf_src.exists() and not sf_dst.exists():
                    shutil.copy2(sf_src, sf_dst)
            except Exception as e:  # noqa: BLE001
                return RedirectResponse(f"/g/{gid}?clone_error={quote(str(e)[:260])}#clone-box", status_code=303)
            return RedirectResponse(f"/g/{ng.id}?cloned={gid}", status_code=303)

    @app.get("/new")
    def new_form():
        return RedirectResponse("/studio", status_code=303)             # единый вход: пошаговая студия геометрии

    @app.post("/new")
    async def new_submit(request: Request, title: str = Form(""), text: str = Form(""), csrf: str = Form(""),
                         file: UploadFile | None = File(None)):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/login", status_code=303)
            raw = b""
            if file is not None and file.filename:
                raw = await file.read(st.max_upload_bytes + 1)
            elif text.strip():
                raw = text.encode("utf-8")
            err, project, summary = "", None, None
            if not raw:
                err = "Загрузите файл замеров (.json) или вставьте его содержимое."
            elif len(raw) > st.max_upload_bytes:
                err = "Файл слишком большой."
            else:
                try:
                    project = json.loads(raw.decode("utf-8-sig"))
                    summary = _preview(project)
                except Exception as e:  # noqa: BLE001
                    err = f"Не удалось прочитать замеры: {e}"
            if not err:
                try:
                    gid = _create_generation(db, u, title, project, summary).id
                except ValueError as e:
                    err = str(e)
            if err:
                return render(request, "new.html", u, error=err, title=title, text=text, status_code=400)
            return RedirectResponse(f"/g/{gid}", status_code=303)

    def _create_generation(db, u: User, title: str, project: dict, summary: dict, loads_input: dict | None = None, structure: dict | None = None) -> Generation:
        if not is_unlimited(u) and db.scalar(select(func.count()).select_from(Generation).where(
                Generation.user_id == u.id, Generation.created > now() - dt.timedelta(days=1))) >= st.max_drafts_per_day:
            raise ValueError("Слишком много проверок за сутки. Попробуйте завтра.")
        g = Generation(user_id=u.id, title=(title.strip() or "Резервуар")[:200], summary=json.dumps(summary, ensure_ascii=False),
                       data_key=data_key(project))
        db.add(g)
        db.commit()
        crm.log(db, "generation", user_id=u.id, generation=g.id, title=g.title, with_loads=bool(loads_input))
        d = gen_dir(g.id)
        d.mkdir(parents=True, exist_ok=True)
        (d / "input.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
        sf = project.get("survey_full")
        if isinstance(sf, list) and sf and len(sf) == len(project.get("bands") or []):
            n_ang = len(project.get("angles") or [])
            if all(isinstance(row, list) and len(row) == n_ang for row in sf) and n_ang > 0:
                from ansys_report.project import write_survey_csv
                write_survey_csv(d / "survey_full.csv", [[float(x) for x in row] for row in sf])
        if structure:
            (d / "structure.json").write_text(json.dumps(structure, ensure_ascii=False), encoding="utf-8")
        if loads_input:
            (d / "loads_input.json").write_text(json.dumps(loads_input, ensure_ascii=False), encoding="utf-8")
        runner.submit_preview(d)
        return g

    @app.get("/new/table")
    def new_table_form():
        return RedirectResponse("/studio", status_code=303)

    @app.post("/new/table")
    async def new_table_submit(request: Request, title: str = Form(""), diameter: str = Form(""), height: str = Form(""),
                               table: str = Form(""), thicknesses: str = Form(""), rows_are: str = Form("gens"), csrf: str = Form(""),
                               sheet: str = Form(""), src: str = Form("xlsx"), xlsx: UploadFile | None = File(None), jsonfile: UploadFile | None = File(None)):
        raw_form = await request.form()                                 # поля расчёта нагрузок (l_*)
        lform = {k: str(v) for k, v in raw_form.items() if k.startswith("l_")}
        sfields = {k: [str(x) for x in raw_form.getlist(k)] for k in raw_form.keys() if k.startswith("s_")}
        sform = {k: v[0] for k, v in sfields.items() if v}
        nz_rows = [dict(zip(("name", "shape", "width", "height", "z", "angle", "t", "in", "out"), r)) for r in zip(*[sfields.get(k, []) for k in (
            "s_nz_name", "s_nz_shape", "s_nz_width", "s_nz_height", "s_nz_z", "s_nz_angle", "s_nz_t", "s_nz_in", "s_nz_out")])]
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        from .tableinput import build_project, table_from_xlsx, survey_from_xlsx, paired_full_survey
        from .loadsinput import build_loads_input
        form = {"title": title, "diameter": diameter, "height": height, "table": table, "thicknesses": thicknesses, "rows_are": rows_are, "sheet": sheet, "src": src, **lform, **sform, "s_posted": "1"}
        paired_full = None
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/login", status_code=303)
            try:
                if src == "json" and jsonfile is not None and jsonfile.filename:
                    raw = await jsonfile.read(st.max_upload_bytes + 1)
                    if len(raw) > st.max_upload_bytes:
                        raise ValueError("Файл слишком большой.")
                    try:
                        jproj = json.loads(raw.decode("utf-8-sig"))
                        jsummary = _preview(jproj)
                    except Exception as e:  # noqa: BLE001
                        raise ValueError(f"Не удалось прочитать файл проекта: {e}")
                    from .structinput import structure_from_project
                    jstruct = structure_from_project(jproj)
                    loads_in = build_loads_input(lform, jproj) if lform.get("l_on") else None
                    gid = _create_generation(db, u, title, jproj, jsummary, loads_in, jstruct).id
                    return RedirectResponse(f"/g/{gid}", status_code=303)
                if src == "json":
                    raise ValueError("Выберите файл проекта (.json).")
                if xlsx is not None and xlsx.filename:
                    raw = await xlsx.read(st.max_upload_bytes + 1)
                    if len(raw) > st.max_upload_bytes:
                        raise ValueError("Файл слишком большой.")
                    try:                                                  # геодезическая съёмка (листы «Т-001 пустой» и т. п.)
                        meta = survey_from_xlsx(raw, sheet)
                    except ValueError as e:
                        if str(e) != "survey:none":
                            raise
                        table = form["table"] = table_from_xlsx(raw)       # простая таблица чисел: подставляется в поле
                    else:
                        table = form["table"] = meta["table"]
                        rows_are = form["rows_are"] = "gens"
                        diameter = form["diameter"] = diameter.strip() or f"{meta['diameter_m']:g}"
                        height = form["height"] = height.strip() or f"{meta['height_m']:g}"
                        form["sheet"] = meta["sheet"]
                        paired_full = paired_full_survey(raw, meta["sheet"])
                if not diameter.strip() and not height.strip():
                    got = "файл получен, но лист со съёмкой в нём не найден" if (xlsx is not None and xlsx.filename) else "файл Excel не был передан (выберите его заново)"
                    raise ValueError(f"Диаметр и высота не определены: {got}. Загрузите файл съёмки или впишите диаметр и высоту вручную.")
                project = build_project(diameter, height, table, thicknesses, rows_are if rows_are in ("gens", "belts") else "gens")
                if paired_full:
                    project["survey_full"] = paired_full
                summary = _preview(project)
                loads_in = build_loads_input(lform, project)
                from .structinput import build_structure
                structure = build_structure(sfields, float(project["diameter"]), float(project["height"]))
                gid = _create_generation(db, u, title, project, summary, loads_in, structure).id
            except Exception as e:  # noqa: BLE001
                return render(request, "new_table.html", u, error=str(e), f=form, snow=SNOW, wind=WIND, terrains=TERRAINS, nz_rows=nz_rows, **SCTX, status_code=400)
            return RedirectResponse(f"/g/{gid}", status_code=303)

    # --- демо-проект в 1 клик и образцы отчётов ---
    @app.get("/demo/project.json")
    def demo_project_json():
        from .demo_data import demo_project_bundle
        b = demo_project_bundle()
        return JSONResponse({"title": b["title"], "project": b["project"], "structure": b["structure"]})

    @app.post("/demo/start")
    async def demo_start(request: Request, csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/studio?demo=1", status_code=303)
            from .demo_data import demo_project_bundle
            b = demo_project_bundle()
            summary = _preview(b["project"])
            g = _create_generation(db, u, b["title"], b["project"], summary, b["loads_input"], b["structure"])
            ri = dict(b["report_input"])
            prof = _user_profile(u)
            for k, v in prof.items():
                if k == "number_prefix" or not v:
                    continue
                if k in ri:
                    ri[k] = v
            if prof.get("number_prefix"):
                ri["number"] = f"{prof['number_prefix']}{g.id:03d}"
            (gen_dir(g.id) / "report_input.json").write_text(json.dumps(ri, ensure_ascii=False), encoding="utf-8")
            return RedirectResponse(f"/g/{g.id}?demo=1", status_code=303)

    @app.get("/sample-report.pdf")
    def sample_report_pdf():
        from .demo_data import ensure_sample_reports
        pdf_path, _ = ensure_sample_reports(st.data_dir)
        return FileResponse(
            pdf_path,
            media_type="application/pdf",
            headers={"Content-Disposition": 'inline; filename="Sample_Report_RVS10000.pdf"'},
        )

    @app.get("/sample-report.docx")
    def sample_report_docx():
        from .demo_data import ensure_sample_reports
        _, docx_path = ensure_sample_reports(st.data_dir)
        return FileResponse(
            docx_path,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename="Sample_Report_RVS10000.docx",
        )

    # --- студия: пошаговый ввод геометрии (измерения -> геометрия -> конструкция -> нагрузки) ---
    @app.get("/studio", response_class=HTMLResponse)
    def studio_page(request: Request):
        with Session() as db:
            u = current_user(request, db)
            if not u and request.query_params.get("demo") != "1":
                return RedirectResponse("/login", status_code=303)
            return render(request, "studio.html", u, f={**DEFAULTS, **SDEFAULTS}, snow=SNOW, wind=WIND, terrains=TERRAINS, **SCTX)

    @app.get("/studio/profiles.json")
    def studio_profiles():
        from ansys_report.loads.profiles import catalog_names
        return JSONResponse({"names": catalog_names()})

    @app.get("/studio/profile")
    def studio_profile(label: str = ""):
        """Свойства сечения по подписи (подсказка под полем в студии)."""
        from ansys_report.loads.profiles import parse_profile
        try:
            p = parse_profile(label[:80])
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(p)

    @app.get("/studio/edit/{gid}")
    def studio_edit(request: Request, gid: int):
        """Генерация для правки: замеры и конструкция возвращаются в студию (новая генерация создаётся при «Создать модель», старая остаётся)."""
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return JSONResponse({"error": "Не найдено"}, status_code=404)
            d = gen_dir(g.id)
            try:
                project = json.loads((d / "input.json").read_text(encoding="utf-8-sig"))
            except Exception:   # noqa: BLE001
                return JSONResponse({"error": "Файл замеров не найден."}, status_code=404)
            sp = d / "structure.json"
            return JSONResponse({"title": g.title, "project": project, "structure": json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else None})

    @app.post("/studio/thickness")
    async def studio_thickness(request: Request, csrf: str = Form(""), nz: int = Form(0), text: str = Form(""), doc: UploadFile | None = File(None)):
        """Толщины поясов из документа заказчика (xlsx / docx / txt) или вставленного текста. Только распознаёт: результат пользователь проверяет в таблице."""
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        with Session() as db:
            if not current_user(request, db):
                return JSONResponse({"error": "login"}, status_code=401)
        try:
            from .thickparse import parse_document, read_file
            tables = []
            if doc is not None and doc.filename:
                raw = await doc.read(st.max_upload_bytes + 1)
                if len(raw) > st.max_upload_bytes:
                    return JSONResponse({"error": "Файл слишком большой."}, status_code=400)
                text, tables = read_file(doc.filename, raw)
            return JSONResponse(parse_document(text[:200000], tables, nz or None))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": "Не удалось прочитать документ: " + str(e)[:150]}, status_code=400)

    @app.post("/studio/xlsx")
    async def studio_xlsx(request: Request, xlsx: UploadFile = File(...), sheet: str = Form(""), csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        with Session() as db:
            if not current_user(request, db):
                return JSONResponse({"error": "login"}, status_code=401)
        raw = await xlsx.read(st.max_upload_bytes + 1)
        if len(raw) > st.max_upload_bytes:
            return JSONResponse({"error": "Файл слишком большой."}, status_code=400)
        from .tableinput import build_project, table_from_xlsx, survey_from_xlsx, paired_full_survey
        try:
            paired_full = None
            try:
                meta = survey_from_xlsx(raw, sheet)
                table, dia, hei = meta["table"], f"{meta['diameter_m']:g}", f"{meta['height_m']:g}"
                paired_full = paired_full_survey(raw, meta["sheet"])
            except ValueError as e:
                msg = str(e)
                if msg.startswith("В файле несколько листов со съёмкой:"):          # выбор листа делает страница: по умолчанию «пустой»
                    names = [x.strip() for x in msg.split(":", 1)[1].split(". Впишите")[0].split(",")]
                    return JSONResponse({"sheets": names})
                if msg != "survey:none":
                    raise
                table, dia, hei = table_from_xlsx(raw), "", ""
            from .tableinput import _cells
            rows = _cells(table)
            n_belts = len(rows[0]) if rows else 0
            proj = build_project(dia or "30", hei or "18", table, " ".join(["10"] * n_belts), "gens") if n_belts else None
            for b in (proj or {}).get("bands", []):
                b[1] = ""                                             # толщин в геодезии нет: их вводит пользователь, подставлять нельзя
            if proj and paired_full:
                proj["survey_full"] = paired_full
            return JSONResponse({"project": proj, "diameter": dia, "height": hei, "need_dims": not dia, "need_thickness": True})
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": str(e)}, status_code=400)

    @app.post("/studio/create")
    async def studio_create(request: Request):
        try:
            body = await request.json()
        except Exception:   # noqa: BLE001
            return JSONResponse({"error": "Некорректный запрос."}, status_code=400)
        if not csrf_ok(request.session, body.get("csrf")):
            return JSONResponse({"error": "Сессия устарела. Обновите страницу."}, status_code=400)
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return JSONResponse({"error": "login"}, status_code=401)
            try:
                project = body["project"]
                from .tableinput import require_thicknesses
                require_thicknesses(project)
                summary = _preview(project)
                from .structinput import build_structure, structure_from_project
                D, H = float(str(project["diameter"]).replace(",", ".")), float(str(project["height"]).replace(",", "."))
                if body.get("struct_source") == "project":
                    structure = structure_from_project(project)
                else:
                    structure = build_structure({k: [str(x) for x in (v if isinstance(v, list) else [v])] for k, v in (body.get("structure") or {}).items()}, D, H, project)
                lform = {k: str(v) for k, v in (body.get("loads") or {}).items() if k.startswith("l_")}
                from .loadsinput import build_loads_input
                loads_in = build_loads_input(lform, project) if lform.get("l_on") else None
                from_gid_raw = body.get("from_gid")
                src_dir = None
                if from_gid_raw not in (None, "", 0, "0"):
                    try:
                        fg = db.get(Generation, int(from_gid_raw))
                        if fg and fg.user_id == u.id:
                            src_dir = gen_dir(fg.id)
                    except (TypeError, ValueError):
                        src_dir = None
                if src_dir and loads_in is None and (src_dir / "loads_input.json").exists():
                    try:
                        from ansys_report.geometry.rvs_core import number
                        from ansys_report.loads.rvs_loads import compute as compute_loads
                        li = json.loads((src_dir / "loads_input.json").read_text(encoding="utf-8"))
                        thick = [number(b[1], "Толщина пояса") for b in project["bands"]]
                        n_b = len(thick)
                        li["diameter_m"] = D
                        li["wall_height_m"] = H
                        li["belt_height_m"] = H / n_b
                        li["n_belts"] = n_b
                        li["thicknesses_mm"] = thick
                        for lk in ("fill_height_m", "max_fill_height_m", "hydrotest_height_m"):
                            if li.get(lk) is not None and float(li[lk]) > H:
                                li[lk] = H
                        compute_loads(li)
                        loads_in = li
                    except Exception:  # noqa: BLE001
                        loads_in = None
                gid = _create_generation(db, u, str(body.get("title") or ""), project, summary, loads_in, structure).id
                if src_dir and (src_dir / "report_input.json").exists():
                    import shutil
                    shutil.copy2(src_dir / "report_input.json", gen_dir(gid) / "report_input.json")
            except Exception as e:  # noqa: BLE001
                return JSONResponse({"error": str(e)}, status_code=400)
            return JSONResponse({"url": f"/g/{gid}"})

    _STEP_TOK_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

    def _read_step_state(uid: int, tok: str) -> tuple[Path, dict] | tuple[None, None]:
        if not _STEP_TOK_RE.match(tok):
            return None, None
        d = st.data_dir / "studio" / str(uid) / tok
        sf = d / "state.json"
        if not sf.exists():
            return None, None
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        if data.get("uid") != uid:
            return None, None
        return d, data

    def _step_struct(body: dict, project: dict):
        from .structinput import build_structure
        D, H = float(str(project["diameter"]).replace(",", ".")), float(str(project["height"]).replace(",", "."))
        return build_structure({k: [str(x) for x in (v if isinstance(v, list) else [v])] for k, v in (body.get("structure") or {}).items()}, D, H, project)

    @app.post("/studio/step")
    async def studio_step(request: Request):
        try:
            body = await request.json()
        except Exception:   # noqa: BLE001
            return JSONResponse({"error": "Некорректный запрос."}, status_code=400)
        if not csrf_ok(request.session, body.get("csrf")):
            return JSONResponse({"error": "Сессия устарела. Обновите страницу."}, status_code=400)
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return JSONResponse({"error": "login"}, status_code=401)
            uid = u.id
        root = st.data_dir / "studio"
        user_root = root / str(uid)
        if user_root.exists():
            for sf in user_root.glob("*/state.json"):
                try:
                    sd = json.loads(sf.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if sd.get("state") == "running" and time.time() - float(sd.get("updated") or 0) < 600:
                    return JSONResponse({"error": "Предыдущая модель ещё строится. Подождите минуту."}, status_code=429)
        try:
            project = body["project"]
            from .tableinput import require_thicknesses
            require_thicknesses(project)
            _preview(project)
            structure = _step_struct(body, project)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": str(e)}, status_code=400)
        import secrets, shutil
        for old in (root.glob("*/*") if root.exists() else []):                 # чистим то, что старше суток
            if old.is_dir() and time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
        tok = secrets.token_urlsafe(12)
        d = root / str(uid) / tok
        d.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(d / "state.json", {"uid": uid, "state": "running", "updated": time.time(), "files": [], "error": ""})
        from .jobs import compute_step_tracked
        app.state.runner.submit_fn(compute_step_tracked, str(d), uid, project, structure)
        return JSONResponse({"token": tok})

    @app.get("/studio/step/{tok}")
    def studio_step_status(request: Request, tok: str):
        with Session() as db:
            u = current_user(request, db)
        if not u:
            return JSONResponse({"error": "not found"}, status_code=404)
        d, data = _read_step_state(u.id, tok)
        if not d or not data:
            return JSONResponse({"error": "not found"}, status_code=404)
        state = data.get("state")
        if state == "running":
            return JSONResponse({"state": "running"})
        if state == "error":
            return JSONResponse({"state": "error", "error": str(data.get("error") or "")[:300]})
        files = [n for n in (data.get("files") or []) if Path(n).name == n and (d / n).exists()]
        return JSONResponse({"state": "done", "files": [{"name": n, "mb": round((d / n).stat().st_size / 1e6, 1)} for n in files]})

    @app.get("/studio/step/{tok}/file/{name}")
    def studio_step_file(request: Request, tok: str, name: str):
        with Session() as db:
            u = current_user(request, db)
        if not u:
            return HTMLResponse("Не найдено", status_code=404)
        d, data = _read_step_state(u.id, tok)
        if not d or not data or data.get("state") != "done" or Path(name).name != name or name not in (data.get("files") or []) or not (d / name).exists():
            return HTMLResponse("Не найдено", status_code=404)
        return FileResponse(d / name, filename=name, media_type="application/step")

    def _owned(db, request: Request, gid: int):
        u = current_user(request, db)
        if not u:
            return None, None
        g = db.get(Generation, gid)
        return u, (g if g and g.user_id == u.id else None)

    def _files(gid: int) -> list[str]:
        root = gen_dir(gid) / "result"
        if not root.exists():
            return []
        out = []
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix.lower() in PUBLIC_FILE_EXT and "images" not in p.relative_to(root).parts[:-1]:
                out.append(p.relative_to(root).as_posix())
        return out

    @app.get("/g/{gid}", response_class=HTMLResponse)
    def generation(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u:
                return RedirectResponse("/login", status_code=303)
            if not g:
                return HTMLResponse("Не найдено", status_code=404)
            if g.status == "draft" and app.state.reconcile(u.id):      # вернулся с оплаты, а уведомление ещё не пришло
                db.refresh(g)
            loads_view = None
            li_raw = None
            lp = gen_dir(g.id) / "loads_input.json"
            if lp.exists():
                try:
                    li_raw = json.loads(lp.read_text(encoding="utf-8"))
                    from ansys_report.loads.rvs_loads import compute as compute_loads
                    loads_view = compute_loads(li_raw)
                except Exception as e:  # noqa: BLE001
                    loads_view = {"error": str(e)}
            sp = gen_dir(g.id) / "structure.json"
            structure = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else None
            mode, why = pay_mode(db, u, g) if g.status == "draft" else ("", "")
            rdata = _report_data(g.id)
            return render(request, "generation.html", u, g=g, summary=json.loads(g.summary or "{}"), mode=mode, why=why, loads_view=loads_view, structure=structure,
                          has_loads=lp.exists(), lf=form_from_loads_input(li_raw, DEFAULTS), snow=SNOW, wind=WIND, terrains=TERRAINS,
                          pontoon_labels=PONTOON_LABELS, seismic_points=SEISMIC_POINTS, seismic_soils=SEISMIC_SOILS,
                          loads_error=request.query_params.get("loads_error", "")[:300],
                          clone_error=request.query_params.get("clone_error", "")[:300],
                          rfields=RI.FIELDS, rgroups=RI.GROUPS, rf=rdata or _report_prefill(g, u), report_missing=RI.missing(rdata) if lp.exists() else [],
                          report_saved=rdata is not None, report_error=request.query_params.get("report_error", "")[:400],
                          has_preview=preview_ready(g.id),
                          files=_files(g.id) if g.status == "done" else [],
                          has_ansys_pkg=(gen_dir(g.id) / "result" / "ansys_model").exists() if g.status == "done" else False,
                          agent=agent_state(g.id) if g.status == "done" else None)

    @app.post("/g/{gid}/loads")
    async def set_loads(request: Request, gid: int):
        raw_form = await request.form()
        bad = deny_csrf(request, str(raw_form.get("csrf", "")))
        if bad:
            return bad
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return HTMLResponse("Не найдено", status_code=404)
            if g.status != "draft":
                return RedirectResponse(f"/g/{gid}", status_code=303)
            try:
                from .loadsinput import build_loads_input
                lform = {k: str(v) for k, v in raw_form.items() if k.startswith("l_")}
                lform["l_on"] = "1"
                project = json.loads((gen_dir(g.id) / "input.json").read_text(encoding="utf-8-sig"))
                loads_in = _with_report_overrides(g.id, build_loads_input(lform, project))
                (gen_dir(g.id) / "loads_input.json").write_text(json.dumps(loads_in, ensure_ascii=False), encoding="utf-8")
                crm.log(db, "loads", user_id=u.id, request=request, generation=g.id)
            except Exception as e:  # noqa: BLE001
                from urllib.parse import quote
                return RedirectResponse(f"/g/{gid}?loads_error={quote(str(e)[:250])}#loads", status_code=303)
            return RedirectResponse(f"/g/{gid}#loads", status_code=303)

    def _report_data(gid: int) -> dict | None:
        rp = gen_dir(gid) / "report_input.json"
        return json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else None

    def _report_prefill(g, u: User | None = None) -> dict:
        """Первое открытие: нормативные коэффициенты по умолчанию, профиль исполнителя (white-label), тип резервуара, радиус крыши."""
        f = RI.defaults()
        prof = _user_profile(u)
        for k, v in prof.items():
            if k == "number_prefix" or not v:
                continue
            if k in f:
                f[k] = v
        if prof.get("number_prefix") and not f.get("number"):
            f["number"] = f"{prof['number_prefix']}{g.id:03d}"
        f["tank_name"] = g.title or ""
        try:
            li = json.loads((gen_dir(g.id) / "loads_input.json").read_text(encoding="utf-8"))
            r, h = float(li["diameter_m"]) / 2, float(li["roof_rise_m"])
            f["roof_radius"] = str(round((r * r + h * h) / (2 * h) * 1000))
        except Exception:  # noqa: BLE001
            pass
        return f

    def _with_report_overrides(gid: int, loads_in: dict) -> dict:
        """Снег, ветер, теплоизоляция и сталь из «Данных для отчёта» - в расчёт нагрузок (Ansys считает с теми же числами, что в отчёте)."""
        rd = _report_data(gid)
        if rd:
            loads_in = {**loads_in, **RI.loads_overrides(rd)}
            from ansys_report.loads.rvs_loads import compute as compute_loads
            compute_loads(loads_in)
        return loads_in

    @app.post("/g/{gid}/report-data")
    async def set_report_data(request: Request, gid: int):
        raw_form = await request.form()
        bad = deny_csrf(request, str(raw_form.get("csrf", "")))
        if bad:
            return bad
        from urllib.parse import quote
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return HTMLResponse("Не найдено", status_code=404)
            if g.status != "draft":
                return RedirectResponse(f"/g/{gid}", status_code=303)
            data, errors = RI.parse({k: str(v) for k, v in raw_form.items()})
            d = gen_dir(g.id)
            if errors:
                return RedirectResponse(f"/g/{gid}?report_error={quote(' '.join(errors)[:380])}#report", status_code=303)
            prev = (d / "report_input.json").read_text(encoding="utf-8") if (d / "report_input.json").exists() else None
            (d / "report_input.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            crm.log(db, "report_data", user_id=u.id, request=request, generation=g.id, missing=len(RI.missing(data)))
            lp = d / "loads_input.json"
            if lp.exists():
                try:
                    lp.write_text(json.dumps(_with_report_overrides(g.id, json.loads(lp.read_text(encoding="utf-8"))), ensure_ascii=False), encoding="utf-8")
                except Exception as e:  # noqa: BLE001
                    if prev is None:
                        (d / "report_input.json").unlink()
                    else:
                        (d / "report_input.json").write_text(prev, encoding="utf-8")
                    return RedirectResponse(f"/g/{gid}?report_error={quote(('Нагрузки с этими данными не считаются: ' + str(e))[:380])}#report", status_code=303)
            return RedirectResponse(f"/g/{gid}#report", status_code=303)

    def _loads3d(g, lform: dict | None) -> dict:
        """Нагрузки расчётных случаев отчёта в виде для 3D-показа: сохранённые (или введённые в форме прямо сейчас - без записи на диск)."""
        from ansys_report.loads.export import build_cases, pressure_view, report_fill_levels
        from ansys_report.loads.rvs_loads import compute as compute_loads
        d = gen_dir(g.id)
        project = json.loads((d / "input.json").read_text(encoding="utf-8-sig"))
        if lform is not None:
            from .loadsinput import build_loads_input
            inp = _with_report_overrides(g.id, build_loads_input({**lform, "l_on": "1"}, project))
        elif (d / "loads_input.json").exists():
            inp = json.loads((d / "loads_input.json").read_text(encoding="utf-8"))
        else:
            from .loadsinput import build_loads_input
            inp = build_loads_input({"l_on": "1"}, project)
        res = compute_loads(inp)
        cases = build_cases(res, True, report_fill_levels(res))
        H = float(res["inputs"]["H"])
        sp = d / "structure.json"
        roof = (json.loads(sp.read_text(encoding="utf-8")).get("roof") or {}) if sp.exists() else {}
        bands = [float(str(b[0]).replace(",", ".")) for b in project["bands"]]
        z, edges = 0.0, [0.0]
        for h in bands:
            z += h
            edges.append(round(z, 4))
        return {"D": res["inputs"]["D"], "H": H, "rise_m": float(roof.get("rise_m") or inp.get("roof_rise_m") or 0.0), "belts_m": edges,
                "saved": lform is None and (d / "loads_input.json").exists(),
                "cases": [pressure_view(c, H * 1000.0) for c in cases], "notes": ["Ветер задан давлением по поясам и распределён равномерно по окружности (распределение по окружности уточняется)."]}

    @app.get("/g/{gid}/loads3d.json")
    def loads3d_get(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return JSONResponse({"error": "Не найдено"}, status_code=404)
            try:
                return JSONResponse(_loads3d(g, None))
            except Exception as e:  # noqa: BLE001
                return JSONResponse({"error": str(e)[:300]}, status_code=400)

    @app.post("/g/{gid}/loads3d.json")
    async def loads3d_post(request: Request, gid: int):
        """Нагрузки «как в форме сейчас»: показ обновляется по мере ввода, ничего не сохраняется."""
        form = await request.form()
        bad = deny_csrf(request, str(form.get("csrf", "")))
        if bad:
            return bad
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return JSONResponse({"error": "Не найдено"}, status_code=404)
            try:
                return JSONResponse(_loads3d(g, {k: str(v) for k, v in form.items() if k.startswith("l_")}))
            except Exception as e:  # noqa: BLE001
                return JSONResponse({"error": str(e)[:300]}, status_code=400)

    @app.post("/g/{gid}/pay")
    def pay_generation(request: Request, gid: int, csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        if st.demo:                                                 # демо: расчёт в Ansys не запускается
            return RedirectResponse(f"/g/{gid}", status_code=303)
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u:
                return RedirectResponse("/login", status_code=303)
            if not g or g.status != "draft":
                return RedirectResponse(f"/g/{gid}", status_code=303)
            mode, _ = pay_mode(db, u, g)
            if mode == "blocked":
                return RedirectResponse(f"/g/{g.id}", status_code=303)
            if st.require_verified_email and not u.email_verified:
                return RedirectResponse(f"/g/{g.id}?verify_needed=1", status_code=303)
            if (gen_dir(g.id) / "loads_input.json").exists() and RI.missing(_report_data(g.id)):     # отчёт не собирается без данных заказчика
                return RedirectResponse(f"/g/{g.id}#report", status_code=303)
            if mode in ("credit", "free", "unlimited"):         # из пакета, первая бесплатная и безлимитный аккаунт - без платежа
                res = db.execute(
                    update(Generation)
                    .where(Generation.id == g.id, Generation.status == "draft")
                    .values(status="running", charged=mode)
                )
                if res.rowcount != 1:
                    db.rollback()
                    return RedirectResponse(f"/g/{g.id}", status_code=303)
                if mode == "credit":
                    cres = db.execute(
                        update(User)
                        .where(User.id == u.id, User.credits >= 1)
                        .values(credits=User.credits - 1)
                    )
                    if cres.rowcount != 1:
                        db.rollback()
                        return RedirectResponse(f"/g/{g.id}", status_code=303)
                crm.log(db, "pay_start", user_id=u.id, request=request, commit=False, generation=g.id, mode=mode)
                db.commit()
                runner.submit(g.id, gen_dir(g.id), g.title)
                return RedirectResponse(f"/g/{g.id}", status_code=303)
            crm.log(db, "pay_start", user_id=u.id, request=request, commit=False, generation=g.id, mode=mode)
            p = Payment(user_id=u.id, kind="generation", generation_id=g.id, amount_rub=st.price_generation_rub, provider=st.payment_provider)
            db.add(p)
            db.flush()
            url = get_provider(st.payment_provider).create(
                p, f"{_site_origin(request)}/g/{g.id}", f"Генерация геометрии №{g.id}", customer_email=u.email
            )
            db.commit()
            return RedirectResponse(url, status_code=303)

    @app.get("/g/{gid}/files/{name:path}")
    def download(request: Request, gid: int, name: str):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g or g.status != "done":
                return HTMLResponse("Недоступно", status_code=404)
            if name not in _files(g.id):                       # только файлы из списка результата (без выхода из папки)
                return HTMLResponse("Не найдено", status_code=404)
            return FileResponse(gen_dir(g.id) / "result" / name, filename=Path(name).name)

    @app.get("/g/{gid}/status")
    def generation_status(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return JSONResponse({"error": "not found"}, status_code=404)
            pv = gen_dir(g.id) / "preview"
            return JSONResponse({"status": g.status, "preview": preview_ready(g.id),
                                 "preview_error": (pv / "error.txt").read_text(encoding="utf-8")[:300] if (pv / "error.txt").exists() else ""})

    @app.get("/g/{gid}/structure.json")
    def structure_json(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            p = gen_dir(g.id) / "structure.json" if g else None
            if not u or not g or not p.exists():
                return HTMLResponse("Не найдено", status_code=404)
            from .preview_cache import cache_headers
            headers = cache_headers(p)
            if request.headers.get("if-none-match") == headers["ETag"]:
                return Response(status_code=304, headers=headers)
            return FileResponse(p, media_type="application/json", headers=headers)

    @app.get("/g/{gid}/viewer.json")
    def viewer_json(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            p = gen_dir(g.id) / "preview" / "viewer.json" if g else None
            if not u or not g:
                return HTMLResponse("Не найдено", status_code=404)
            if not p.exists():                                   # генерация создана до появления 3D - строим данные по входному файлу
                try:
                    from ansys_report.geometry import check
                    from ansys_report.geometry.viewer_data import viewer_data
                    res = check.analyze(check.load_project(gen_dir(g.id) / "input.json"))
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(json.dumps(viewer_data(res), separators=(",", ":")), encoding="utf-8")
                except Exception:   # noqa: BLE001
                    return HTMLResponse("Не найдено", status_code=404)
            from .preview_cache import cache_headers
            headers = cache_headers(p)
            if request.headers.get("if-none-match") == headers["ETag"]:
                return Response(status_code=304, headers=headers)
            return FileResponse(p, media_type="application/json", headers=headers)

    @app.get("/g/{gid}/img/{name}")
    def preview_img(request: Request, gid: int, name: str):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g or not re.fullmatch(r"prev_points\.png|prev_surface\.png|prev_unfold\.png|dent\d{1,3}\.png", name):
                return HTMLResponse("Не найдено", status_code=404)
            p = gen_dir(g.id) / "preview" / name
            if not p.exists():
                return HTMLResponse("Не найдено", status_code=404)
            from .preview_cache import cache_headers
            headers = cache_headers(p)
            if request.headers.get("if-none-match") == headers["ETag"]:
                return Response(status_code=304, headers=headers)
            return FileResponse(p, headers=headers)

    @app.get("/g/{gid}/all.zip")
    def download_zip(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g or g.status != "done":
                return HTMLResponse("Недоступно", status_code=404)
            crm.log(db, "download", user_id=u.id, request=request, generation=g.id)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for n in _files(g.id):
                    z.write(gen_dir(g.id) / "result" / n, n)
            return Response(buf.getvalue(), media_type="application/zip",
                            headers={"Content-Disposition": f'attachment; filename="geometry_{g.id}.zip"'})

    # --- обмен с расчётным воркером (Ansys на сервере владельца) ---
    import hmac
    import hashlib

    def agent_token(gid: int) -> str:
        return hmac.new(st.secret_key.encode(), f"agent:{gid}".encode(), hashlib.sha256).hexdigest()[:40]

    def agent_ok(gid: int, t: str) -> Generation | None:
        if not t or not hmac.compare_digest(t, agent_token(gid)):
            return None
        with Session() as db:
            g = db.get(Generation, gid)
            return g if g and g.status == "done" else None

    def agent_dir(gid: int) -> Path:
        d = gen_dir(gid) / "agent"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def agent_state(gid: int) -> dict:
        f = gen_dir(gid) / "agent" / "status.json"
        try:
            state = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"stage": "idle", "message": ""}
        except (OSError, ValueError):
            state = {"stage": "idle", "message": ""}
        fd = gen_dir(gid) / "agent" / "files"
        state["files"] = sorted(x.name for x in fd.iterdir()) if fd.exists() else []
        return state

    @app.get("/agent/{gid}/package.zip")
    def agent_package(gid: int, t: str = ""):
        if not agent_ok(gid, t):
            return HTMLResponse("Недоступно", status_code=404)
        root = gen_dir(gid) / "result" / "ansys_model"
        if not root.exists():
            return HTMLResponse("Пакета нет", status_code=404)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(root.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(root).as_posix())
        return Response(buf.getvalue(), media_type="application/zip")

    @app.post("/agent/{gid}/status")
    async def agent_status_set(request: Request, gid: int, t: str = ""):
        if not agent_ok(gid, t):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        body = await request.json()
        rec = {"stage": str(body.get("stage", ""))[:30], "message": str(body.get("message", ""))[:500], "updated": time.time()}
        prev_state = agent_state(gid)
        prev = prev_state.get("stage")
        notify: tuple[str, str, str] | None = None
        refunded = False
        with Session() as db:
            g = db.get(Generation, gid)
            if rec["stage"] != prev:                                  # CRM: только смена этапа расчёта
                kind = {"done": "job_done", "error": "job_error"}.get(rec["stage"], "agent")
                crm.log(db, kind, user_id=g.user_id if g else None, commit=False, generation=gid, stage=rec["stage"], error=rec["message"] if kind == "job_error" else "")
            if rec["stage"] == "error":
                refunded = _refund_generation_credit(db, gid)
            _write_agent_status(gid, rec, db)
            if rec["stage"] != prev and rec["stage"] in ("done", "error") and g:
                u = db.get(User, g.user_id)
                if u and u.email:
                    origin = _site_origin(request)
                    page_url = f"{origin}/g/{gid}"
                    title = g.title or f"заказ №{gid}"
                    if rec["stage"] == "done":
                        from urllib.parse import quote
                        lines = [f"Здравствуйте!\n\nТехнический отчёт по заказу №{gid} ({title}) готов.\n",
                                 f"Страница заказа: {page_url}"]
                        ready = [fn for fn in (prev_state.get("files") or []) if fn.lower().endswith((".docx", ".pdf", ".xlsx"))]
                        if ready:
                            lines.append("\nПрямые ссылки для скачивания:")
                            for fn in ready:
                                fl = fn.lower()
                                lbl = "Word" if fl.endswith(".docx") else ("PDF" if fl.endswith(".pdf") else "Excel")
                                lines.append(f"- {lbl} ({fn}): {origin}/g/{gid}/agent-files/{quote(fn)}")
                        lines.append("\nANSYS REPORT")
                        notify = (u.email, f"Технический отчёт готов (заказ №{gid}) — ANSYS REPORT", "\n".join(lines))
                    else:
                        refund_line = (
                            "Списанная генерация возвращена на ваш счёт в личном кабинете."
                            if refunded else
                            "Если с вашего пакета была списана генерация, она автоматически возвращается на счёт."
                        )
                        err_text = (
                            f"Здравствуйте!\n\nК сожалению, расчёт по заказу №{gid} ({title}) не завершился.\n"
                            f"Мы уже получили уведомление и передали его инженерам.\n\n"
                            f"{refund_line}\n\nСтраница заказа: {page_url}\n\nANSYS REPORT"
                        )
                        notify = (u.email, f"Расчёт по заказу №{gid} не завершился — ANSYS REPORT", err_text)
            db.commit()
        if notify:
            mailer.send(*notify)
        return JSONResponse({"ok": True})

    @app.post("/agent/{gid}/upload")
    async def agent_upload(gid: int, t: str = "", file: UploadFile = File(...)):
        if not agent_ok(gid, t):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        name = Path(file.filename or "file").name
        if Path(name).suffix.lower() not in {".docx", ".xlsx", ".pdf", ".txt", ".csv", ".json", ".png"}:
            return JSONResponse({"error": "тип файла не разрешён"}, status_code=400)
        data = await file.read(100 * 1024 * 1024 + 1)
        if len(data) > 100 * 1024 * 1024:
            return JSONResponse({"error": "файл слишком большой"}, status_code=400)
        fd = agent_dir(gid) / "files"
        fd.mkdir(exist_ok=True)
        (fd / name).write_bytes(data)
        return JSONResponse({"ok": True})

    # --- расчётный сервер (Ansys у нас): берёт заказы из очереди, дальше работает как помощник (package.zip, status, upload) ---
    STALE_S = 4 * 3600                          # расчёт завис/сервер перезапускался - заказ возвращается в очередь

    def worker_ok(request: Request) -> bool:
        auth = request.headers.get("authorization", "")
        tok = auth[7:] if auth.lower().startswith("bearer ") else ""
        return bool(tok) and hmac.compare_digest(tok, st.worker_token)

    def queue(db) -> list[int]:
        out = []
        for (gid,) in db.execute(select(Generation.id).where(Generation.status == "done").order_by(Generation.id)).all():
            f = gen_dir(gid) / "agent" / "status.json"
            if not f.exists():
                continue
            try:
                a = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if a.get("stage") == "queued" or (a.get("stage") in ("taken", "download", "build", "solve", "upload") and time.time() - a.get("updated", 0) > STALE_S):
                out.append(gid)
        return out

    @app.post("/worker/next")
    def worker_next(request: Request):
        """Следующий заказ для расчётного сервера: {gid, t} или 204 (очередь пуста)."""
        if not worker_ok(request):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        with _queue_lock():
            with Session() as db:
                q = queue(db)
                if not q:
                    return Response(status_code=204)
                gid = q[0]
                _write_agent_status(gid, {"stage": "taken", "message": "", "updated": time.time()}, db)
                db.commit()
        return JSONResponse({"gid": gid, "t": agent_token(gid)})

    @app.get("/g/{gid}/agent.json")
    def agent_state_json(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return JSONResponse({"error": "not found"}, status_code=404)
        a = agent_state(gid)
        if a.get("stage") == "queued":
            with Session() as db:
                q = queue(db)
            a["ahead"] = q.index(gid) if gid in q else 0          # сколько заказов впереди в очереди
        return JSONResponse(a)

    @app.get("/g/{gid}/agent-files/{name}")
    def agent_file(request: Request, gid: int, name: str):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u or not g:
                return HTMLResponse("Не найдено", status_code=404)
        f = gen_dir(gid) / "agent" / "files" / Path(name).name
        if not f.exists():
            return HTMLResponse("Не найдено", status_code=404)
        return FileResponse(f, filename=f.name)

    # --- оплата ---
    @app.get("/pay/fake/{pid}", response_class=HTMLResponse)
    def fake_pay_page(request: Request, pid: int):
        if st.payment_provider != "fake":
            return HTMLResponse("Не найдено", status_code=404)
        with Session() as db:
            u = current_user(request, db)
            p = db.get(Payment, pid)
            if not u or not p or p.user_id != u.id:
                return HTMLResponse("Не найдено", status_code=404)
            return render(request, "fakepay.html", u, p=p)

    @app.post("/pay/fake/{pid}")
    def fake_pay_confirm(request: Request, pid: int, csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad or st.payment_provider != "fake":
            return bad or HTMLResponse("Не найдено", status_code=404)
        with Session() as db:
            u = current_user(request, db)
            p = db.get(Payment, pid)
            if not u or not p or p.user_id != u.id:
                return HTMLResponse("Не найдено", status_code=404)
            back = _apply_payment(db, p)
            return RedirectResponse(back, status_code=303)

    def _apply_payment(db, p: Payment) -> str:
        applied = settle(db, p)
        if applied:
            if p.provider == "fake" and not p.method:
                p.method = "fake"
            crm.log(db, "paid", user_id=p.user_id, commit=False, payment=p.id, amount=p.amount_rub, provider=p.provider, method=p.method,
                    what=("пакет %s" % p.qty) if p.kind == "pack" else "генерация №%s" % p.generation_id)
        db.commit()
        if p.kind == "generation" and p.generation_id:
            g = db.get(Generation, p.generation_id)
            if applied and g and g.status == "paid":
                start_job(db, g)
            return f"/g/{p.generation_id}"
        return "/packs"

    def reconcile(user_id: int | None = None) -> int:
        """Сверка ожидающих платежей с провайдером (на случай, если уведомление не дошло: сервер был выключен, сбой сети).
        Вызывается при открытии страниц пользователя, фоновым процессом и при каждом уведомлении."""
        n = 0
        with Session() as db:
            q = select(Payment).where(Payment.status == "pending", Payment.provider != "fake")
            if user_id:
                q = q.where(Payment.user_id == user_id)
            for p in db.scalars(q).all():
                if not p.provider_id:
                    continue
                try:
                    prov = get_provider(p.provider)
                    verdict = prov.verify(p.provider_id)
                except Exception:   # noqa: BLE001  (провайдер недоступен - попробуем в следующий раз)
                    continue
                if getattr(prov, "last_method", ""):
                    p.method = prov.last_method
                if verdict == "paid":
                    _apply_payment(db, p)
                    n += 1
                elif verdict == "canceled" or (now() - p.created).days >= 3:
                    p.status = "canceled"
                    db.commit()
        return n
    app.state.reconcile = reconcile

    def start_reconciler(interval_s: float = 120.0):
        import threading
        stop = threading.Event()

        def loop():
            while not stop.wait(interval_s):
                try:
                    reconcile()
                except Exception:   # noqa: BLE001
                    pass
        threading.Thread(target=loop, daemon=True, name="payments-reconciler").start()
        return stop
    app.state.start_reconciler = start_reconciler

    def start_crm_sync(interval_s: float = 10.0):
        """Фоновая отправка событий в CRM (если ASR_CRM_URL и ASR_CRM_TOKEN заданы)."""
        import threading
        from .crm_sync import push
        stop = threading.Event()

        def loop():
            while not stop.wait(interval_s):
                try:
                    push(Session, st.crm_url, st.crm_token)
                except Exception:   # noqa: BLE001
                    pass
        if st.crm_url and st.crm_token:
            threading.Thread(target=loop, daemon=True, name="crm-sync").start()
        return stop
    app.state.start_crm_sync = start_crm_sync

    def start_cleanup(interval_s: float = 6 * 3600):
        """Фоновая очистка устаревших временных файлов (studio, preview, result)."""
        stop = threading.Event()

        def loop():
            while not stop.wait(interval_s):
                try:
                    cleanup_data_dir(Session, st)
                except Exception:   # noqa: BLE001
                    pass
        threading.Thread(target=loop, daemon=True, name="disk-cleanup").start()
        return stop

    app.state.cleanup_disk = lambda dry_run=False: cleanup_data_dir(Session, st, dry_run=dry_run)
    app.state.start_cleanup = start_cleanup

    @app.post("/lead")
    def lead_form(request: Request, csrf: str = Form(""), name: str = Form(""), phone: str = Form(""), email: str = Form(""),
                  company: str = Form(""), message: str = Form(""), website: str = Form("")):
        """Заявка с сайта («Оставить заявку»): в CRM как новый лид. website - поле-ловушка для ботов (люди его не видят)."""
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        phone, email = phone.strip()[:40], email.strip()[:254]
        if website or not (phone or valid_email(email)):
            return RedirectResponse("/?lead=bad#lead", status_code=303)
        if request.session.get("leads", 0) >= 5:
            return RedirectResponse("/?lead=ok#lead", status_code=303)
        request.session["leads"] = request.session.get("leads", 0) + 1
        src = request.session.get("src") or {}
        with Session() as db:
            crm.log(db, "lead", user_id=request.session.get("uid"), request=request, path="/", name=name.strip()[:200], phone=phone, email=email,
                    company=company.strip()[:200], message=message.strip()[:2000], form="главная: оставить заявку", page=src.get("landing") or "/",
                    utm_source=src.get("source"), utm_medium=src.get("medium"), utm_campaign=src.get("campaign"), referrer=src.get("referrer"))
        return RedirectResponse("/?lead=ok#lead", status_code=303)

    @app.post("/webhooks/yookassa")
    async def yookassa_webhook(request: Request):
        """Уведомление об оплате. Телу не доверяем: статус перепроверяется запросом к API ЮKassa."""
        try:
            data = await request.json()
            pid = data["object"]["id"]
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False}, status_code=400)
        with Session() as db:
            p = db.scalar(select(Payment).where(Payment.provider == "yookassa", Payment.provider_id == pid))
            if not p:
                return JSONResponse({"ok": True})
            prov = get_provider("yookassa")
            verdict = prov.verify(pid)
            if getattr(prov, "last_method", ""):
                p.method = prov.last_method
            if verdict == "paid":
                _apply_payment(db, p)
            elif verdict == "canceled" and p.status == "pending":
                p.status = "canceled"
                db.commit()
        return JSONResponse({"ok": True})

    # --- пакеты генераций ---
    @app.get("/packs", response_class=HTMLResponse)
    def packs(request: Request):
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/login", status_code=303)
            if app.state.reconcile(u.id):
                db.refresh(u)
            return render(request, "packs.html", u)

    @app.get("/subscription")
    def subscription_moved():
        return RedirectResponse("/packs", status_code=303)

    @app.post("/packs/buy")
    def packs_buy(request: Request, size: str = Form(""), csrf: str = Form("")):
        bad = deny_csrf(request, csrf)
        if bad:
            return bad
        with Session() as db:
            u = current_user(request, db)
            if not u:
                return RedirectResponse("/login", status_code=303)
            n = int(size) if size.isdigit() else 0
            if n not in st.packs:
                return RedirectResponse("/packs", status_code=303)
            p = Payment(user_id=u.id, kind="pack", qty=n, amount_rub=st.packs[n], provider=st.payment_provider)
            crm.log(db, "pack_start", user_id=u.id, request=request, commit=False, qty=n, amount=st.packs[n])
            db.add(p)
            db.flush()
            url = get_provider(st.payment_provider).create(
                p, f"{_site_origin(request)}/packs", f"Пакет {n} генераций", customer_email=u.email
            )
            db.commit()
            return RedirectResponse(url, status_code=303)

    @app.get("/g/{gid}/report", response_class=HTMLResponse)
    def tech_report(request: Request, gid: int):
        with Session() as db:
            u, g = _owned(db, request, gid)
            if not u:
                return RedirectResponse("/login", status_code=303)
            if not g:
                return HTMLResponse("Не найдено", status_code=404)
            agent = agent_state(g.id) if g.status == "done" else None
            has_ansys_pkg = (gen_dir(g.id) / "result" / "ansys_model").exists() if g.status == "done" else False
            report_files: list[tuple[str, str]] = []
            for fn in (agent or {}).get("files") or []:
                fl = fn.lower()
                if fl.endswith(".docx"):
                    report_files.append((fn, "Технический отчёт (Word)"))
                elif fl.endswith(".pdf"):
                    report_files.append((fn, "Технический отчёт (PDF)"))
                elif fl.endswith(".xlsx"):
                    report_files.append((fn, "Таблицы (Excel)"))
            geom_docs = [f for f in (_files(g.id) if g.status == "done" else []) if f.lower().endswith(".docx")]
            return render(
                request, "report.html", u, g=g, agent=agent, has_ansys_pkg=has_ansys_pkg,
                report_files=report_files, geom_docs=geom_docs,
            )

    def recover():
        """После перезапуска сервера: незавершённые расчёты запускаем заново."""
        with Session() as db:
            for g in db.scalars(select(Generation).where(Generation.status.in_(("paid", "running")))).all():
                start_job(db, g)
    app.state.recover = recover
    crm.install(app, Session, current_user, templates, csrf_token, csrf_ok, st)
    return app


def _preview(project: dict) -> dict:
    """Бесплатная проверка замеров: итоги по допускам без файлов (быстро, без записи на диск)."""
    from ansys_report.geometry import check
    r = check.analyze(project)
    wb = max(r["belts"], key=lambda b: b["max_abs"])
    return {"diameter_m": r["diameter_m"], "height_m": r["height_m"], "n_points": r["n_points"], "n_gens": len(r["angles"]),
            "n_belts": len(r["belts"]), "over_a": r["over_a"], "over_b": r["over_b"], "ok_a": r["ok_a"], "ok_b": r["ok_b"],
            "max_abs_mm": round(r["max_abs"], 1), "worst_belt": wb["belt"], "dents": [
                {"id": d["id"], "name": d["name"], "depth_mm": round(d["depth_mm"], 1), "sign": d["sign"], "s_m": round(d["s_m"], 2),
                 "angle": round(d["angle"], 1), "z_m": round(d["z_m"], 2), "width_m": round(d["width_m"], 2),
                 "height_m": round(d["height_m"], 2), "n_points": d["n_points"]} for d in r["dents"]],
            "groups": [{"thickness_mm": g["thickness_mm"], "bottom_m": g["bottom_m"], "top_m": g["top_m"]} for g in r["groups"]],
            "belts": [{"belt": b["belt"], "z_m": round(b["z_m"], 2), "lim_a": round(b["lim_a"], 1), "lim_b": round(b["lim_b"], 1), "max_abs": round(b["max_abs"], 1),
                       "max_gen": b["max_gen"], "over_a": b["over_a"], "over_b": b["over_b"], "n": b["n"]} for b in r["belts"]],
            "worst": [{"belt": w["belt"], "gen": w["gen"], "angle": round(w["angle"], 1), "z_m": round(w["z_m"], 2), "dev": round(w["dev"], 1),
                       "lim_a": round(w["lim_a"], 1), "ratio": round(w["ratio_a"], 2)} for w in r["worst"][:10]],
            "thickness_belts": [round(b["thickness_mm"], 1) for b in r["bands"]]}
