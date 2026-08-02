from __future__ import annotations

import gzip
import json
import random
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import Settings


class StoreError(RuntimeError):
    pass


class JobCancelled(RuntimeError):
    pass


class SupabaseStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base = f"{settings.supabase_url.rstrip('/')}/rest/v1"
        self.rpc_base = f"{settings.supabase_url.rstrip('/')}/rest/v1/rpc"
        self.storage_base = f"{settings.supabase_url.rstrip('/')}/storage/v1"
        key = settings.supabase_service_role_key
        self.auth_headers = {"apikey": key}
        if not key.startswith(("sb_secret_", "sb_publishable_")):
            self.auth_headers["Authorization"] = f"Bearer {key}"
        self.headers = {**self.auth_headers, "Content-Type": "application/json"}
        self.client = httpx.Client(timeout=settings.request_timeout_seconds)

    def close(self) -> None:
        self.client.close()

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        expect_json: bool = True,
    ) -> Any:
        merged = dict(self.headers)
        if headers:
            merged.update(headers)
        last: Exception | None = None
        attempts = max(3, self.settings.max_http_retries)
        retryable = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524}
        for attempt in range(attempts):
            try:
                response = self.client.request(
                    method, url, params=params, json=json_body, headers=merged
                )
                if response.status_code < 400:
                    if not response.content:
                        return None
                    return response.json() if expect_json else response.content
                if response.status_code not in retryable:
                    raise StoreError(
                        f"Supabase HTTP {response.status_code}: {response.text[:1500]}"
                    )
                last = StoreError(
                    f"Supabase HTTP {response.status_code}: {response.text[:1500]}"
                )
                retry_after = float(response.headers.get("Retry-After", "0") or 0)
                wait = max(retry_after, min(30.0, 2**attempt + random.random()))
            except httpx.HTTPError as exc:
                last = exc
                wait = min(30.0, 2**attempt + random.random())
            if attempt + 1 < attempts:
                time.sleep(wait)
        raise StoreError(f"Supabase request failed after retries: {last}")

    def select(
        self,
        table: str,
        *,
        select: str = "*",
        filters: dict[str, str] | None = None,
        order: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, str] = {"select": select}
        if filters:
            params.update(filters)
        if order:
            params["order"] = order
        if limit is not None:
            params["limit"] = str(limit)
        if offset is not None:
            params["offset"] = str(offset)
        return self._request("GET", f"{self.base}/{table}", params=params) or []

    def select_all(
        self,
        table: str,
        *,
        select: str = "*",
        filters: dict[str, str] | None = None,
        order: str | None = None,
        page_size: int = 1000,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = self.select(
                table,
                select=select,
                filters=filters,
                order=order,
                limit=page_size,
                offset=offset,
            )
            rows.extend(page)
            if len(page) < page_size:
                return rows
            offset += len(page)

    def insert(self, table: str, row: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
        payload = row if isinstance(row, list) else [row]
        return self._request(
            "POST",
            f"{self.base}/{table}",
            json_body=payload,
            headers={"Prefer": "return=representation"},
        ) or []

    def upsert(
        self,
        table: str,
        rows: dict[str, Any] | list[dict[str, Any]],
        *,
        on_conflict: str,
        chunk_size: int = 500,
        return_rows: bool = False,
    ) -> list[dict[str, Any]]:
        payload = rows if isinstance(rows, list) else [rows]
        out: list[dict[str, Any]] = []
        for i in range(0, len(payload), chunk_size):
            chunk = payload[i : i + chunk_size]
            prefer = (
                "resolution=merge-duplicates,return=representation"
                if return_rows
                else "resolution=merge-duplicates,return=minimal"
            )
            result = self._request(
                "POST",
                f"{self.base}/{table}",
                params={"on_conflict": on_conflict},
                json_body=chunk,
                headers={"Prefer": prefer},
            )
            if result:
                out.extend(result)
        return out

    def update(self, table: str, filters: dict[str, str], values: dict[str, Any]) -> None:
        self._request(
            "PATCH",
            f"{self.base}/{table}",
            params=filters,
            json_body=values,
            headers={"Prefer": "return=minimal"},
        )

    def delete(self, table: str, filters: dict[str, str]) -> None:
        self._request(
            "DELETE",
            f"{self.base}/{table}",
            params=filters,
            headers={"Prefer": "return=minimal"},
        )

    def rpc(self, function: str, payload: dict[str, Any]) -> Any:
        return self._request("POST", f"{self.rpc_base}/{function}", json_body=payload)

    def ensure_bucket(self) -> None:
        url = f"{self.storage_base}/bucket/{self.settings.storage_bucket}"
        try:
            self._request("GET", url)
        except StoreError as exc:
            if "404" not in str(exc):
                raise
            self._request(
                "POST",
                f"{self.storage_base}/bucket",
                json_body={
                    "id": self.settings.storage_bucket,
                    "name": self.settings.storage_bucket,
                    "public": False,
                    "file_size_limit": 52428800,
                },
            )

    def upload_bytes(self, path: str, data: bytes, *, content_type: str) -> None:
        self.ensure_bucket()
        url = f"{self.storage_base}/object/{self.settings.storage_bucket}/{path.lstrip('/')}"
        headers = {
            **self.auth_headers,
            "Content-Type": content_type,
            "x-upsert": "true",
        }
        last: Exception | None = None
        for attempt in range(max(3, self.settings.max_http_retries)):
            try:
                response = self.client.post(url, headers=headers, content=data)
                if response.status_code < 400:
                    return
                if response.status_code < 500 and response.status_code not in {408, 409, 425, 429}:
                    raise StoreError(
                        f"Supabase Storage HTTP {response.status_code}: {response.text[:1000]}"
                    )
                last = StoreError(
                    f"Supabase Storage HTTP {response.status_code}: {response.text[:1000]}"
                )
            except httpx.HTTPError as exc:
                last = exc
            if attempt + 1 < max(3, self.settings.max_http_retries):
                time.sleep(min(30.0, 2**attempt + random.random()))
        raise StoreError(f"Storage upload failed: {last}")

    def download_bytes(self, path: str) -> bytes | None:
        url = f"{self.storage_base}/object/{self.settings.storage_bucket}/{path.lstrip('/')}"
        headers = dict(self.auth_headers)
        response = self.client.get(url, headers=headers)
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise StoreError(
                f"Supabase Storage HTTP {response.status_code}: {response.text[:1000]}"
            )
        return response.content

    def save_checkpoint(self, trade_date: str, payload: dict[str, Any]) -> str:
        path = f"checkpoints/{trade_date}.json.gz"
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.upload_bytes(path, gzip.compress(raw, compresslevel=6), content_type="application/gzip")
        return path

    def load_checkpoint(self, path: str) -> dict[str, Any] | None:
        data = self.download_bytes(path)
        if data is None:
            return None
        return json.loads(gzip.decompress(data).decode("utf-8"))

    def acquire_lease(self, instance_id: str, lease_seconds: int) -> bool:
        result = self.rpc(
            "claim_live_scanner_lease",
            {"p_instance_id": instance_id, "p_lease_seconds": lease_seconds},
        )
        if isinstance(result, bool):
            return result
        if isinstance(result, list) and result:
            value = result[0]
            if isinstance(value, bool):
                return value
            if isinstance(value, dict):
                return bool(next(iter(value.values())))
        return bool(result)

    def release_lease(self, instance_id: str) -> None:
        try:
            self.rpc("release_live_scanner_lease", {"p_instance_id": instance_id})
        except Exception:
            pass

    def heartbeat_runtime(self, **values: Any) -> None:
        values.setdefault("id", 1)
        values.setdefault("heartbeat_at", datetime.now(timezone.utc).isoformat())
        self.upsert("live_scanner_runtime", values, on_conflict="id")

    def enqueue_job(
        self,
        *,
        trade_date: str,
        scan_type: str,
        cutoff_at: str,
        source: str = "scheduled",
        parameters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        rows = self.upsert(
            "live_scan_jobs",
            {
                "trade_date": trade_date,
                "scan_type": scan_type,
                "cutoff_at": cutoff_at,
                "source": source,
                "status": "queued",
                "stage": "queued",
                "parameters": parameters or {},
                "retry_count": 0,
                "cancel_requested": False,
            },
            on_conflict="trade_date,scan_type,cutoff_at",
            return_rows=True,
        )
        return rows[0] if rows else self.select(
            "live_scan_jobs",
            filters={
                "trade_date": f"eq.{trade_date}",
                "scan_type": f"eq.{scan_type}",
                "cutoff_at": f"eq.{cutoff_at}",
            },
            limit=1,
        )[0]

    def claim_next_job(self) -> dict[str, Any] | None:
        result = self.rpc("claim_next_live_scan_job", {})
        if isinstance(result, list) and result:
            return result[0]
        return None

    def update_job(self, job_id: str, **values: Any) -> None:
        values.setdefault("heartbeat_at", datetime.now(timezone.utc).isoformat())
        self.update("live_scan_jobs", {"id": f"eq.{job_id}"}, values)

    def assert_job_active(self, job_id: str) -> None:
        rows = self.select(
            "live_scan_jobs",
            select="status,cancel_requested",
            filters={"id": f"eq.{job_id}"},
            limit=1,
        )
        if not rows or rows[0].get("cancel_requested") or rows[0].get("status") == "cancelled":
            raise JobCancelled(f"Live scan job {job_id} was cancelled")

    def mark_job_failure(self, job: dict[str, Any], error: Exception) -> None:
        retry_count = int(job.get("retry_count") or 0) + 1
        can_retry = retry_count <= self.settings.auto_retry_limit
        self.update_job(
            str(job["id"]),
            status="queued" if can_retry else "failed",
            stage="retry_queued" if can_retry else "failed",
            retry_count=retry_count,
            last_error=str(error)[:3000],
            completed_at=None if can_retry else datetime.now(timezone.utc).isoformat(),
        )


    def requeue_stale_jobs(self, stale_minutes: int) -> int:
        cutoff = datetime.now(timezone.utc).timestamp() - max(1, stale_minutes) * 60
        rows = self.select_all(
            "live_scan_jobs",
            select="id,heartbeat_at,started_at",
            filters={"status": "eq.running", "cancel_requested": "eq.false"},
        )
        count = 0
        for row in rows:
            raw = row.get("heartbeat_at") or row.get("started_at")
            if not raw:
                stale = True
            else:
                try:
                    stale = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp() < cutoff
                except ValueError:
                    stale = True
            if stale:
                self.update(
                    "live_scan_jobs",
                    {"id": f"eq.{row['id']}", "status": "eq.running"},
                    {
                        "status": "queued",
                        "stage": "stale_worker_resume",
                        "last_error": "Requeued after stale worker heartbeat",
                    },
                )
                count += 1
        return count

    def cancel_all(self) -> int:
        rows = self.select_all(
            "live_scan_jobs",
            select="id",
            filters={"status": "in.(queued,running)"},
        )
        if rows:
            now = datetime.now(timezone.utc).isoformat()
            self.update(
                "live_scan_jobs",
                {"status": "in.(queued,running)"},
                {
                    "status": "cancelled",
                    "stage": "cancelled_by_user",
                    "cancel_requested": True,
                    "completed_at": now,
                    "last_error": "Cancelled by user",
                },
            )
        return len(rows)

    def queue_outcomes_for_job(self, job_id: str, review_due_at: str) -> int:
        alerts = self.select_all(
            "live_signal_alerts",
            select="id,job_id,trade_date,scan_type,symbol,price,prior_close",
            filters={"job_id": f"eq.{job_id}"},
        )
        if not alerts:
            return 0
        existing = self.select_all(
            "live_signal_outcomes",
            select="alert_id",
            filters={"alert_id": f"in.({','.join(str(row['id']) for row in alerts)})"},
        )
        existing_ids = {int(row["alert_id"]) for row in existing}
        rows = [
            {
                "alert_id": int(alert["id"]),
                "trade_date": alert["trade_date"],
                "scan_type": alert["scan_type"],
                "symbol": alert["symbol"],
                "status": "pending",
                "review_due_at": review_due_at,
                "retry_count": 0,
            }
            for alert in alerts
            if int(alert["id"]) not in existing_ids
        ]
        if rows:
            self.insert("live_signal_outcomes", rows)
        return len(rows)

    def claim_next_outcome(self) -> dict[str, Any] | None:
        result = self.rpc("claim_next_live_signal_outcome", {})
        if isinstance(result, list) and result:
            return result[0]
        return None

    def update_outcome(self, outcome_id: int, **values: Any) -> None:
        values.setdefault("heartbeat_at", datetime.now(timezone.utc).isoformat())
        self.update("live_signal_outcomes", {"id": f"eq.{outcome_id}"}, values)

    def mark_outcome_failure(self, outcome: dict[str, Any], error: Exception) -> None:
        retry_count = int(outcome.get("retry_count") or 0) + 1
        can_retry = retry_count <= self.settings.performance_review_retry_limit
        self.update_outcome(
            int(outcome["id"]),
            status="pending" if can_retry else "failed",
            stage="retry_queued" if can_retry else "failed",
            retry_count=retry_count,
            last_error=str(error)[:3000],
            completed_at=None if can_retry else datetime.now(timezone.utc).isoformat(),
        )

    def requeue_stale_outcomes(self, stale_minutes: int) -> int:
        cutoff = datetime.now(timezone.utc).timestamp() - max(1, stale_minutes) * 60
        rows = self.select_all(
            "live_signal_outcomes",
            select="id,heartbeat_at,started_at",
            filters={"status": "eq.running"},
        )
        count = 0
        for row in rows:
            raw = row.get("heartbeat_at") or row.get("started_at")
            try:
                stale = not raw or datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp() < cutoff
            except ValueError:
                stale = True
            if stale:
                self.update_outcome(
                    int(row["id"]),
                    status="pending",
                    stage="stale_worker_resume",
                    last_error="Requeued after stale worker heartbeat",
                )
                count += 1
        return count

    def historical_performance(self, limit: int = 1000) -> list[dict[str, Any]]:
        # Supabase/PostgREST commonly caps a single response and very large `in`
        # filters can exceed URL limits. Page outcomes and fetch matching alerts
        # in bounded chunks so calibration/history exports remain reliable.
        target = max(1, int(limit))
        outcomes: list[dict[str, Any]] = []
        offset = 0
        page_size = min(1000, target)
        while len(outcomes) < target:
            page = self.select(
                "live_signal_outcomes",
                order="trade_date.desc,scan_type.asc,symbol.asc",
                limit=min(page_size, target - len(outcomes)),
                offset=offset,
            )
            outcomes.extend(page)
            if len(page) < min(page_size, target - len(outcomes) + len(page)):
                break
            offset += len(page)
        if not outcomes:
            return []

        unique_alert_ids = list(dict.fromkeys(str(row["alert_id"]) for row in outcomes))
        alerts: list[dict[str, Any]] = []
        for i in range(0, len(unique_alert_ids), 200):
            chunk = unique_alert_ids[i : i + 200]
            alerts.extend(
                self.select_all(
                    "live_signal_alerts",
                    filters={"id": f"in.({','.join(chunk)})"},
                )
            )
        by_id = {int(row["id"]): row for row in alerts}
        rows: list[dict[str, Any]] = []
        for outcome in outcomes:
            alert = by_id.get(int(outcome["alert_id"]), {})
            rows.append({**alert, **outcome, "alert_id": outcome["alert_id"]})
        return rows


    def save_job_artifact(
        self,
        job_id: str,
        phase: str,
        batch_key: str,
        payload: dict[str, Any],
    ) -> str:
        safe_phase = str(phase).replace("/", "_")
        safe_key = str(batch_key).replace("/", "_")
        path = f"rest-jobs/{job_id}/{safe_phase}/{safe_key}.json.gz"
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.upload_bytes(path, gzip.compress(raw, compresslevel=6), content_type="application/gzip")
        return path

    def load_job_artifact(self, path: str) -> dict[str, Any] | None:
        data = self.download_bytes(path)
        if data is None:
            return None
        return json.loads(gzip.decompress(data).decode("utf-8"))

    def ensure_scan_batches(
        self,
        job_id: str,
        phase: str,
        batches: list[tuple[str, list[str]]],
    ) -> None:
        if not batches:
            return
        existing = self.select_all(
            "live_scan_batches",
            select="batch_key",
            filters={"job_id": f"eq.{job_id}", "phase": f"eq.{phase}"},
        )
        existing_keys = {str(row["batch_key"]) for row in existing}
        rows = [
            {
                "job_id": job_id,
                "phase": phase,
                "batch_key": batch_key,
                "symbols": symbols,
                "status": "pending",
            }
            for batch_key, symbols in batches
            if batch_key not in existing_keys
        ]
        if rows:
            self.insert("live_scan_batches", rows)

    def scan_batches(self, job_id: str, phase: str) -> list[dict[str, Any]]:
        return self.select_all(
            "live_scan_batches",
            filters={"job_id": f"eq.{job_id}", "phase": f"eq.{phase}"},
            order="batch_key.asc",
        )

    def update_scan_batch(
        self,
        job_id: str,
        phase: str,
        batch_key: str,
        **values: Any,
    ) -> None:
        values.setdefault("heartbeat_at", datetime.now(timezone.utc).isoformat())
        self.update(
            "live_scan_batches",
            {
                "job_id": f"eq.{job_id}",
                "phase": f"eq.{phase}",
                "batch_key": f"eq.{batch_key}",
            },
            values,
        )

    def scan_batch_counts(self, job_id: str) -> dict[str, int]:
        rows = self.select_all(
            "live_scan_batches",
            select="status",
            filters={"job_id": f"eq.{job_id}"},
        )
        out = {"pending": 0, "processing": 0, "completed": 0, "failed": 0, "cancelled": 0}
        for row in rows:
            status = str(row.get("status") or "")
            if status in out:
                out[status] += 1
        return out

    def cancel_all_work(self) -> dict[str, int]:
        scan_count = self.cancel_all()
        outcomes = self.select_all(
            "live_signal_outcomes",
            select="id",
            filters={"status": "in.(pending,running)"},
        )
        if outcomes:
            self.update(
                "live_signal_outcomes",
                {"status": "in.(pending,running)"},
                {
                    "status": "cancelled",
                    "stage": "cancelled_by_user",
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                    "last_error": "Cancelled by user",
                },
            )
        calibration_count = self.cancel_calibration_requests()
        return {
            "scan_jobs": scan_count,
            "outcome_reviews": len(outcomes),
            "calibration_requests": calibration_count,
        }

    def assert_outcome_active(self, outcome_id: int) -> None:
        rows = self.select(
            "live_signal_outcomes",
            select="status",
            filters={"id": f"eq.{outcome_id}"},
            limit=1,
        )
        if not rows or rows[0].get("status") == "cancelled":
            raise JobCancelled(f"Outcome review {outcome_id} was cancelled")

    def outcome_status_counts(self) -> dict[str, int]:
        counts = {"pending": 0, "running": 0, "completed": 0, "failed": 0, "cancelled": 0}
        rows = self.rpc("get_live_signal_outcome_counts", {}) or []
        for row in rows if isinstance(rows, list) else []:
            status = str(row.get("status") or "")
            if status in counts:
                counts[status] = int(row.get("count") or 0)
        return counts

    def queue_calibration(self, lookback_days: int) -> dict[str, Any]:
        rows = self.insert(
            "live_calibration_requests",
            {
                "lookback_days": int(lookback_days),
                "status": "queued",
                "stage": "queued",
            },
        )
        return rows[0] if isinstance(rows, list) and rows else {}

    def claim_next_calibration(self) -> dict[str, Any] | None:
        result = self.rpc("claim_next_live_calibration_request", {})
        if isinstance(result, list) and result:
            return result[0]
        return None

    def update_calibration(self, request_id: str, **values: Any) -> None:
        values.setdefault("heartbeat_at", datetime.now(timezone.utc).isoformat())
        self.update("live_calibration_requests", {"id": f"eq.{request_id}"}, values)

    def calibration_requests(self, limit: int = 10) -> list[dict[str, Any]]:
        return self.select(
            "live_calibration_requests",
            order="created_at.desc",
            limit=limit,
        )

    def cancel_calibration_requests(self) -> int:
        rows = self.select_all(
            "live_calibration_requests",
            select="id",
            filters={"status": "in.(queued,running)"},
        )
        if rows:
            self.update(
                "live_calibration_requests",
                {"status": "in.(queued,running)"},
                {
                    "status": "cancelled",
                    "stage": "cancelled_by_user",
                    "cancel_requested": True,
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                    "last_error": "Cancelled by user",
                },
            )
        return len(rows)

    def model_training_rows(self, limit: int = 100000) -> list[dict[str, Any]]:
        return self.historical_performance(limit=limit)
