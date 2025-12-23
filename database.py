import sqlite3
import contextlib
from typing import List, Optional, Dict, Any

class NotesDatabase:
    def __init__(self, db_path: str = "notes.db"):
        self.db_path = db_path
        self._create_table()

    @contextlib.contextmanager
    def _get_connection(self):
        """Контекстный менеджер для безопасного закрытия соединения."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _create_table(self):
        """
        Создаёт таблицы users/notes и выполняет миграции для старой схемы notes.
        """
        with self._get_connection() as conn:
            cur = conn.cursor()

            # 1) users
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    name TEXT,
                    provider TEXT NOT NULL DEFAULT 'google',
                    created_at TEXT DEFAULT (datetime('now', 'localtime'))
                )
            """)

            # 2) notes (создаём в новой схеме, если таблицы ещё нет)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    title TEXT NOT NULL,
                    text TEXT,
                    timestamp TEXT DEFAULT (datetime('now', 'localtime')),
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)

            # 3) миграция: если notes была старой версии (без user_id) — добавим колонку
            cur.execute("PRAGMA table_info(notes)")
            cols = [row["name"] for row in cur.fetchall()]
            if "user_id" not in cols:
                cur.execute("ALTER TABLE notes ADD COLUMN user_id INTEGER")

            # 4) индексы (ускоряют выборки)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_notes_user_ts ON notes(user_id, timestamp)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_notes_user_title ON notes(user_id, title)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_notes_user_text ON notes(user_id, text)")

            # 5) если есть старые заметки без user_id — привяжем их к "legacy" пользователю
            legacy_user_id = self._ensure_legacy_user(cur)
            cur.execute("UPDATE notes SET user_id = ? WHERE user_id IS NULL", (legacy_user_id,))

            conn.commit()

    def _ensure_legacy_user(self, cur: sqlite3.Cursor) -> int:
        """
        Создаёт пользователя для старых заметок, если он ещё не создан.
        Возвращает его id.
        """
        cur.execute("SELECT id FROM users WHERE email = ?", ("legacy@local",))
        row = cur.fetchone()
        if row:
            return int(row["id"])

        cur.execute(
            "INSERT INTO users (email, name, provider) VALUES (?, ?, ?)",
            ("legacy@local", "Legacy", "local")
        )
        return int(cur.lastrowid)

    # -------------------- Users --------------------

    def get_or_create_user(self, email: str, name: Optional[str] = None) -> Dict[str, Any]:
        """
        Находит пользователя по email или создаёт нового.
        Возвращает словарь вида {"id": ..., "email": ..., "name": ...}
        """
        email = (email or "").strip().lower()
        if not email:
            raise ValueError("email is required")

        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT id, email, name FROM users WHERE email = ?", (email,))
            row = cur.fetchone()
            if row:
                return dict(row)

            cur.execute(
                "INSERT INTO users (email, name, provider) VALUES (?, ?, ?)",
                (email, name, "google")
            )
            conn.commit()

            user_id = int(cur.lastrowid)
            return {"id": user_id, "email": email, "name": name}

    def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT id, email, name FROM users WHERE id = ?", (user_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    # -------------------- Notes --------------------

    def create_note(self, user_id: int, title: str, text: str) -> int:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO notes (user_id, title, text) VALUES (?, ?, ?)",
                (user_id, title, text)
            )
            conn.commit()
            return int(cur.lastrowid)

    def get_all_notes(self, user_id: int) -> List[dict]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, title, text, timestamp
                FROM notes
                WHERE user_id = ?
                ORDER BY timestamp DESC
                """,
                (user_id,)
            )
            return [dict(row) for row in cur.fetchall()]

    def get_note_by_id(self, user_id: int, note_id: int) -> Optional[dict]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, title, text, timestamp
                FROM notes
                WHERE id = ? AND user_id = ?
                """,
                (note_id, user_id)
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def update_note(self, user_id: int, note_id: int, title: str, text: str) -> bool:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE notes
                SET title = ?, text = ?
                WHERE id = ? AND user_id = ?
                """,
                (title, text, note_id, user_id)
            )
            conn.commit()
            return cur.rowcount > 0

    def delete_note(self, user_id: int, note_id: int) -> bool:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "DELETE FROM notes WHERE id = ? AND user_id = ?",
                (note_id, user_id)
            )
            conn.commit()
            return cur.rowcount > 0

    def search_notes(self, user_id: int, keyword: str) -> List[dict]:
        """Поиск по вхождению слова в заголовок или текст (только для конкретного user_id)."""
        kw = (keyword or "").strip()
        if not kw:
            return []

        with self._get_connection() as conn:
            cur = conn.cursor()
            search_pattern = f"%{kw}%"
            cur.execute(
                """
                SELECT id, title, text, timestamp
                FROM notes
                WHERE user_id = ?
                  AND (title LIKE ? OR text LIKE ?)
                ORDER BY timestamp DESC
                """,
                (user_id, search_pattern, search_pattern)
            )
            return [dict(row) for row in cur.fetchall()]
