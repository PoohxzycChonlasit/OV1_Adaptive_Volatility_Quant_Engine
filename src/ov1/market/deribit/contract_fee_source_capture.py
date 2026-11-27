"""One-shot, raw-preserving GET capture for OV1 ETH_USDC contract qualification.

Importing this module performs no network access. The runner is limited to the
three approved Deribit pages, one exact instrument GET, and one conditional
instrument-list fallback. Redirects and retries are not followed.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import ssl
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlsplit

from ov1.market.deribit.eth_usdc_options import EthUsdcInstrument

MAX_GET_ATTEMPTS = 5
MAX_TOTAL_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_PAGE_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_INSTRUMENT_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_INSTRUMENTS_RESPONSE_BYTES = 16 * 1024 * 1024
GET_TIMEOUT_SECONDS = 15
DEFAULT_OUTPUT_DIR = Path(
    "evidence/OV1-001/OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001"
)

INSTRUMENT_NAME = "ETH_USDC-11NOV26-2420-C"
API_BASE = "https://www.deribit.com/api/v2"
APPROVED_PAGE_URLS: dict[str, str] = {
    "linear_usdc_options": (
        "https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options"
    ),
    "fees": "https://support.deribit.com/hc/en-us/articles/25944746248989-Fees",
    "api_guidance": ("https://support.deribit.com/hc/en-us/articles/38507223482781-API-guidance"),
}
EXACT_INSTRUMENT_URL = (
    f"{API_BASE}/public/get_instrument?instrument_name={quote(INSTRUMENT_NAME, safe='-')}"
)
FALLBACK_INSTRUMENTS_URL = (
    f"{API_BASE}/public/get_instruments?currency=USDC&kind=option&expired=false"
)

_REQUIRED_INSTRUMENT_FIELDS = (
    "instrument_name",
    "instrument_id",
    "state",
    "is_active",
    "kind",
    "instrument_type",
    "base_currency",
    "quote_currency",
    "counter_currency",
    "settlement_currency",
    "price_index",
    "option_type",
    "strike",
    "expiration_timestamp",
    "contract_size",
    "min_trade_amount",
    "tick_size",
    "taker_commission",
)


class CaptureError(ValueError):
    """A request plan, response, or evidence write violated the capture contract."""


@dataclass(frozen=True, slots=True)
class PlannedGet:
    source_id: str
    url: str
    raw_name: str
    response_cap_bytes: int


@dataclass(frozen=True, slots=True)
class RawGetResponse:
    status: int | None
    body: bytes
    headers: tuple[tuple[str, str], ...]
    request_started_utc: datetime
    response_received_utc: datetime
    complete: bool
    error: str | None = None


class GetTransport(Protocol):
    def get(self, url: str, *, response_cap_bytes: int, timeout_seconds: int) -> RawGetResponse:
        """Issue one no-redirect, no-retry, unauthenticated HTTPS GET."""


class DirectHttpsGetTransport:
    """Direct TLS GET transport with no proxy discovery, redirects, or retries."""

    def get(self, url: str, *, response_cap_bytes: int, timeout_seconds: int) -> RawGetResponse:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"support.deribit.com", "www.deribit.com"}
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or url
            not in {*APPROVED_PAGE_URLS.values(), EXACT_INSTRUMENT_URL, FALLBACK_INSTRUMENTS_URL}
        ):
            raise CaptureError("GET URL is outside the exact approved source list")
        if type(response_cap_bytes) is not int or response_cap_bytes <= 0:
            raise CaptureError("response byte cap must be a positive integer")
        if type(timeout_seconds) is not int or timeout_seconds != GET_TIMEOUT_SECONDS:
            raise CaptureError("GET timeout differs from the fixed mission bound")

        started = datetime.now(UTC)
        received = started
        status: int | None = None
        headers: tuple[tuple[str, str], ...] = ()
        body = bytearray()
        complete = False
        error: str | None = None
        connection = http.client.HTTPSConnection(
            parsed.hostname,
            port=parsed.port or 443,
            timeout=timeout_seconds,
            context=ssl.create_default_context(),
        )
        target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        deadline = time.monotonic() + timeout_seconds
        try:
            connection.request(
                "GET",
                target,
                body=None,
                headers={
                    "Accept": "text/html,application/json",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                    "User-Agent": "OV1-ETH-USDC-Contract-Fee-Capture/1.0",
                },
            )
            response = connection.getresponse()
            status = int(response.status)
            retained_headers = {
                "cache-control",
                "content-encoding",
                "content-length",
                "content-type",
                "date",
                "etag",
                "last-modified",
                "location",
            }
            headers = tuple(
                (name.lower(), value.strip())
                for name, value in response.getheaders()
                if name.lower() in retained_headers
            )
            content_length_value = response.getheader("Content-Length")
            content_length: int | None = None
            if content_length_value is not None:
                try:
                    content_length = int(content_length_value)
                except ValueError:
                    error = "INVALID_CONTENT_LENGTH"
            if content_length is not None and content_length < 0:
                error = "INVALID_CONTENT_LENGTH"
                content_length = None
            expected = content_length
            while True:
                if expected is not None and len(body) >= expected:
                    complete = True
                    break
                remaining_time = deadline - time.monotonic()
                if remaining_time <= 0:
                    error = "READ_TIMEOUT"
                    break
                if connection.sock is not None:
                    connection.sock.settimeout(remaining_time)
                remaining_cap = response_cap_bytes - len(body)
                if remaining_cap < 0:
                    error = "RESPONSE_BYTE_CAP_EXCEEDED"
                    break
                read_size = min(64 * 1024, remaining_cap + 1)
                chunk = response.read(read_size)
                if not chunk:
                    complete = expected is None or len(body) == expected
                    if not complete:
                        error = "TRUNCATED_CONTENT_LENGTH"
                    break
                body.extend(chunk)
                if len(body) > response_cap_bytes:
                    del body[response_cap_bytes:]
                    complete = False
                    error = "RESPONSE_BYTE_CAP_EXCEEDED"
                    break
            received = datetime.now(UTC)
        except (http.client.HTTPException, OSError, TimeoutError) as exc:
            received = datetime.now(UTC)
            error = f"{type(exc).__name__}: {exc}"
        finally:
            connection.close()
        return RawGetResponse(
            status=status,
            body=bytes(body),
            headers=headers,
            request_started_utc=started,
            response_received_utc=received,
            complete=complete,
            error=error,
        )


class SourceCaptureRunner:
    """Capture the fixed source set once, enforcing a mission-wide five-GET cap."""

    def __init__(self, *, transport: GetTransport | None = None) -> None:
        self._transport = transport or DirectHttpsGetTransport()
        self._attempts: list[dict[str, object]] = []
        self._total_bytes = 0
        self._seen_sources: set[str] = set()
        self._output_dir: Path | None = None

    def run(self, output_dir: Path) -> dict[str, object]:
        if self._output_dir is not None:
            raise CaptureError("a capture runner may be used only once")
        if output_dir.exists():
            raise CaptureError("capture output path already exists; requests will not be repeated")
        output_dir.mkdir(parents=True, exist_ok=False)
        (output_dir / "raw").mkdir()
        self._output_dir = output_dir
        self._write_attempt_ledger()

        plans = [
            PlannedGet(key, url, f"{index:03d}_{key}.raw", MAX_PAGE_RESPONSE_BYTES)
            for index, (key, url) in enumerate(APPROVED_PAGE_URLS.items(), start=1)
        ]
        plans.append(
            PlannedGet(
                "exact_instrument",
                EXACT_INSTRUMENT_URL,
                "004_exact_instrument.raw",
                MAX_INSTRUMENT_RESPONSE_BYTES,
            )
        )
        for plan in plans:
            self._attempt(plan)

        instrument_row, metadata_reason = self._find_exact_instrument("exact_instrument")
        fallback_used = False
        if instrument_row is None:
            fallback_used = True
            self._attempt(
                PlannedGet(
                    "instrument_fallback",
                    FALLBACK_INSTRUMENTS_URL,
                    "005_instruments_fallback.raw",
                    MAX_INSTRUMENTS_RESPONSE_BYTES,
                )
            )
            instrument_row, fallback_reason = self._find_exact_instrument("instrument_fallback")
            if instrument_row is None:
                metadata_reason = f"{metadata_reason}; fallback: {fallback_reason}"

        validation = self._validate_instrument_row(instrument_row)
        summary: dict[str, object] = {
            "mission_id": "OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001",
            "instrument_name": INSTRUMENT_NAME,
            "classification": "NON_ALPHA_ENGINEERING_PROBE",
            "public_get_attempts": len(self._attempts),
            "public_get_limit": MAX_GET_ATTEMPTS,
            "fallback_used": fallback_used,
            "metadata_status": "AVAILABLE" if instrument_row is not None else "UNKNOWN",
            "metadata_reason": metadata_reason,
            "instrument_fields": (
                {
                    key: instrument_row.get(key)
                    for key in (*_REQUIRED_INSTRUMENT_FIELDS, "tick_size_steps")
                }
                if instrument_row is not None
                else None
            ),
            "existing_parser_validation": validation,
            "raw_body_total_bytes": self._total_bytes,
            "requests": self._attempts,
        }
        self._write_json("capture_summary.json", summary)
        return summary

    def _attempt(self, plan: PlannedGet) -> None:
        if self._output_dir is None:
            raise CaptureError("capture output directory has not been initialized")
        if len(self._attempts) >= MAX_GET_ATTEMPTS:
            raise CaptureError("mission GET attempt cap reached")
        if plan.source_id in self._seen_sources:
            raise CaptureError("source request will not be retried")
        if not self._allowed_plan(plan):
            raise CaptureError("request is outside the approved source list")
        if self._total_bytes >= MAX_TOTAL_RESPONSE_BYTES:
            raise CaptureError("total raw response byte cap reached before request")

        attempt_number = len(self._attempts) + 1
        reserved_at = datetime.now(UTC)
        reservation: dict[str, object] = {
            "attempt": attempt_number,
            "source_id": plan.source_id,
            "method": "GET",
            "request_url": plan.url,
            "reserved_at_utc": _utc_text(reserved_at),
            "state": "IN_FLIGHT_UNKNOWN",
        }
        self._attempts.append(reservation)
        self._seen_sources.add(plan.source_id)
        self._write_attempt_ledger()

        allowed_bytes = min(
            plan.response_cap_bytes,
            MAX_TOTAL_RESPONSE_BYTES - self._total_bytes,
        )
        try:
            response = self._transport.get(
                plan.url,
                response_cap_bytes=allowed_bytes,
                timeout_seconds=GET_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            received_at = datetime.now(UTC)
            response = RawGetResponse(
                status=None,
                body=b"",
                headers=(),
                request_started_utc=reserved_at,
                response_received_utc=received_at,
                complete=False,
                error=f"{type(exc).__name__}: {exc}",
            )
            reservation["transport_error_at_utc"] = _utc_text(received_at)

        raw_path = self._output_dir / "raw" / plan.raw_name
        with raw_path.open("xb") as stream:
            stream.write(response.body)
            stream.flush()
            os.fsync(stream.fileno())
        raw_hash = hashlib.sha256(response.body).hexdigest()
        self._total_bytes += len(response.body)
        reservation.update(
            {
                "request_started_utc": _utc_text(response.request_started_utc),
                "response_received_utc": _utc_text(response.response_received_utc),
                "http_status": response.status,
                "response_headers": dict(response.headers),
                "raw_body_path": f"raw/{plan.raw_name}",
                "raw_body_sha256": raw_hash,
                "raw_body_bytes": len(response.body),
                "raw_body_complete": response.complete,
                "error": response.error,
                "state": "COMPLETE" if response.complete else "INCOMPLETE",
            }
        )
        self._write_attempt_ledger()

    def _find_exact_instrument(self, source_id: str) -> tuple[dict[str, object] | None, str]:
        output_dir = self._output_dir
        if output_dir is None:
            return None, "capture output directory has not been initialized"
        attempt = next((item for item in self._attempts if item["source_id"] == source_id), None)
        if attempt is None:
            return None, "request was not attempted"
        if attempt.get("http_status") != 200 or attempt.get("raw_body_complete") is not True:
            return None, "response was not complete HTTP 200"
        raw_path = output_dir / str(attempt["raw_body_path"])
        try:
            payload = json.loads(
                raw_path.read_bytes().decode("utf-8"),
                parse_float=Decimal,
                parse_constant=_reject_json_constant,
                object_pairs_hook=_unique_json_object,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            return None, "response body was not valid unique-key JSON"
        result = payload.get("result") if type(payload) is dict else None
        candidate: object | None = result
        if type(result) is list:
            candidate = next(
                (
                    item
                    for item in result
                    if type(item) is dict and item.get("instrument_name") == INSTRUMENT_NAME
                ),
                None,
            )
        if type(candidate) is not dict:
            return None, "response did not contain the exact instrument row"
        row = dict(candidate)
        if row.get("instrument_name") != INSTRUMENT_NAME:
            return None, "response instrument name did not match the exact target"
        missing = [field for field in _REQUIRED_INSTRUMENT_FIELDS if field not in row]
        if missing:
            return None, f"exact row is incomplete: missing {','.join(missing)}"
        tick_steps = row.get("tick_size_steps", [])
        if type(tick_steps) is not list:
            return None, "tick_size_steps is not a list"
        return row, "exact instrument metadata captured"

    @staticmethod
    def _validate_instrument_row(row: dict[str, object] | None) -> dict[str, object]:
        if row is None:
            return {"status": "NOT_RUN", "reason": "no exact instrument row was captured"}
        try:
            instrument = EthUsdcInstrument.from_api(row)
        except (ValueError, TypeError) as exc:
            return {"status": "REJECTED", "reason": f"{type(exc).__name__}: {exc}"}
        return {
            "status": "PASS",
            "instrument_name": instrument.instrument_name,
            "contract_size_eth_per_contract": str(instrument.contract_size_eth_per_contract),
            "minimum_quantity_eth": str(instrument.minimum_quantity_eth),
            "quantity_increment_eth": str(instrument.quantity_increment_eth),
            "tick_size_usdc_per_eth": str(instrument.tick_size_usdc_per_eth),
            "tick_steps": [
                {"above_price": str(step.above_price), "tick_size": str(step.tick_size)}
                for step in instrument.tick_steps
            ],
        }

    @staticmethod
    def _allowed_plan(plan: PlannedGet) -> bool:
        if plan.source_id in APPROVED_PAGE_URLS:
            return APPROVED_PAGE_URLS[plan.source_id] == plan.url
        if plan.source_id == "exact_instrument":
            return plan.url == EXACT_INSTRUMENT_URL
        if plan.source_id == "instrument_fallback":
            return plan.url == FALLBACK_INSTRUMENTS_URL
        return False

    def _write_attempt_ledger(self) -> None:
        self._write_json(
            "requests.json",
            {
                "mission_id": "OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001",
                "attempt_count": len(self._attempts),
                "attempt_limit": MAX_GET_ATTEMPTS,
                "redirects_followed": 0,
                "retries": 0,
                "requests": self._attempts,
            },
        )

    def _write_json(self, name: str, value: object) -> None:
        output_dir = self._output_dir
        if output_dir is None:
            raise CaptureError("capture output directory has not been initialized")
        encoded = json.dumps(
            value,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            default=_json_default,
        ).encode("utf-8")
        path = output_dir / name
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"invalid JSON constant: {value}")


def _utc_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise CaptureError("capture timestamps must be UTC-aware")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        summary = SourceCaptureRunner().run(DEFAULT_OUTPUT_DIR)
    except (CaptureError, OSError) as exc:
        print(f"capture stopped: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "public_get_attempts": summary["public_get_attempts"],
                "fallback_used": summary["fallback_used"],
                "metadata_status": summary["metadata_status"],
                "output_dir": str(DEFAULT_OUTPUT_DIR),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
