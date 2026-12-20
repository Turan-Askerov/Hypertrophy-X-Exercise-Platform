"""Hypertrophy-X veritabanı bağlantı yöneticisi (SQLite ve PostgreSQL desteği)."""
import logging
import os
import queue
import sqlite3
import threading
import time

try:
    import psycopg
    from psycopg import IntegrityError as PostgreSQLIntegrityError
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None
    PostgreSQLIntegrityError = RuntimeError

from core.config import (
    ADMIN_PASSWORD_PLAIN,
    ADMIN_USERNAME,
    DATABASE_BACKEND,
    DATABASE_URL,
    DB_PATH,
)
from core.security import _hash_password, _verify_password
from postgres_schema import POSTGRES_SCHEMA_STATEMENTS

logger = logging.getLogger("hypertrophy-x")


class PostgreSQLCursor:
    """Mevcut SQLite tarzı ? placeholder kullanan sorguları PostgreSQL'e uyarlar."""

    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, query: str, params=None):
        q = query.replace("?", "%s")
        if "INSERT OR IGNORE INTO" in q:
            q = q.replace("INSERT OR IGNORE INTO", "INSERT INTO")
            if "ON CONFLICT" not in q:
                q = q + " ON CONFLICT DO NOTHING"
        self._cursor.execute(q, params or ())
        return self

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def fetchmany(self, size=500):
        return self._cursor.fetchmany(size)

    @property
    def description(self):
        return self._cursor.description

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def lastrowid(self):
        """PostgreSQL için son eklenen SERIAL / IDENTITY id değerini döndürür."""
        try:
            res = self._cursor.connection.execute("SELECT lastval()").fetchone()
            if res:
                return res[0] if isinstance(res, (tuple, list)) else res.get("lastval")
        except Exception:
            pass
        return getattr(self._cursor, "lastrowid", None)


_PG_POOL_MAX_SIZE = 8
_PG_POOL_MAX_IDLE_SECONDS = 240.0
_pg_pool: queue.LifoQueue = queue.LifoQueue(maxsize=_PG_POOL_MAX_SIZE)
_pg_pool_lock = threading.Lock()


def _close_raw_pg_connection(raw_conn) -> None:
    if raw_conn is None:
        return
    try:
        if not raw_conn.closed:
            raw_conn.close()
    except Exception:
        pass


def _acquire_pg_connection():
    while True:
        try:
            with _pg_pool_lock:
                raw_conn, last_used_ts = _pg_pool.get_nowait()
        except queue.Empty:
            break

        if (
            raw_conn is None
            or raw_conn.closed
            or getattr(raw_conn, "broken", False)
            or (time.monotonic() - last_used_ts) > _PG_POOL_MAX_IDLE_SECONDS
        ):
            _close_raw_pg_connection(raw_conn)
            continue
        return raw_conn

    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=8)


def _release_pg_connection(raw_conn) -> None:
    if raw_conn is None or raw_conn.closed or getattr(raw_conn, "broken", False):
        _close_raw_pg_connection(raw_conn)
        return

    try:
        info = getattr(raw_conn, "info", None)
        if info is not None and info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            raw_conn.rollback()
    except Exception:
        _close_raw_pg_connection(raw_conn)
        return

    try:
        with _pg_pool_lock:
            _pg_pool.put_nowait((raw_conn, time.monotonic()))
    except queue.Full:
        _close_raw_pg_connection(raw_conn)


class PostgreSQLConnection:
    """Uygulamadaki mevcut get_db() sözleşmesini PostgreSQL için korur."""

    def __init__(self, connection, pooled: bool = False):
        self._connection = connection
        self._pooled = pooled
        self._closed = False

    def execute(self, query: str, params=None):
        q = query.replace("?", "%s")
        if "INSERT OR IGNORE INTO" in q:
            q = q.replace("INSERT OR IGNORE INTO", "INSERT INTO")
            if "ON CONFLICT" not in q:
                q = q + " ON CONFLICT DO NOTHING"
        return self._connection.execute(q, params or ())

    def cursor(self):
        return PostgreSQLCursor(self._connection.cursor())

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._pooled:
            _release_pg_connection(self._connection)
        else:
            _close_raw_pg_connection(self._connection)


def get_db():
    if DATABASE_BACKEND == "postgresql":
        if psycopg is None:
            raise RuntimeError("PostgreSQL için psycopg paketi yüklü olmalıdır.")
        return PostgreSQLConnection(_acquire_pg_connection(), pooled=True)

    target_path = os.getenv("DB_PATH", DB_PATH)
    conn = sqlite3.connect(target_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    return conn



def init_db():
    conn = get_db()
    cur = conn.cursor()

    if DATABASE_BACKEND == "postgresql":
        for statement in POSTGRES_SCHEMA_STATEMENTS:
            cur.execute(statement)
    else:
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                email TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL DEFAULT '',
                password_salt TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'athlete',
                is_admin INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                password_changed_at TEXT DEFAULT NULL,
                email_changed_at TEXT DEFAULT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_users_email_lower
                ON users (LOWER(email)) WHERE email != '';

            CREATE TABLE IF NOT EXISTS athlete_profiles (
                user_id INTEGER PRIMARY KEY,
                nickname TEXT NOT NULL DEFAULT '',
                age INTEGER NOT NULL DEFAULT 0,
                gender TEXT NOT NULL DEFAULT 'male',
                height REAL NOT NULL DEFAULT 170.0,
                weight REAL NOT NULL DEFAULT 70.0,
                target_weight REAL DEFAULT NULL,
                fitness_level TEXT NOT NULL DEFAULT 'Beginner',
                goal TEXT NOT NULL DEFAULT 'bulk',
                days_per_week INTEGER NOT NULL DEFAULT 4,
                session_time_mins INTEGER NOT NULL DEFAULT 60,
                stagnation_detected INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS user_avatars (
                user_id INTEGER PRIMARY KEY,
                avatar_data TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS admin_roles (
                user_id INTEGER PRIMARY KEY,
                role_title TEXT NOT NULL DEFAULT 'Sistem Yöneticisi',
                permissions_json TEXT NOT NULL DEFAULT '["all"]',
                last_login TEXT DEFAULT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS training_programs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 0,
                is_disabled INTEGER NOT NULL DEFAULT 0,
                weeks_json TEXT NOT NULL DEFAULT '[]',
                meta_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(user_id, source),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id INTEGER PRIMARY KEY,
                active_program_source TEXT NOT NULL DEFAULT '',
                pr_targets_json TEXT NOT NULL DEFAULT '{}',
                custom_session_types_json TEXT NOT NULL DEFAULT '[]',
                exercise_preferences_json TEXT NOT NULL DEFAULT '{}',
                equipment_preferences_json TEXT NOT NULL DEFAULT '{}',
                notifications_json TEXT NOT NULL DEFAULT '{}',
                extra_json TEXT NOT NULL DEFAULT '{}',
                schema_version INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS expert_profiles (
                user_id INTEGER PRIMARY KEY,
                target_muscles_json TEXT NOT NULL DEFAULT '{}',
                doms_daily_json TEXT NOT NULL DEFAULT '{}',
                gym_equipment_json TEXT NOT NULL DEFAULT '[]',
                injuries_json TEXT NOT NULL DEFAULT '[]',
                rpe_checkins_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS workouts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                session_type TEXT NOT NULL,
                notes TEXT DEFAULT '',
                gym_id TEXT DEFAULT NULL,
                gym_name TEXT DEFAULT '',
                duration_seconds INTEGER NOT NULL DEFAULT 0,
                rest_time_seconds INTEGER NOT NULL DEFAULT 0,
                entry_mode TEXT NOT NULL DEFAULT 'live',
                total_volume REAL NOT NULL DEFAULT 0,
                exercises TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_workouts_user_date
                ON workouts (user_id, date DESC);

            CREATE TABLE IF NOT EXISTS nutrition_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                log_date TEXT NOT NULL,
                calories REAL NOT NULL DEFAULT 0,
                protein REAL NOT NULL DEFAULT 0,
                carbs REAL NOT NULL DEFAULT 0,
                fat REAL NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(user_id, log_date),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS password_resets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                email TEXT NOT NULL,
                code TEXT NOT NULL,
                reset_token TEXT NOT NULL,
                verified_token TEXT DEFAULT NULL,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS security_verifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                payload TEXT NOT NULL,
                code TEXT NOT NULL,
                token TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS pending_registrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                email TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                code TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS ai_chat_sessions (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL DEFAULT 'Yeni Antrenman Analizi',
                provider TEXT NOT NULL DEFAULT 'gemini',
                model TEXT NOT NULL DEFAULT 'gemini-3.5-flash-lite',
                is_pinned INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS ai_chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                structured_payload TEXT DEFAULT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (session_id) REFERENCES ai_chat_sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_ai_chat_sessions_user_updated
                ON ai_chat_sessions (user_id, updated_at DESC);

            CREATE INDEX IF NOT EXISTS idx_ai_chat_messages_session_id
                ON ai_chat_messages (session_id, id ASC);

            CREATE TABLE IF NOT EXISTS ai_coach_memory_settings (
                user_id INTEGER PRIMARY KEY,
                memory_enabled INTEGER NOT NULL DEFAULT 1,
                personal_profile_notes TEXT NOT NULL DEFAULT '',
                coach_instructions TEXT NOT NULL DEFAULT '',
                explanation_level TEXT NOT NULL DEFAULT 'simple',
                coach_tone TEXT NOT NULL DEFAULT 'supportive',
                athlete_profile_json TEXT NOT NULL DEFAULT '{}',
                analysis_range TEXT NOT NULL DEFAULT '3months',
                include_health INTEGER NOT NULL DEFAULT 1,
                include_nutrition INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS ai_coach_memories (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                category TEXT NOT NULL DEFAULT 'preference',
                exercise_name TEXT NOT NULL DEFAULT '',
                muscle_group TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL,
                effective_from TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'auto',
                source_session_id TEXT DEFAULT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (source_session_id) REFERENCES ai_chat_sessions(id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_ai_coach_memories_user_status
                ON ai_coach_memories (user_id, status, updated_at DESC);

            CREATE TABLE IF NOT EXISTS body_measurement_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                recorded_date TEXT NOT NULL,
                weight_kg REAL NOT NULL,
                height_cm REAL DEFAULT NULL,
                bmi REAL DEFAULT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(user_id, recorded_date),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                user_email TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT '',
                message TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                attachment_data TEXT DEFAULT NULL,
                attachment_name TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                admin_note TEXT NOT NULL DEFAULT '',
                email_sent INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_support_tickets_status_created
                ON support_tickets (status, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_support_tickets_user_created
                ON support_tickets (user_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS ai_coach_daily_usage (
                user_id INTEGER NOT NULL,
                usage_date TEXT NOT NULL,
                message_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                PRIMARY KEY (user_id, usage_date),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
        """)

        # Geriye dönük güvenli indeks temizliği ve eksik sütun eklemeleri (tekrarlı sütun eklemez)
        for statement in (
            "DROP INDEX IF EXISTS idx_body_measurement_logs_user_date",
            "DROP INDEX IF EXISTS idx_pending_registrations_token",
            "ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'athlete'",
            "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN password_changed_at TEXT DEFAULT NULL",
            "ALTER TABLE users ADD COLUMN email_changed_at TEXT DEFAULT NULL",
            "ALTER TABLE workouts ADD COLUMN gym_id TEXT DEFAULT NULL",
            "ALTER TABLE workouts ADD COLUMN gym_name TEXT DEFAULT ''",
            "ALTER TABLE workouts ADD COLUMN duration_seconds INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE workouts ADD COLUMN rest_time_seconds INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE workouts ADD COLUMN entry_mode TEXT NOT NULL DEFAULT 'live'",
            "ALTER TABLE expert_profiles ADD COLUMN rpe_checkins_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE password_resets ADD COLUMN failed_attempts INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE ai_chat_sessions ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE ai_coach_memory_settings ADD COLUMN explanation_level TEXT NOT NULL DEFAULT 'simple'",
            "ALTER TABLE ai_coach_memory_settings ADD COLUMN coach_tone TEXT NOT NULL DEFAULT 'supportive'",
            "ALTER TABLE ai_coach_memory_settings ADD COLUMN athlete_profile_json TEXT NOT NULL DEFAULT '{}'",
            "ALTER TABLE ai_coach_memory_settings ADD COLUMN analysis_range TEXT NOT NULL DEFAULT '3months'",
            "ALTER TABLE ai_coach_memory_settings ADD COLUMN include_health INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE ai_coach_memory_settings ADD COLUMN include_nutrition INTEGER NOT NULL DEFAULT 1",
        ):
            try:
                cur.execute(statement)
            except sqlite3.OperationalError:
                pass

    conn.commit()

    # Admin hesabı env parolasını otorite kabul eder; parola ve rol zaten eşleşiyorsa hash yenilenmez
    admin_row = cur.execute(
        "SELECT id, password_hash, password_salt, role, is_admin FROM users WHERE username = ?",
        (ADMIN_USERNAME,),
    ).fetchone()
    if not admin_row:
        admin_hash = _hash_password(ADMIN_PASSWORD_PLAIN)
        cur.execute(
            "INSERT INTO users (username, password_hash, password_salt, role, is_active, is_admin) "
            "VALUES (?, ?, '', 'admin', 1, 1)",
            (ADMIN_USERNAME, admin_hash),
        )
    else:
        existing_hash = str(admin_row["password_hash"] if isinstance(admin_row, (dict, sqlite3.Row)) else admin_row[1] or "")
        existing_salt = str(admin_row["password_salt"] if isinstance(admin_row, (dict, sqlite3.Row)) else admin_row[2] or "")
        existing_role = str(admin_row["role"] if isinstance(admin_row, (dict, sqlite3.Row)) else admin_row[3] or "")
        existing_is_admin = bool(admin_row["is_admin"] if isinstance(admin_row, (dict, sqlite3.Row)) else admin_row[4])
        password_matches = bool(existing_hash) and _verify_password(
            ADMIN_PASSWORD_PLAIN, existing_hash, existing_salt
        )
        if not password_matches or existing_role != "admin" or not existing_is_admin:
            admin_hash = _hash_password(ADMIN_PASSWORD_PLAIN)
            cur.execute(
                "UPDATE users SET role = 'admin', is_admin = 1, password_hash = ?, password_salt = '' WHERE username = ?",
                (admin_hash, ADMIN_USERNAME),
            )
    conn.commit()

    # Sporcu ve Admin profillerini senkronize et (yalnızca eksik user_id satırları açılır)
    try:
        if DATABASE_BACKEND == "postgresql":
            cur.execute("""
                INSERT INTO athlete_profiles (user_id)
                SELECT id FROM users
                WHERE (is_admin = 0 AND username != %s)
                ON CONFLICT (user_id) DO NOTHING
            """, (ADMIN_USERNAME,))
        else:
            cur.execute("""
                INSERT OR IGNORE INTO athlete_profiles (user_id)
                SELECT id FROM users
                WHERE (is_admin = 0 AND username != ?)
            """, (ADMIN_USERNAME,))
        conn.commit()
    except Exception as e:
        logger.warning(f"Sporcu/Admin profil ayrıştırma migrasyonu uyarısı: {e}")
    finally:
        conn.close()
