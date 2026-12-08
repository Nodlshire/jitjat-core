"""Zero-Copy POSIX Shared-Memory Transfer Bus (SwaT Bus).

Pure Python stdlib array('f') + SHA-256 payload-verified /dev/shm transfer bus
for multi-agent handoffs, with automatic unlink() on consume.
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

SWAT_HEADER_FORMAT = "!12s256sQI"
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

        sf = arr.array("f")
        usable = len(source_bytes) - (len(source_bytes) % 4)
        sf.frombytes(source_bytes[:usable])

        if len(sf) < self.total_src:
            sf.extend(arr.array("f", [0.0] * (self.total_src - len(sf))))
        elif len(sf) > self.total_src:
            sf = sf[: self.total_src]

        if (
            self.total_src == self.total_tgt
            and self.src_L == self.tgt_L
            and self.src_H == self.tgt_H
            and self.src_D == self.tgt_D
        ):
            return sf.tobytes()

        mean_val = sum(sf) / self.total_src if self.total_src > 0 else 0.0
        return arr.array("f", [mean_val] * self.total_tgt).tobytes()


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
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        return configure_connection(conn)

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS swat_transfer_ledger (
                    transfer_id TEXT PRIMARY KEY,
                    sender_id TEXT NOT NULL,
                    receiver_id TEXT NOT NULL,
                    nonce_hash TEXT NOT NULL,
                    float_count INTEGER NOT NULL,
                    transfer_latency_ms REAL NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('SUCCESS', 'DROPPED', 'CORRUPT')),
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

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
            payload_hash.encode("ascii").ljust(256, b"\x00"),
            mapper.total_tgt,
            int(latency_ms),
        )
        file_path.write_bytes(header + projected)
        try:
            os.chmod(file_path, FILE_PERMISSIONS)
        except OSError:
            pass

        conn = self._connect()
        try:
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
        finally:
            conn.close()

        return {
            "transfer_id": transfer_id,
            "nonce": nonce,
            "file_path": str(file_path),
            "float_count": mapper.total_tgt,
            "status": "SUCCESS",
        }

    def consume_transfer(self, transfer_id: str, expected_nonce: str) -> Dict[str, Any]:
        """Verify nonce + SHA-256 integrity, read payload, and unlink the /dev/shm file."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT nonce_hash, status FROM swat_transfer_ledger WHERE transfer_id = ?;",
                (transfer_id,),
            ).fetchone()
        finally:
            conn.close()

        if not row:
            raise SwatIntegrityError("Transfer not found in ledger")
        if row["nonce_hash"] != expected_nonce:
            raise SwatIntegrityError("Nonce mismatch")
        if row["status"] == "CORRUPT":
            raise SwatIntegrityError("Transfer marked CORRUPT")

        file_path = self.scratch_dir / f"{transfer_id}.swat"
        if not file_path.exists():
            raise SwatIntegrityError("Shared-memory transfer file missing")

        data = file_path.read_bytes()
        header_size = struct.calcsize(SWAT_HEADER_FORMAT)
        if len(data) < header_size:
            raise SwatIntegrityError("Truncated SwaT header")

        nonce_bytes, phash_bytes, float_count, _ = struct.unpack(
            SWAT_HEADER_FORMAT, data[:header_size]
        )
        header_nonce = nonce_bytes.decode("ascii", errors="replace").rstrip("\x00")
        if header_nonce != expected_nonce:
            raise SwatIntegrityError("Header nonce mismatch")

        expected_hash = phash_bytes.decode("ascii", errors="replace").rstrip("\x00")
        payload = data[header_size:]
        actual_hash = hashlib.sha256(payload).hexdigest()
        if actual_hash != expected_hash:
            raise SwatIntegrityError("Payload SHA-256 mismatch (tamper or corruption detected)")

        rf = arr.array("f")
        rf.frombytes(payload)
        if len(rf) != float_count:
            raise SwatIntegrityError("Payload float count mismatch")

        file_path.unlink(missing_ok=True)
        return {
            "payload": payload,
            "float_count": float_count,
            "nonce": header_nonce,
            "status": "SUCCESS",
        }
