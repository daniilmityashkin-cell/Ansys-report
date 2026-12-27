"""Автоочистка старых временных файлов сайта (studio, preview, result) и подсчёт занятого места."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import time
from pathlib import Path

from sqlalchemy import select

from .config import Settings
from .db import make_session_factory
from .models import Generation

ACTIVE_AGENT = {"queued", "taken", "download", "build", "solve", "upload"}


def dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def disk_usage(data_dir: Path) -> dict:
    gen_b = dir_size(data_dir / "generations")
    st_b = dir_size(data_dir / "studio")
    return {"generations_bytes": gen_b, "studio_bytes": st_b, "total_bytes": gen_b + st_b}


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def cleanup_data_dir(Session, st: Settings, dry_run: bool = False, now_ts: float | None = None) -> dict:
    """Удаляет устаревшие временные папки studio, preview, result (и agent/files только если report_retention_days > 0).
    Активные расчёты (paid/running и активные этапы agent) никогда не трогает."""
    now_ts = time.time() if now_ts is None else float(now_ts)
    stats = {
        "studio_dirs": 0,
        "result_dirs": 0,
        "preview_dirs": 0,
        "report_dirs": 0,
        "orphan_dirs": 0,
        "freed_bytes": 0,
        "dry_run": dry_run,
    }

    def _prune(sub: Path, key: str) -> None:
        if not sub.exists():
            return
        stats["freed_bytes"] += dir_size(sub)
        stats[key] += 1
        if not dry_run:
            shutil.rmtree(sub, ignore_errors=True)

    # 1. Временные сборки STEP из студии
    studio_root = st.data_dir / "studio"
    if st.studio_ttl_hours > 0 and studio_root.exists():
        ttl_s = st.studio_ttl_hours * 3600
        for uid_dir in list(studio_root.iterdir()):
            if not uid_dir.is_dir():
                continue
            for tok_dir in list(uid_dir.iterdir()):
                if not tok_dir.is_dir():
                    continue
                sd = _read_json(tok_dir / "state.json")
                updated = 0.0
                try:
                    updated = float(sd.get("updated") or 0.0)
                except (TypeError, ValueError):
                    updated = 0.0
                if sd.get("state") == "running" and now_ts - updated < 3600:
                    continue
                try:
                    ts = updated if updated > 0 else tok_dir.stat().st_mtime
                except OSError:
                    continue
                if now_ts - ts > ttl_s:
                    _prune(tok_dir, "studio_dirs")
            if not dry_run:
                try:
                    if not any(uid_dir.iterdir()):
                        uid_dir.rmdir()
                except OSError:
                    pass

    # 2. Заказы (generations)
    gens_root = st.data_dir / "generations"
    if gens_root.exists():
        with Session() as db:
            rows = db.execute(
                select(
                    Generation.id,
                    Generation.status,
                    Generation.created,
                    Generation.agent_stage,
                    Generation.agent_updated,
                )
            ).all()
        gens = {r.id: r for r in rows}

        for d in list(gens_root.iterdir()):
            if not d.is_dir() or not d.name.isdigit():
                continue
            gid = int(d.name)
            g = gens.get(gid)
            if g is None:
                try:
                    age = now_ts - d.stat().st_mtime
                except OSError:
                    continue
                if age > 3600:
                    _prune(d, "orphan_dirs")
                continue

            status_file = d / "agent" / "status.json"
            disk_state = _read_json(status_file) if status_file.exists() else {}
            disk_stage = str(disk_state.get("stage") or "")
            try:
                disk_updated = float(disk_state.get("updated") or 0.0)
            except (TypeError, ValueError):
                disk_updated = 0.0

            if g.status in ("paid", "running") or (g.agent_stage or "") in ACTIVE_AGENT or disk_stage in ACTIVE_AGENT:
                continue

            try:
                dir_mtime = d.stat().st_mtime
            except OSError:
                continue
            created_ts = g.created.replace(tzinfo=dt.timezone.utc).timestamp() if g.created else dir_mtime
            status_mtime = 0.0
            if status_file.exists():
                try:
                    status_mtime = status_file.stat().st_mtime
                except OSError:
                    status_mtime = 0.0
            last_ts = max(created_ts, float(g.agent_updated or 0.0), disk_updated, status_mtime)

            if g.status == "draft" and st.draft_ttl_days > 0 and (now_ts - last_ts) > st.draft_ttl_days * 86400:
                _prune(d / "preview", "preview_dirs")
            elif g.status in ("done", "error"):
                if st.retention_days > 0 and (now_ts - last_ts) > st.retention_days * 86400:
                    _prune(d / "result", "result_dirs")
                    _prune(d / "preview", "preview_dirs")
                if st.report_retention_days > 0 and (now_ts - last_ts) > st.report_retention_days * 86400:
                    _prune(d / "agent" / "files", "report_dirs")

    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="Очистка устаревших файлов ANSYS REPORT")
    ap.add_argument("--dry-run", action="store_true", help="Показать, что было бы удалено, ничего не удалять")
    args = ap.parse_args()
    st = Settings()
    _, Session = make_session_factory(st.db_url)
    res = cleanup_data_dir(Session, st, dry_run=args.dry_run)
    mb = res["freed_bytes"] / (1024 * 1024)
    mode = "ПРОВЕРКА (без удаления)" if args.dry_run else "ВЫПОЛНЕНО"
    print(
        f"[{mode}] studio={res['studio_dirs']} result={res['result_dirs']} preview={res['preview_dirs']} "
        f"reports={res['report_dirs']} orphan={res['orphan_dirs']} освобождено={mb:.1f} МБ"
    )


if __name__ == "__main__":
    main()
