"""SQLite persistence. Queries are tiny, so they run directly on the event loop."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PENDING = "PENDING"
ACCEPTED = "ACCEPTED"
REJECTED = "REJECTED"
LEFT = "LEFT"  # member left before staff made a decision

ACCEPT = "accept"
REFUSE = "refuse"

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_config (
    guild_id            INTEGER PRIMARY KEY,
    unverified_role_id  INTEGER NOT NULL,
    member_role_id      INTEGER NOT NULL,
    support_role_id     INTEGER NOT NULL,
    channel_id          INTEGER NOT NULL,
    gated_since         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id            INTEGER NOT NULL,
    user_id             INTEGER NOT NULL,
    username            TEXT NOT NULL,
    display_name        TEXT NOT NULL,
    account_created_at  TEXT NOT NULL,
    joined_at           TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING','ACCEPTED','REJECTED','LEFT')),
    created_at          TEXT NOT NULL,
    channel_id          INTEGER,
    message_id          INTEGER,
    handled_by          INTEGER,
    handled_by_name     TEXT,
    decided_at          TEXT,
    claim_action        TEXT,
    claimed_by          INTEGER,
    claimed_by_name     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_per_member
    ON requests (guild_id, user_id) WHERE status = 'PENDING';
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@dataclass(frozen=True)
class GuildConfig:
    guild_id: int
    unverified_role_id: int
    member_role_id: int
    support_role_id: int
    channel_id: int
    gated_since: datetime


@dataclass(frozen=True)
class Request:
    id: int
    guild_id: int
    user_id: int
    username: str
    display_name: str
    account_created_at: datetime
    joined_at: datetime
    status: str
    created_at: datetime
    channel_id: int | None
    message_id: int | None
    handled_by: int | None
    handled_by_name: str | None
    decided_at: datetime | None
    claim_action: str | None
    claimed_by: int | None
    claimed_by_name: str | None


def _request(row: sqlite3.Row) -> Request:
    data = dict(row)
    for key in ("account_created_at", "joined_at", "created_at", "decided_at"):
        data[key] = _dt(data[key])
    return Request(**data)


class Database:
    def __init__(self, path: Path | str):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # Guild configuration -------------------------------------------------

    def get_guild_config(self, guild_id: int) -> GuildConfig | None:
        row = self.conn.execute("SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["gated_since"] = _dt(data["gated_since"])
        return GuildConfig(**data)

    def save_guild_config(
        self, guild_id: int, unverified_id: int, member_id: int, support_id: int, channel_id: int
    ) -> None:
        # gated_since is written once and never moved by later setups.
        self.conn.execute(
            """INSERT INTO guild_config VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (guild_id) DO UPDATE SET
                 unverified_role_id = excluded.unverified_role_id,
                 member_role_id = excluded.member_role_id,
                 support_role_id = excluded.support_role_id,
                 channel_id = excluded.channel_id""",
            (guild_id, unverified_id, member_id, support_id, channel_id, utcnow().isoformat()),
        )

    # Requests ------------------------------------------------------------

    def create_request(
        self,
        guild_id: int,
        user_id: int,
        username: str,
        display_name: str,
        account_created_at: datetime,
        joined_at: datetime,
    ) -> Request:
        cursor = self.conn.execute(
            """INSERT INTO requests (guild_id, user_id, username, display_name,
                                     account_created_at, joined_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                guild_id,
                user_id,
                username,
                display_name,
                account_created_at.isoformat(),
                joined_at.isoformat(),
                utcnow().isoformat(),
            ),
        )
        return self.get_request(cursor.lastrowid)

    def get_request(self, request_id: int) -> Request | None:
        row = self.conn.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
        return _request(row) if row else None

    def _many(self, where: str, params: tuple) -> list[Request]:
        rows = self.conn.execute(f"SELECT * FROM requests WHERE {where}", params).fetchall()
        return [_request(row) for row in rows]

    def pending(self, guild_id: int) -> list[Request]:
        return self._many("guild_id = ? AND status = 'PENDING' ORDER BY id", (guild_id,))

    def pending_for(self, guild_id: int, user_id: int) -> Request | None:
        rows = self._many("guild_id = ? AND user_id = ? AND status = 'PENDING'", (guild_id, user_id))
        return rows[0] if rows else None

    def pending_by_message(self, message_id: int) -> Request | None:
        rows = self._many("message_id = ? AND status = 'PENDING'", (message_id,))
        return rows[0] if rows else None

    def history(self, guild_id: int, user_id: int, limit: int = 5) -> list[Request]:
        return self._many("guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?", (guild_id, user_id, limit))

    def counts(self, guild_id: int) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) FROM requests WHERE guild_id = ? GROUP BY status", (guild_id,)
        ).fetchall()
        return {row[0]: row[1] for row in rows}

    def set_message(self, request_id: int, channel_id: int, message_id: int) -> None:
        self.conn.execute(
            "UPDATE requests SET channel_id = ?, message_id = ? WHERE id = ?",
            (channel_id, message_id, request_id),
        )

    # Decisions -----------------------------------------------------------

    def claim(self, request_id: int, action: str, staff_id: int, staff_name: str) -> bool:
        """Atomically reserve a pending request. Only one caller can win."""
        cursor = self.conn.execute(
            """UPDATE requests SET claim_action = ?, claimed_by = ?, claimed_by_name = ?
               WHERE id = ? AND status = 'PENDING' AND claim_action IS NULL""",
            (action, staff_id, staff_name, request_id),
        )
        return cursor.rowcount == 1

    def release(self, request_id: int) -> None:
        self.conn.execute(
            """UPDATE requests SET claim_action = NULL, claimed_by = NULL, claimed_by_name = NULL
               WHERE id = ? AND status = 'PENDING'""",
            (request_id,),
        )

    def finalize(
        self, request_id: int, status: str, staff_id: int | None = None, staff_name: str | None = None
    ) -> bool:
        cursor = self.conn.execute(
            """UPDATE requests SET status = ?, handled_by = ?, handled_by_name = ?, decided_at = ?,
                      claim_action = NULL, claimed_by = NULL, claimed_by_name = NULL
               WHERE id = ? AND status = 'PENDING'""",
            (status, staff_id, staff_name, utcnow().isoformat(), request_id),
        )
        return cursor.rowcount == 1
