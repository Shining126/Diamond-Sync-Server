"""Raccolta metriche reali di carico del server (CPU, RAM, disco, spazio occupato, traffico HTTP)."""

from __future__ import annotations

import os
import platform
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import psutil

from app.config import AppConfig


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for fname in files:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                pass
    return total


def format_bytes(num_bytes: int | float) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.2f} TB"


class ServerMetrics:
    """Traccia carico HTTP in memoria e legge metriche di sistema (CPU, RAM, disco, file server)."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.started_at = time.time()
        self._lock = threading.Lock()
        self._active_requests = 0
        self._total_requests = 0
        self._error_requests = 0
        # Ultime richieste: tuple(timestamp_sec, duration_ms, status_code)
        self._recent_requests: deque[tuple[float, float, int]] = deque(maxlen=5000)
        self._process = psutil.Process(os.getpid())
        # Priming cpu_percent per letture non bloccanti accurate
        try:
            psutil.cpu_percent(interval=None)
            self._process.cpu_percent(interval=None)
        except Exception:
            pass

    def request_started(self) -> None:
        with self._lock:
            self._active_requests += 1

    def request_finished(self, duration_ms: float, status_code: int) -> None:
        now = time.time()
        with self._lock:
            self._active_requests = max(0, self._active_requests - 1)
            self._total_requests += 1
            if status_code >= 500:
                self._error_requests += 1
            self._recent_requests.append((now, duration_ms, status_code))

    def snapshot(self, db_stats: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        uptime_sec = max(0, int(now - self.started_at))

        # Metriche HTTP ultimi 60 secondi
        with self._lock:
            cutoff_60s = now - 60.0
            last_min = [r for r in self._recent_requests if r[0] >= cutoff_60s]
            req_per_min = len(last_min)
            avg_latency_ms = (
                round(sum(r[1] for r in last_min) / req_per_min, 2) if req_per_min else 0.0
            )
            active_requests = self._active_requests
            total_requests = self._total_requests
            error_requests = self._error_requests

        # CPU & RAM sistema + processo Python
        cpu_percent = round(psutil.cpu_percent(interval=None), 1)
        cpu_count = psutil.cpu_count(logical=True) or 1
        vm = psutil.virtual_memory()
        proc_mem = self._process.memory_info()
        proc_cpu = round(self._process.cpu_percent(interval=None), 1)

        # Spazio disco del volume del database
        db_file = self.cfg.db_file
        disk_target = db_file.parent if db_file.parent.exists() else Path.cwd()
        disk = psutil.disk_usage(str(disk_target))

        # Dimensioni reali file occupati dal server (DB + WAL/SHM + Logs + Backups)
        db_main_bytes = db_file.stat().st_size if db_file.exists() else 0
        wal_path = Path(f"{db_file}-wal")
        shm_path = Path(f"{db_file}-shm")
        db_wal_bytes = (wal_path.stat().st_size if wal_path.exists() else 0) + (
            shm_path.stat().st_size if shm_path.exists() else 0
        )
        db_total_bytes = db_main_bytes + db_wal_bytes

        logs_dir = self.cfg.log_file_path.parent
        logs_bytes = _dir_size_bytes(logs_dir)
        backups_bytes = _dir_size_bytes(self.cfg.backup_path)
        server_total_bytes = db_total_bytes + logs_bytes + backups_bytes

        return {
            "server": {
                "mode": self.cfg.server.mode,
                "logging_enabled": self.cfg.logging.enabled,
                "log_level": self.cfg.active_log_level,
                "uptime_seconds": uptime_sec,
                "python_version": platform.python_version(),
                "platform": f"{platform.system()} {platform.release()}",
            },
            "load": {
                "cpu_percent": cpu_percent,
                "cpu_cores": cpu_count,
                "process_cpu_percent": proc_cpu,
                "ram_percent": round(vm.percent, 1),
                "ram_used_bytes": vm.used,
                "ram_total_bytes": vm.total,
                "ram_used_human": format_bytes(vm.used),
                "ram_total_human": format_bytes(vm.total),
                "process_rss_bytes": proc_mem.rss,
                "process_rss_human": format_bytes(proc_mem.rss),
                "active_requests": active_requests,
                "requests_per_min": req_per_min,
                "total_requests": total_requests,
                "error_requests": error_requests,
                "avg_latency_ms": avg_latency_ms,
            },
            "storage": {
                "db_bytes": db_total_bytes,
                "db_human": format_bytes(db_total_bytes),
                "logs_bytes": logs_bytes,
                "logs_human": format_bytes(logs_bytes),
                "backups_bytes": backups_bytes,
                "backups_human": format_bytes(backups_bytes),
                "server_total_bytes": server_total_bytes,
                "server_total_human": format_bytes(server_total_bytes),
                "logical_data_bytes": db_stats.get("logical_data_bytes", 0),
                "logical_data_human": format_bytes(db_stats.get("logical_data_bytes", 0)),
                "disk_used_bytes": disk.used,
                "disk_total_bytes": disk.total,
                "disk_free_bytes": disk.free,
                "disk_percent": round(disk.percent, 1),
                "disk_used_human": format_bytes(disk.used),
                "disk_total_human": format_bytes(disk.total),
                "disk_free_human": format_bytes(disk.free),
            },
            "users": db_stats,
        }
