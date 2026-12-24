"""Zero-Copy POSIX Shared-Memory Transfer Bus (SwaT Bus).

Pure Python stdlib SHA-256 payload-verified /dev/shm transfer bus for
multi-agent handoffs, with automatic unlink() and ledger CONSUMED tracking.
"""

from __future__ import annotations

import array as arr
import hashlib
import os
import sqlite3
import struct
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .bootstrap import configure_connection

# Exact 12-byte nonce + 64-byte hex SHA-256 + uint64 float_count + uint32 latency_ms.
SWAT_HEADER_FORMAT = "!12s64sQI"
SWAT_HEADER_SIZE = struct.calcsize(SWAT_HEADER_FORMAT)
DIR_PERMISSIONS = 0o700
FILE_PERMISSIONS = 0o600


class SwatIntegrityError(ValueError):
    """Raised when a SwaT transfer fails nonce, length, or SHA-256 verification."""


class SwatKVMapper:
    """Projects float32 byte buffers across source and target dimensions."""

    def __init__(
        self,
        source_dim: Optional[Tuple[int, int, int]] = None,
        target_dim: Optional[Tuple[int, int, int]] = None,
    ) -> None:
        self.src_L = source_dim[0] if source_dim else None
        self.src_H = source_dim[1] if source_dim and len(source_dim) > 1 else None
        self.src_D = source_dim[2] if source_dim and len(source_dim) > 2 else None
        self.tgt_L = target_dim[0] if target_dim else None
        self.tgt_H = target_dim[1] if target_dim and len(target_dim) > 1 else None
        self.tgt_D = target_dim[2] if target_dim and len(target_dim) > 2 else None
        self.total_src = 0
        self.total_tgt = 0
        self._initialized = False

    def _ensure(self, byte_len: int) -> None:
        if self._initialized:
            return
        if self.src_L is None:
            num_floats = byte_len / 4.0
            dim = max(1, int(round(num_floats ** (1.0 / 3.0)))) if num_floats > 0 else 1
            self.src_L = self.src_H = self.src_D = dim
        if self.tgt_L is None:
            self.tgt_L = self.src_L
        if self.tgt_H is None:
            self.tgt_H = self.src_H
        if self.tgt_D is None:
            self.tgt_D = self.src_D
        self.total_src = int(self.src_L * self.src_H * self.src_D)
        self.total_tgt = int(self.tgt_L * self.tgt_H * self.tgt_D)
        self._initialized = True

    def project(self, source_bytes: bytes | bytearray) -> bytes:
        """Project source float32 bytes into target dimension buffer."""
        if not isinstance(source_bytes, (bytes, bytearray)):
            raise TypeError("source_bytes must be bytes or bytearray")
        self._ensure(len(source_bytes))

        usable = len(source_bytes) - (len(source_bytes) % 4)
        src_floats = usable // 4

        same_dims = (
            self.total_src == self.total_tgt
            and self.src_L == self.tgt_L
            and self.src_H == self.tgt_H
            and self.src_D == self.tgt_D
        )
        if same_dims:
            target_bytes = self.total_tgt * 4
            if usable == target_bytes:
                return bytes(source_bytes[:usable])
            if usable > target_bytes:
                return bytes(source_bytes[:target_bytes])
            return bytes(source_bytes[:usable]) + b"\x00" * (target_bytes - usable)

        sf = arr.array("f")
        sf.frombytes(source_bytes[:usable])
        if src_floats < self.total_src:
            sum_val = sum(sf)
        elif src_floats > self.total_src:
            sum_val = sum(sf[: self.total_src])
        else:
            sum_val = sum(sf)

        mean_val = sum_val / self.total_src if self.total_src > 0 else 0.0
        # C-level bytes repetition avoids allocating a Python list of total_tgt floats.
        return struct.pack("<f", mean_val) * self.total_tgt


class SwatBusController:
    """Manages SHA-256 verified shared-memory transfers and SQLite WAL ledger receipts."""

    def __init__(
        self,
        db_path: str = "jitjat_cortex.db",
        scratch_dir: Optional[str] = None,
    ) -> None:
        self.db_path = db_path
        base = Path("/dev/shm") if Path("/dev/shm").exists() else Path(tempfile.gettempdir())
        self.scratch_dir = Path(scratch_dir) if scratch_dir else (base / "jitjat_swat_bus")
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.scratch_dir, DIR_PERMISSIONS)
        except OSError:
            pass
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
            self._conn = configure_connection(conn)
        return self._conn

    def _init_db(self) -> None:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='swat_transfer_ledger';"
        ).fetchone()
        if row and row[0] and "'CONSUMED'" not in str(row[0]):
            conn.executescript(
                """
                CREATE TABLE swat_transfer_ledger_v2 (
                    transfer_id TEXT PRIMARY KEY,
                    sender_id TEXT NOT NULL,
                    receiver_id TEXT NOT NULL,
                    nonce_hash TEXT NOT NULL,
                    float_count INTEGER NOT NULL,
                    transfer_latency_ms REAL NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('SUCCESS', 'CONSUMED', 'DROPPED', 'CORRUPT')),
                    created_at INTEGER NOT NULL
                );
                INSERT INTO swat_transfer_ledger_v2
                SELECT transfer_id, sender_id, receiver_id, nonce_hash,
                       float_count, transfer_latency_ms, status, created_at
                FROM swat_transfer_ledger;
                DROP TABLE swat_transfer_ledger;
                ALTER TABLE swat_transfer_ledger_v2 RENAME TO swat_transfer_ledger;
                """
            )
            conn.commit()
            return

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS swat_transfer_ledger (
                transfer_id TEXT PRIMARY KEY,
                sender_id TEXT NOT NULL,
                receiver_id TEXT NOT NULL,
                nonce_hash TEXT NOT NULL,
                float_count INTEGER NOT NULL,
                transfer_latency_ms REAL NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('SUCCESS', 'CONSUMED', 'DROPPED', 'CORRUPT')),
                created_at INTEGER NOT NULL
            );
            """
        )
        conn.commit()

    def stage_transfer(
        self,
        sender_id: str,
        receiver_id: str,
        payload_bytes: bytes | bytearray,
    ) -> Dict[str, Any]:
        """Write a SHA-256-sealed float32 buffer to /dev/shm and record its ledger receipt."""
        nonce = hashlib.sha256(os.urandom(16)).hexdigest()[:12]
        t0 = time.perf_counter()
        mapper = SwatKVMapper()
        projected = mapper.project(payload_bytes)
        payload_hash = hashlib.sha256(projected).hexdigest()

        transfer_id = f"swat_{nonce}_{int(time.time())}_{uuid.uuid4().hex[:8]}"
        file_path = self.scratch_dir / f"{transfer_id}.swat"
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        header = struct.pack(
            SWAT_HEADER_FORMAT,
            nonce.encode("ascii"),
            payload_hash.encode("ascii"),
            mapper.total_tgt,
            int(latency_ms),
        )
        fd = os.open(str(file_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_PERMISSIONS)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(header)
                fh.write(projected)
        except Exception:
            file_path.unlink(missing_ok=True)
            raise

        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO swat_transfer_ledger (
                transfer_id, sender_id, receiver_id, nonce_hash,
                float_count, transfer_latency_ms, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'SUCCESS', ?);
            """,
            (transfer_id, sender_id, receiver_id, nonce, mapper.total_tgt, latency_ms, int(time.time())),
        )
        conn.commit()

        return {
            "transfer_id": transfer_id,
            "nonce": nonce,
            "file_path": str(file_path),
            "float_count": mapper.total_tgt,
            "status": "SUCCESS",
        }

    def consume_transfer(self, transfer_id: str, expected_nonce: str) -> Dict[str, Any]:
        """Verify nonce + SHA-256 integrity, read payload, unlink file, and mark CONSUMED."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT nonce_hash, status FROM swat_transfer_ledger WHERE transfer_id = ?;",
            (transfer_id,),
        ).fetchone()

        if not row:
            raise SwatIntegrityError("Transfer not found in ledger")
        if row["nonce_hash"] != expected_nonce:
            raise SwatIntegrityError("Nonce mismatch")
        if row["status"] == "CORRUPT":
            raise SwatIntegrityError("Transfer marked CORRUPT")
        if row["status"] == "CONSUMED":
            raise SwatIntegrityError("Transfer already consumed")

        file_path = self.scratch_dir / f"{transfer_id}.swat"
        if not file_path.exists():
            raise SwatIntegrityError("Shared-memory transfer file missing")

        data = file_path.read_bytes()
        if len(data) < SWAT_HEADER_SIZE:
            raise SwatIntegrityError("Truncated SwaT header")

        nonce_bytes, phash_bytes, float_count, _ = struct.unpack(
            SWAT_HEADER_FORMAT, data[:SWAT_HEADER_SIZE]
        )
        header_nonce = nonce_bytes.decode("ascii", errors="replace").rstrip("\x00")
        if header_nonce != expected_nonce:
            raise SwatIntegrityError("Header nonce mismatch")

        expected_hash = phash_bytes.decode("ascii", errors="replace").rstrip("\x00")
        payload = memoryview(data)[SWAT_HEADER_SIZE:]
        actual_hash = hashlib.sha256(payload).hexdigest()
        if actual_hash != expected_hash:
            raise SwatIntegrityError("Payload SHA-256 mismatch (tamper or corruption detected)")

        if len(payload) != float_count * 4:
            raise SwatIntegrityError("Payload float count mismatch")

        result_bytes = data[SWAT_HEADER_SIZE:]
        file_path.unlink(missing_ok=True)
        conn.execute(
            "UPDATE swat_transfer_ledger SET status = 'CONSUMED' WHERE transfer_id = ?;",
            (transfer_id,),
        )
        conn.commit()
        return {
            "payload": result_bytes,
            "float_count": float_count,
            "nonce": header_nonce,
            "status": "SUCCESS",
        }

    def close(self) -> None:
        """Close the persistent ledger SQLite connection."""
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None
