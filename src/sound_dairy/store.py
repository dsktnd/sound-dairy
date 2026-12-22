"""内部履歴（SQLite）。確定した発話をその都度保存し、同じ発話 ID の再処理で二重登録しない。

要約の待ち行列（sections.summary_status）もここに保存し、再起動後に未完了分だけを再開する。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,              -- live / file
    source_path TEXT,
    folder TEXT NOT NULL,
    created_at TEXT NOT NULL,
    interval_sec REAL NOT NULL,
    status TEXT NOT NULL,            -- running / paused / processing / held / completed / interrupted / incomplete
    position REAL NOT NULL DEFAULT 0, -- 処理済みの経過時刻（ファイルは再生位置）
    duration REAL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    anchors_json TEXT NOT NULL DEFAULT '[]', -- ライブ: [[経過秒, 実日時ISO], ...]（開始・再開ごと）
    message TEXT
);
CREATE TABLE IF NOT EXISTS utterances (
    id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    section INTEGER NOT NULL,
    source TEXT NOT NULL,
    t_start REAL NOT NULL,
    t_end REAL NOT NULL,
    wall_start TEXT,
    language TEXT,
    lang_uncertain INTEGER NOT NULL DEFAULT 0,
    direction TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    speaker INTEGER                  -- 話者分離の話者番号（1 から）。なければ NULL
);
CREATE INDEX IF NOT EXISTS idx_utt_record ON utterances(record_id, section, t_start);
CREATE TABLE IF NOT EXISTS translations (
    utterance_id TEXT PRIMARY KEY REFERENCES utterances(id) ON DELETE CASCADE,
    src TEXT NOT NULL,
    tgt TEXT NOT NULL,
    text TEXT,
    status TEXT NOT NULL,            -- pending / ok / failed
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sections (
    record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    t_start REAL NOT NULL,
    t_end REAL NOT NULL,
    state TEXT NOT NULL,             -- closed
    note TEXT,                       -- 発話なし など
    summary_status TEXT NOT NULL,    -- none / pending / running / done / failed
    summary_json TEXT,
    summary_error TEXT,
    closed_at TEXT NOT NULL,
    PRIMARY KEY (record_id, idx)
);
CREATE TABLE IF NOT EXISTS imports (     -- 外部デバイスから取り込んだファイル
    key TEXT PRIMARY KEY,            -- 名前|大きさ
    name TEXT NOT NULL,
    status TEXT NOT NULL,            -- queued / skipped / failed
    device TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_devices (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    allow INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS speaker_voices (  -- 記録の中の話者ごとの声の特徴（自分の声の登録に使う）
    record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    speaker INTEGER NOT NULL,
    seconds REAL NOT NULL,
    model TEXT NOT NULL,
    vec BLOB NOT NULL,               -- float32 の並び
    PRIMARY KEY (record_id, speaker)
);
CREATE TABLE IF NOT EXISTS my_voices (       -- 登録した自分の声
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id TEXT NOT NULL,         -- 登録に使った記録（記録を消しても登録は残す）
    label TEXT NOT NULL,
    seconds REAL NOT NULL,
    model TEXT NOT NULL,
    vec BLOB NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    t REAL NOT NULL,
    kind TEXT NOT NULL,              -- input_lost / asr_failed / input_restored
    source TEXT,
    detail TEXT,
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _pack(vec) -> bytes:
    import numpy as np

    return np.asarray(vec, dtype="<f4").tobytes()


def _unpack(blob: bytes):
    import numpy as np

    return np.frombuffer(blob, dtype="<f4").astype(np.float64)


@dataclass
class Record:
    id: str
    name: str
    kind: str
    source_path: Optional[str]
    folder: str
    created_at: str
    interval_sec: float
    status: str
    position: float
    duration: Optional[float]
    settings: Dict[str, Any]
    anchors: List[list]
    message: Optional[str]

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Record":
        return cls(
            id=r["id"], name=r["name"], kind=r["kind"], source_path=r["source_path"],
            folder=r["folder"], created_at=r["created_at"], interval_sec=r["interval_sec"],
            status=r["status"], position=r["position"], duration=r["duration"],
            settings=json.loads(r["settings_json"] or "{}"),
            anchors=json.loads(r["anchors_json"] or "[]"), message=r["message"],
        )

    def wall_for(self, t: float) -> Optional[datetime]:
        """経過時刻 t の実日時（ライブのみ）。一時停止をまたぐ場合は再開時刻を起点にする。"""
        if not self.anchors:
            return None
        from datetime import timedelta

        base = self.anchors[0]
        for a in self.anchors:
            if a[0] <= t:
                base = a
        return datetime.fromisoformat(base[1]) + timedelta(seconds=t - base[0])


class Store:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """以前の版で作った履歴に、新しい列を足す。"""
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(utterances)")}
        if "speaker" not in cols:
            self._db.execute("ALTER TABLE utterances ADD COLUMN speaker INTEGER")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def _q(self, sql: str, args=()) -> List[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    # --- 外部デバイスからの取り込み ---
    def imported_keys(self) -> set:
        return {r["key"] for r in self._q("SELECT key FROM imports")}

    def mark_imported(self, items: List[tuple], device: str) -> None:
        """items: (key, 名前, 状態) の並び。"""
        with self.tx() as db:
            db.executemany("INSERT OR REPLACE INTO imports(key,name,status,device,created_at) VALUES(?,?,?,?,?)",
                           [(k, n, s, device, now_iso()) for k, n, s in items])

    def import_devices(self) -> List[dict]:
        return [{"id": r["id"], "label": r["label"], "allow": bool(r["allow"])}
                for r in self._q("SELECT * FROM import_devices ORDER BY label")]

    def import_device(self, device: str) -> Optional[bool]:
        """取り込んでよいか。まだ決めていなければ None。"""
        rows = self._q("SELECT allow FROM import_devices WHERE id=?", (device,))
        return bool(rows[0]["allow"]) if rows else None

    def set_import_device(self, device: str, label: str, allow: bool) -> None:
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO import_devices(id,label,allow) VALUES(?,?,?)",
                       (device, label, int(allow)))

    def forget_import_device(self, device: str) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM import_devices WHERE id=?", (device,))

    # --- 声の特徴 ---
    def set_speaker_voices(self, record_id: str, voices: Dict[int, tuple], model: str) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM speaker_voices WHERE record_id=?", (record_id,))
            db.executemany("INSERT INTO speaker_voices(record_id,speaker,seconds,model,vec) VALUES(?,?,?,?,?)",
                           [(record_id, int(k), float(sec), model, _pack(v)) for k, (sec, v) in voices.items()])

    def speaker_voices(self, record_id: str) -> List[dict]:
        return [{"speaker": r["speaker"], "seconds": r["seconds"], "model": r["model"], "vec": _unpack(r["vec"])}
                for r in self._q("SELECT * FROM speaker_voices WHERE record_id=? ORDER BY speaker", (record_id,))]

    def add_my_voice(self, record_id: str, label: str, seconds: float, model: str, vec, keep: int) -> None:
        """自分の声を加える。同じ記録からの登録は置き換え、keep 個を超えたら古いものから消す。"""
        with self.tx() as db:
            db.execute("DELETE FROM my_voices WHERE record_id=?", (record_id,))
            db.execute("INSERT INTO my_voices(record_id,label,seconds,model,vec,created_at) VALUES(?,?,?,?,?,?)",
                       (record_id, label, float(seconds), model, _pack(vec), now_iso()))
            db.execute("DELETE FROM my_voices WHERE id NOT IN (SELECT id FROM my_voices ORDER BY id DESC LIMIT ?)",
                       (keep,))

    def my_voices(self) -> List[dict]:
        return [{**{k: r[k] for k in ("id", "record_id", "label", "seconds", "model", "created_at")},
                 "vec": _unpack(r["vec"])} for r in self._q("SELECT * FROM my_voices ORDER BY id")]

    def remove_my_voice(self, voice_id: int) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM my_voices WHERE id=?", (int(voice_id),))

    def clear_voices(self) -> None:
        """登録した自分の声と、記録ごとに保存した全員の声の特徴を消す。"""
        with self.tx() as db:
            db.execute("DELETE FROM my_voices")
            db.execute("DELETE FROM speaker_voices")

    # --- 記録 ---
    def create_record(self, *, name, kind, folder, interval_sec, settings, source_path=None,
                      status="running", record_id=None, created_at=None) -> Record:
        rid = record_id or uuid.uuid4().hex
        with self.tx() as db:
            db.execute(
                "INSERT INTO records(id,name,kind,source_path,folder,created_at,interval_sec,status,settings_json)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (rid, name, kind, source_path, str(folder), created_at or now_iso(), interval_sec,
                 status, json.dumps(settings, ensure_ascii=False)),
            )
        return self.record(rid)

    def record(self, record_id: str) -> Record:
        rows = self._q("SELECT * FROM records WHERE id=?", (record_id,))
        if not rows:
            rows = self._q("SELECT * FROM records WHERE id LIKE ?", (record_id + "%",))
            if len(rows) != 1:
                raise KeyError(f"記録が見つかりません: {record_id}")
        return Record.from_row(rows[0])

    def update_record(self, record_id: str, **kw) -> None:
        if "anchors" in kw:
            kw["anchors_json"] = json.dumps(kw.pop("anchors"))
        cols = ",".join(f"{k}=?" for k in kw)
        with self.tx() as db:
            db.execute(f"UPDATE records SET {cols} WHERE id=?", (*kw.values(), record_id))

    def records(self, query: Optional[str] = None, limit: int = 200) -> List[Record]:
        """日付順（新しい順）。query は記録名と本文を検索する。"""
        if query:
            like = f"%{query}%"
            rows = self._q(
                "SELECT * FROM records WHERE name LIKE ? OR id IN "
                "(SELECT record_id FROM utterances WHERE text LIKE ?) "
                "OR id IN (SELECT u.record_id FROM translations t JOIN utterances u ON u.id=t.utterance_id WHERE t.text LIKE ?) "
                "ORDER BY created_at DESC LIMIT ?",
                (like, like, like, limit),
            )
        else:
            rows = self._q("SELECT * FROM records ORDER BY created_at DESC LIMIT ?", (limit,))
        return [Record.from_row(r) for r in rows]

    def set_wall_starts(self, record_id: str, walls: Dict[str, Optional[str]]) -> None:
        """発話の実日時をまとめて書き換える（録音日時を直したとき）。"""
        with self.tx() as db:
            db.executemany("UPDATE utterances SET wall_start=? WHERE id=? AND record_id=?",
                           [(w, uid, record_id) for uid, w in walls.items()])

    def delete_record(self, record_id: str) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM records WHERE id=?", (record_id,))

    # --- 発話 ---
    def save_utterance(self, *, id, record_id, section, source, t_start, t_end, wall_start,
                       language, lang_uncertain, direction, text, speaker=None) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT INTO utterances(id,record_id,section,source,t_start,t_end,wall_start,language,"
                "lang_uncertain,direction,text,created_at,speaker) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET text=excluded.text, language=excluded.language, "
                "lang_uncertain=excluded.lang_uncertain, t_end=excluded.t_end, speaker=excluded.speaker",
                (id, record_id, section, source, t_start, t_end, wall_start, language,
                 int(lang_uncertain), direction, text, now_iso(), speaker),
            )

    def update_utterance(self, utterance_id: str, **kw) -> None:
        cols = ",".join(f"{k}=?" for k in kw)
        with self.tx() as db:
            db.execute(f"UPDATE utterances SET {cols} WHERE id=?", (*kw.values(), utterance_id))

    def set_speakers(self, record_id: str, speakers: Dict[str, Optional[int]]) -> None:
        """発話ごとの話者番号をまとめて書き換える（途中で失敗したら元のまま）。"""
        with self.tx() as db:
            db.executemany("UPDATE utterances SET speaker=? WHERE id=? AND record_id=?",
                           [(s, uid, record_id) for uid, s in speakers.items()])

    def utterance(self, utterance_id: str) -> sqlite3.Row:
        rows = self._q("SELECT * FROM utterances WHERE id=? OR id LIKE ?", (utterance_id, utterance_id + "%"))
        if len(rows) != 1:
            raise KeyError(f"発話が見つかりません: {utterance_id}")
        return rows[0]

    def utterances(self, record_id: str, section: Optional[int] = None) -> List[sqlite3.Row]:
        sql = (
            "SELECT u.*, t.text AS tr_text, t.status AS tr_status, t.tgt AS tr_tgt "
            "FROM utterances u LEFT JOIN translations t ON t.utterance_id=u.id WHERE u.record_id=?"
        )
        args: list = [record_id]
        if section is not None:
            sql += " AND u.section=?"
            args.append(section)
        sql += " ORDER BY u.t_start, CASE u.source WHEN 'mic' THEN 0 WHEN 'pc' THEN 1 ELSE 2 END, u.created_at"
        return self._q(sql, args)

    def utterance_sections(self, record_id: str) -> List[int]:
        return [r[0] for r in self._q("SELECT DISTINCT section FROM utterances WHERE record_id=? ORDER BY 1", (record_id,))]

    # --- 翻訳 ---
    def save_translation(self, utterance_id: str, src: str, tgt: str, text: Optional[str], status: str) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT INTO translations(utterance_id,src,tgt,text,status,attempts,updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(utterance_id) DO UPDATE SET src=excluded.src, tgt=excluded.tgt, text=excluded.text, "
                "status=excluded.status, attempts=translations.attempts+?, updated_at=excluded.updated_at",
                (utterance_id, src, tgt, text, status, int(status != "pending"), now_iso(),
                 int(status != "pending")),
            )

    def delete_translation(self, utterance_id: str) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM translations WHERE utterance_id=?", (utterance_id,))

    def translations_with_status(self, status: str) -> List[sqlite3.Row]:
        return self._q(
            "SELECT t.*, u.text AS src_text, u.record_id, u.section FROM translations t "
            "JOIN utterances u ON u.id=t.utterance_id WHERE t.status=?", (status,))

    # --- 区間 ---
    def close_section(self, record_id: str, idx: int, t_start: float, t_end: float,
                      note: Optional[str], summary_status: str) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT INTO sections(record_id,idx,t_start,t_end,state,note,summary_status,closed_at) "
                "VALUES(?,?,?,?, 'closed', ?,?,?) ON CONFLICT(record_id,idx) DO UPDATE SET "
                "t_end=excluded.t_end, note=excluded.note",
                (record_id, idx, t_start, t_end, note, summary_status, now_iso()),
            )

    def delete_sections_from(self, record_id: str, idx: int) -> None:
        """idx 以降の区間を消す（続きから処理するとき、閉じ直すため）。"""
        with self.tx() as db:
            db.execute("DELETE FROM sections WHERE record_id=? AND idx>=?", (record_id, idx))

    def sections(self, record_id: str) -> List[sqlite3.Row]:
        return self._q("SELECT * FROM sections WHERE record_id=? ORDER BY idx", (record_id,))

    def section(self, record_id: str, idx: int) -> Optional[sqlite3.Row]:
        rows = self._q("SELECT * FROM sections WHERE record_id=? AND idx=?", (record_id, idx))
        return rows[0] if rows else None

    def set_summary(self, record_id: str, idx: int, status: str, summary=None, error=None) -> None:
        with self.tx() as db:
            db.execute(
                "UPDATE sections SET summary_status=?, summary_json=COALESCE(?, summary_json), summary_error=? "
                "WHERE record_id=? AND idx=?",
                (status, json.dumps(summary, ensure_ascii=False) if summary is not None else None,
                 error, record_id, idx),
            )

    def claim_summary_job(self) -> Optional[sqlite3.Row]:
        """待ち行列の先頭（古い順）を running にして返す。"""
        with self.tx() as db:
            row = db.execute(
                "SELECT * FROM sections WHERE summary_status='pending' ORDER BY closed_at, record_id, idx LIMIT 1"
            ).fetchone()
            if row:
                db.execute("UPDATE sections SET summary_status='running' WHERE record_id=? AND idx=?",
                           (row["record_id"], row["idx"]))
            return row

    def pending_summaries(self) -> int:
        return self._q("SELECT COUNT(*) FROM sections WHERE summary_status IN ('pending','running')")[0][0]

    # --- 欠落・失敗の記録 ---
    def add_event(self, record_id: str, t: float, kind: str, source: Optional[str] = None, detail: str = "") -> None:
        with self.tx() as db:
            db.execute("INSERT INTO events(record_id,t,kind,source,detail,created_at) VALUES(?,?,?,?,?,?)",
                       (record_id, t, kind, source, detail, now_iso()))

    def events(self, record_id: str, t0: float = float("-inf"), t1: float = float("inf")) -> List[sqlite3.Row]:
        return self._q("SELECT * FROM events WHERE record_id=? AND t>=? AND t<? ORDER BY t",
                       (record_id, t0, t1))

    # --- 復旧 ---
    def recover(self) -> List[str]:
        """異常終了で残った「処理中」の記録を返し、実行中だった要約を待ち行列に戻す。"""
        with self.tx() as db:
            db.execute("UPDATE sections SET summary_status='pending' WHERE summary_status='running'")
        rows = self._q("SELECT id FROM records WHERE status IN ('running','paused','processing','held')")
        return [r[0] for r in rows]
