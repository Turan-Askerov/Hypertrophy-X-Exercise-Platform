"""Veritabanı aktarım, yedekleme ve SQLite <-> PostgreSQL senkronizasyon servisleri (16 tablo)."""
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.config import BACKEND_DIR, DATABASE_BACKEND, DB_PATH
from models.schemas import AdminMigrateRequest

logger = logging.getLogger("hypertrophy-x")

ALL_SYNC_TABLES: tuple[str, ...] = (
    "users",
    "athlete_profiles",
    "user_avatars",
    "admin_roles",
    "training_programs",
    "user_preferences",
    "expert_profiles",
    "workouts",
    "nutrition_logs",
    "body_measurement_logs",
    "ai_chat_sessions",
    "ai_chat_messages",
    "ai_coach_memory_settings",
    "ai_coach_memories",
    "ai_coach_daily_usage",
    "support_tickets",
)

TABLE_LABELS: Dict[str, str] = {
    "users": "Kullanıcı Hesapları",
    "athlete_profiles": "Sporcu Profilleri",
    "user_avatars": "Profil Fotoğrafları",
    "admin_roles": "Yönetici Rolleri",
    "training_programs": "Antrenman Programları",
    "user_preferences": "Kullanıcı Tercihleri",
    "expert_profiles": "Uzman Sistemi Verileri",
    "workouts": "Antrenman Kayıtları",
    "nutrition_logs": "Günlük Beslenme Kayıtları",
    "body_measurement_logs": "Vücut Ölçümleri",
    "ai_chat_sessions": "AI Sohbet Oturumları",
    "ai_chat_messages": "AI Sohbet Mesajları",
    "ai_coach_memory_settings": "AI Kişisel Ayarları",
    "ai_coach_memories": "AI Hafıza Kayıtları",
    "ai_coach_daily_usage": "AI Günlük Kullanım Kotası",
    "support_tickets": "Destek Talepleri",
}


def resolve_migration_database_url(input_url: Optional[str] = None) -> str:
    """Aktarım ve eşitleme için PostgreSQL bağlantı adresini güvenli ve dinamik olarak çözümler."""
    clean_input = (input_url or "").strip()
    is_placeholder = (
        not clean_input
        or "***" in clean_input
        or "ep-xyz.neon.tech" in clean_input
        or "user:password@" in clean_input
    )
    if not is_placeholder:
        return clean_input

    env_mig = os.environ.get("MIGRATION_DATABASE_URL", "").strip()
    if env_mig and env_mig.startswith(("postgres://", "postgresql://")):
        return env_mig

    env_db = os.environ.get("DATABASE_URL", "").strip()
    if env_db and env_db.startswith(("postgres://", "postgresql://")):
        return env_db

    env_file = Path(BACKEND_DIR) / ".env"
    if env_file.is_file():
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("MIGRATION_DATABASE_URL="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val.startswith(("postgres://", "postgresql://")):
                            return val
                    elif line.startswith("DATABASE_URL="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val.startswith(("postgres://", "postgresql://")):
                            return val
                    elif "neon.tech" in line and (
                        line.startswith("# postgresql://") or line.startswith("# postgres://")
                    ):
                        val = line.lstrip("#").strip()
                        if val.startswith(("postgres://", "postgresql://")):
                            return val
        except Exception:
            pass

    return ""


def mask_database_url(url: str) -> str:
    """Şifreyi gizleyerek arayüze güvenli biçimde sunar."""
    if not url:
        return ""
    try:
        import re
        return re.sub(r":([^@]+)@", r":***@", url)
    except Exception:
        return url


def _format_pg_error(raw_err: str) -> str:
    low_err = raw_err.lower()
    if "password authentication failed" in low_err:
        return (
            "PostgreSQL kimlik doğrulama hatası: Şifre veya kullanıcı adı geçersiz. "
            "Lütfen Neon Tech panelinden güncel connection string ve şifrenizi kontrol edin."
        )
    if (
        "network is unreachable" in low_err
        or "connection refused" in low_err
        or "could not connect" in low_err
    ):
        return (
            "PostgreSQL sunucusuna ağ üzerinden ulaşılamadı. "
            "Lütfen sunucu adresini ve internet bağlantınızı kontrol edin."
        )
    if "timeout" in low_err:
        return "PostgreSQL bağlantısı zaman aşımına uğradı. Sunucu yanıt vermedi."
    return raw_err


def run_sqlite_to_postgres_migration(data: AdminMigrateRequest) -> Dict[str, Any]:
    """SQLite'taki tüm 16 tabloyu PostgreSQL'e güvenle aktarır ve detaylarıyla raporlar."""
    db_url = resolve_migration_database_url(data.database_url)
    if not db_url:
        raise HTTPException(
            status_code=400,
            detail="Hedef PostgreSQL bağlantı adresi (.env içindeki MIGRATION_DATABASE_URL veya DATABASE_URL) bulunamadı.",
        )
    if not db_url.startswith(("postgres://", "postgresql://")):
        raise HTTPException(
            status_code=400,
            detail="Geçersiz PostgreSQL bağlantı şeması (postgres:// veya postgresql:// ile başlamalıdır).",
        )

    try:
        import psycopg  # noqa: F401
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail="psycopg paketi kurulu değil. 'pip install psycopg[binary]' gereklidir.",
        )

    sqlite_path = Path(DB_PATH).resolve()
    if not sqlite_path.is_file():
        if DATABASE_BACKEND == "postgresql":
            return {
                "success": True,
                "already_cloud": True,
                "message": (
                    "Sistem şu anda doğrudan Bulut PostgreSQL veritabanı üzerinde çalışmaktadır. "
                    "Yerel SQLite dosyası bulunmadığı için aktarım gerekmemektedir."
                ),
                "logs": [
                    "[INFO] Uygulama PostgreSQL modunda çalışıyor, yerel SQLite aktarımına gerek yoktur."
                ],
            }
        raise HTTPException(status_code=404, detail=f"Kaynak SQLite dosyası bulunamadı: {sqlite_path}")

    import migrate_sqlite_to_postgres as m_sq2pg

    logs: List[str] = []
    table_reports: List[Dict[str, Any]] = []
    snap = m_sq2pg.read_sqlite_snapshot(sqlite_path)
    source_counts = {tbl: len(snap.get(tbl, [])) for tbl in ALL_SYNC_TABLES}
    details = m_sq2pg.build_table_details(snap)

    logs.append(f"[INFO] Kaynak SQLite tarandı: {len(ALL_SYNC_TABLES)} normalize tablo hazır.")

    if data.dry_run:
        for tbl in ALL_SYNC_TABLES:
            label = TABLE_LABELS.get(tbl, tbl)
            detail = details.get(tbl, "")
            logs.append(f"[TABLE] {tbl} ({label}) — {detail}")
            table_reports.append({
                "table": tbl,
                "label": label,
                "source_count": source_counts[tbl],
                "inserted": 0,
                "updated": 0,
                "unchanged": source_counts[tbl],
                "total": source_counts[tbl],
                "detail": detail,
            })
        logs.append(
            f"[INFO] Oku modu tamamlandı ({len(ALL_SYNC_TABLES)}/16 tablo denetlendi). "
            "PostgreSQL'e hiçbir kayıt yazılmadı."
        )
        return {
            "success": True,
            "dry_run": True,
            "tables": list(ALL_SYNC_TABLES),
            "table_reports": table_reports,
            "logs": logs,
            "source_counts": {
                **source_counts,
                "profiles": source_counts.get("expert_profiles", 0),
            },
        }

    migration_key = "hypertrophy-x-v4.1"
    try:
        summary, totals = m_sq2pg.merge_sqlite_to_postgres(
            sqlite_path=sqlite_path,
            database_url=db_url,
            migration_key=migration_key,
        )
        summary["profiles"] = summary.get(
            "expert_profiles", {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0}
        )

        total_ins = total_upd = total_same = 0
        for tbl in ALL_SYNC_TABLES:
            st = summary.get(
                tbl, {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0}
            )
            label = TABLE_LABELS.get(tbl, tbl)
            detail = details.get(tbl, "")
            skip_txt = f", skip={st['skipped_orphan']}" if st.get("skipped_orphan") else ""
            total_ins += int(st["inserted"])
            total_upd += int(st["updated"])
            total_same += int(st["unchanged"])
            logs.append(
                f"[SYNC] {tbl} ({label}): +{st['inserted']} eklendi, ~{st['updated']} değiştirildi, "
                f"={st['unchanged']} eşleşti{skip_txt} | Neon toplam: {totals.get(tbl, 0)} — {detail}"
            )
            table_reports.append({
                "table": tbl,
                "label": label,
                "source_count": source_counts[tbl],
                "inserted": int(st["inserted"]),
                "updated": int(st["updated"]),
                "unchanged": int(st["unchanged"]),
                "skipped_orphan": int(st.get("skipped_orphan", 0)),
                "total": int(totals.get(tbl, 0)),
                "detail": detail,
            })

        if total_ins == 0 and total_upd == 0:
            logs.append(
                f"[SUCCESS] Tüm {len(ALL_SYNC_TABLES)} tablo birebir eşleşti — "
                f"0 eklendi, 0 değiştirildi (={total_same} kayıt zaten güncel)."
            )
        else:
            logs.append(
                f"[SUCCESS] SQLite ➔ PostgreSQL tamamlandı ({len(ALL_SYNC_TABLES)}/16 tablo | "
                f"+{total_ins} eklendi, ~{total_upd} değiştirildi, ={total_same} eşleşti)."
            )

        return {
            "success": True,
            "dry_run": False,
            "tables": list(ALL_SYNC_TABLES),
            "table_reports": table_reports,
            "summary": summary,
            "target_totals": {
                **totals,
                "profiles": totals.get("expert_profiles", 0),
            },
            "logs": logs,
        }
    except Exception as e:
        friendly_err = f"PostgreSQL aktarımı başarısız: {_format_pg_error(str(e))}"
        logs.append(f"[ERROR] {friendly_err}")
        raise HTTPException(status_code=400, detail=friendly_err)


def run_postgres_to_sqlite_migration(data: AdminMigrateRequest) -> Dict[str, Any]:
    """PostgreSQL'deki tüm 16 tabloyu kullanıcı adı eşlemesiyle yerel SQLite'a çeker."""
    db_url = resolve_migration_database_url(data.database_url)
    if not db_url:
        raise HTTPException(
            status_code=400,
            detail="Hedef PostgreSQL bağlantı adresi (.env içindeki MIGRATION_DATABASE_URL veya DATABASE_URL) bulunamadı.",
        )
    if not db_url.startswith(("postgres://", "postgresql://")):
        raise HTTPException(
            status_code=400,
            detail="Geçersiz PostgreSQL bağlantı şeması (postgres:// veya postgresql:// ile başlamalıdır).",
        )

    try:
        import psycopg  # noqa: F401
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail="psycopg paketi kurulu değil. 'pip install psycopg[binary]' gereklidir.",
        )

    import migrate_postgres_to_sqlite as m_pg2sq

    sqlite_path = Path(DB_PATH).resolve()
    logs: List[str] = [
        f"[INFO] PostgreSQL veritabanına bağlanılıyor ({len(ALL_SYNC_TABLES)} tablo, username eşlemeli)..."
    ]
    table_reports: List[Dict[str, Any]] = []

    try:
        summary, source_totals, target_totals, details = m_pg2sq.pull_postgres_to_sqlite_detailed(
            db_url, sqlite_path
        )
        added_counts = {tbl: int(summary.get(tbl, {}).get("inserted", 0)) for tbl in ALL_SYNC_TABLES}
        total_ins = total_upd = total_same = 0
        for tbl in ALL_SYNC_TABLES:
            st = summary.get(
                tbl, {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0}
            )
            label = TABLE_LABELS.get(tbl, tbl)
            detail = details.get(tbl, "")
            skip_txt = f", skip={st['skipped_orphan']}" if st.get("skipped_orphan") else ""
            total_ins += int(st["inserted"])
            total_upd += int(st["updated"])
            total_same += int(st["unchanged"])
            logs.append(
                f"[SYNC] {tbl} ({label}): +{st['inserted']} eklendi, ~{st['updated']} değiştirildi, "
                f"={st['unchanged']} eşleşti{skip_txt} | Bulut: {source_totals.get(tbl, 0)} ➔ "
                f"SQLite: {target_totals.get(tbl, 0)} — {detail}"
            )
            table_reports.append({
                "table": tbl,
                "label": label,
                "source_count": int(source_totals.get(tbl, 0)),
                "inserted": int(st["inserted"]),
                "updated": int(st["updated"]),
                "unchanged": int(st["unchanged"]),
                "skipped_orphan": int(st.get("skipped_orphan", 0)),
                "total": int(target_totals.get(tbl, 0)),
                "detail": detail,
            })

        if total_ins == 0 and total_upd == 0:
            logs.append(
                f"[SUCCESS] Tüm {len(ALL_SYNC_TABLES)} tablo birebir eşleşti — "
                f"0 eklendi, 0 değiştirildi (={total_same} kayıt zaten güncel)."
            )
        else:
            logs.append(
                f"[SUCCESS] PostgreSQL ➔ SQLite tamamlandı ({len(ALL_SYNC_TABLES)}/16 tablo | "
                f"+{total_ins} eklendi, ~{total_upd} değiştirildi, ={total_same} eşleşti)."
            )

        return {
            "success": True,
            "tables": list(ALL_SYNC_TABLES),
            "table_reports": table_reports,
            "summary": summary,
            "added_counts": added_counts,
            "total_added": total_ins,
            "total_updated": total_upd,
            "total_unchanged": total_same,
            "added_users": added_counts.get("users", 0),
            "added_workouts": added_counts.get("workouts", 0),
            "added_profiles": added_counts.get("expert_profiles", 0),
            "added_athlete_profiles": added_counts.get("athlete_profiles", 0),
            "added_admin_roles": added_counts.get("admin_roles", 0),
            "source_totals": source_totals,
            "target_totals": target_totals,
            "logs": logs,
        }
    except Exception as e:
        friendly_err = f"SQLite aktarımı başarısız: {_format_pg_error(str(e))}"
        logs.append(f"[ERROR] {friendly_err}")
        raise HTTPException(status_code=400, detail=friendly_err)
