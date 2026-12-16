"""Async JSONL log tailer with 200ms polling, byte-offset tracking, Drain3 template mining, and SSE broadcast."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

from drain3 import TemplateMiner
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig

from backend.store import LOGS_DIR, CrashLensStore


def _build_template_miner() -> TemplateMiner:
    cfg = TemplateMinerConfig()
    cfg.drain_depth = 4
    cfg.drain_sim_th = 0.45
    cfg.drain_max_children = 100
    cfg.parametrize_numeric_tokens = True
    cfg.masking_instructions = [
        MaskingInstruction(r"trc-[a-zA-Z0-9_-]+", "TRACE_ID"),
        MaskingInstruction(r"ord-[a-zA-Z0-9_-]+", "ORDER_ID"),
        MaskingInstruction(r"txn-[a-zA-Z0-9_-]+", "TXN_ID"),
        MaskingInstruction(r"evt-[a-zA-Z0-9_-]+", "EVT_ID"),
        MaskingInstruction(r"\b\d+\.\d+ms\b", "LATENCY_MS"),
        MaskingInstruction(r"\b\d+/\d+\b", "RATIO"),
    ]
    return TemplateMiner(config=cfg)


class LogTailer:
    """Polls logs/*.jsonl every 200ms, clusters messages with Drain3, and feeds the store."""

    def __init__(self, store: CrashLensStore, logs_dir: Path = LOGS_DIR, poll_interval_sec: float = 0.2) -> None:
        self.store = store
        self.logs_dir = logs_dir
        self.poll_interval_sec = poll_interval_sec
        self._offsets: dict[Path, int] = {}
        self._lock = threading.Lock()
        self._miner = _build_template_miner()
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    def _mine_template(self, msg: str) -> tuple[str, str]:
        result = self._miner.add_log_message(msg)
        cluster_id = result.get("cluster_id", 0)
        template_str = result.get("template_mined", msg)
        return f"T{cluster_id}", str(template_str)

    def poll_once_sync(self, broadcast: bool = True) -> int:
        """Read newly appended complete lines from logs/*.jsonl and store enriched events."""
        if not self.logs_dir.exists():
            return 0

        ingested = 0
        with self._lock:
            for path in sorted(self.logs_dir.glob("*.jsonl")):
                try:
                    file_size = path.stat().st_size
                except OSError:
                    continue

                offset = self._offsets.get(path, 0)
                if file_size < offset:
                    # File was truncated or recreated
                    offset = 0

                if file_size == offset:
                    continue

                try:
                    with path.open("rb") as fh:
                        fh.seek(offset)
                        raw = fh.read()
                except OSError:
                    continue

                last_nl = raw.rfind(b"\n")
                if last_nl == -1:
                    # Partial line mid-write; wait for newline
                    continue

                complete_bytes = raw[: last_nl + 1]
                self._offsets[path] = offset + len(complete_bytes)

                for line_bytes in complete_bytes.splitlines():
                    line = line_bytes.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    msg = str(event.get("msg", ""))
                    template_id, template_str = self._mine_template(msg)
                    event["template_id"] = template_id
                    event["template_str"] = template_str
                    self.store.append_log(event, broadcast=broadcast)
                    ingested += 1
        return ingested

    async def poll_once(self, broadcast: bool = True) -> int:
        return await asyncio.to_thread(self.poll_once_sync, broadcast)

    def reset_state_sync(self) -> None:
        """Reset byte offsets, truncate unlocked jsonl files, clear ring buffer, and reset Drain3."""
        with self._lock:
            self._offsets.clear()
            if self.logs_dir.exists():
                for path in sorted(self.logs_dir.glob("*.jsonl")):
                    try:
                        path.write_bytes(b"")
                        self._offsets[path] = 0
                    except OSError:
                        try:
                            self._offsets[path] = path.stat().st_size
                        except OSError:
                            self._offsets[path] = 0
            self._miner = _build_template_miner()
        with self.store._lock:
            self.store.logs.clear()

    async def reset_state(self) -> None:
        await asyncio.to_thread(self.reset_state_sync)

    async def _run_loop(self) -> None:
        # Initial load without flooding SSE before subscribers connect
        await self.poll_once(broadcast=False)
        stop_event = self._stop_event
        while stop_event is not None and not stop_event.is_set():
            try:
                await self.poll_once(broadcast=True)
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_interval_sec)
            except asyncio.TimeoutError:
                pass

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event = asyncio.Event()
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
