"""Tests for the zero-copy POSIX /dev/shm SwaT Bus."""

import array as arr
from pathlib import Path

import pytest

from jitjat.swat_bus import SwatBusController, SwatIntegrityError, SwatKVMapper


def test_swat_bus_roundtrip_and_unlink(tmp_path: Path) -> None:
    scratch = tmp_path / "swat_shm"
    bus = SwatBusController(db_path=str(tmp_path / "swat.db"), scratch_dir=str(scratch))
    vec = arr.array("f", [float(i) for i in range(8)]).tobytes()

    staged = bus.stage_transfer("worker_a", "worker_b", vec)
    shm_file = Path(staged["file_path"])
    assert shm_file.exists()

    consumed = bus.consume_transfer(staged["transfer_id"], staged["nonce"])
    assert consumed["status"] == "SUCCESS"
    assert consumed["payload"] == vec
    assert not shm_file.exists()


def test_swat_bus_rejects_tampered_payload(tmp_path: Path) -> None:
    scratch = tmp_path / "swat_tamper"
    bus = SwatBusController(db_path=str(tmp_path / "swat_t.db"), scratch_dir=str(scratch))
    vec = arr.array("f", [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]).tobytes()

    staged = bus.stage_transfer("worker_a", "worker_b", vec)
    shm_file = Path(staged["file_path"])
    raw = bytearray(shm_file.read_bytes())
    raw[-1] ^= 0xFF  # Flip last byte to simulate tampering
    shm_file.write_bytes(bytes(raw))

    with pytest.raises(SwatIntegrityError, match="SHA-256"):
        bus.consume_transfer(staged["transfer_id"], staged["nonce"])


def test_swat_kv_mapper_dimension_projection() -> None:
    mapper = SwatKVMapper(source_dim=(2, 2, 2), target_dim=(1, 2, 2))
    src = arr.array("f", [2.0] * 8).tobytes()
    projected = mapper.project(src)
    out = arr.array("f")
    out.frombytes(projected)
    assert len(out) == 4
    assert all(abs(v - 2.0) < 1e-5 for v in out)
