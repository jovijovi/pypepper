"""Signed domain events with JSON marshal."""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from typing import Any

from pypepper.common.security.crypto import digest
from pypepper.common.security.crypto.elliptic.ecdsa import ecdsa
from pypepper.common.utils import time, uuid
from pypepper.event.interfaces import IData, IEvent, IHeader, IPayload

DEFAULT_MAX_EVENT_BYTES = 1024 * 1024
_MISSING = object()
_ENVELOPE_KEYS = frozenset({"data", "signature"})
_DATA_KEYS = frozenset({"flow", "name", "src", "header", "payload"})
_HEADER_KEYS = frozenset(IHeader.__slots__)
_PAYLOAD_KEYS = frozenset(IPayload.__slots__)


def _slots_match(lhs: object, rhs: object, slots: tuple[str, ...]) -> bool:
    return all(getattr(lhs, attr, _MISSING) == getattr(rhs, attr, _MISSING) for attr in slots)


def _check_unmarshal_size(raw: str | bytes, max_bytes: int | None) -> None:
    if max_bytes is None:
        return
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer or None")
    if isinstance(raw, bytes):
        size = len(raw)
    else:
        if len(raw) > max_bytes:
            raise ValueError(f"event JSON exceeds max_bytes limit ({max_bytes})")
        try:
            size = len(raw.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise ValueError("invalid event JSON") from exc
    if size > max_bytes:
        raise ValueError(f"event JSON exceeds max_bytes limit ({max_bytes})")


def _validate_keys(mapping: dict[str, Any], expected: frozenset[str], section: str) -> None:
    keys = set(mapping.keys())
    missing = sorted(expected - keys)
    if missing:
        raise ValueError(f"event {section} missing required fields: {', '.join(missing)}")
    extra = sorted(keys - expected)
    if extra:
        raise ValueError(f"event {section} contains unexpected fields: {', '.join(extra)}")


def _require_str(mapping: dict[str, Any], field: str) -> str:
    value = mapping.get(field)
    if not isinstance(value, str):
        raise ValueError(f"event field {field!r} must be a string")
    return value


def _optional_str(mapping: dict[str, Any], field: str) -> str | None:
    value = mapping.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"event field {field!r} must be a string or null")
    return value


def _decode_optional_b64(value: Any, field: str, *, allow_empty: bool = True) -> bytes | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"event field {field!r} must be a base64 string or null")
    if not allow_empty and value == "":
        raise ValueError(f"event field {field!r} must not be empty")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError(f"invalid base64 encoding for event field {field!r}") from exc


class Header(IHeader):
    __slots__ = ()

    default_version = "1"

    def __init__(self) -> None:
        self.namespace = ""
        self.request_id = ""
        self.sender = ""
        self.id = uuid.new_uuid()
        self.timestamp = time.get_utc_datetime()
        self.version = self.default_version

    @classmethod
    def _from_dict(cls, raw_header: dict[str, Any]) -> Header:
        _validate_keys(raw_header, _HEADER_KEYS, "header")
        header = cls.__new__(cls)
        header.id = _require_str(raw_header, "id")
        header.namespace = _require_str(raw_header, "namespace")
        header.timestamp = _require_str(raw_header, "timestamp")
        header.version = _require_str(raw_header, "version")
        header.request_id = _optional_str(raw_header, "request_id")
        header.sender = _require_str(raw_header, "sender")
        return header

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, IHeader):
            return NotImplemented
        return _slots_match(self, other, IHeader.__slots__)


class Payload(IPayload):
    __slots__ = ()

    def __init__(self, dict_: dict[str, Any] | None = None) -> None:
        self.id = ""
        self.category = ""
        self.digest = None
        self.raw = None
        if dict_:
            for key, value in dict_.items():
                if key not in IPayload.__slots__:
                    raise ValueError(f"unknown payload field: {key!r}")
                setattr(self, key, value)

    @classmethod
    def _from_dict(cls, raw_payload: dict[str, Any]) -> Payload:
        _validate_keys(raw_payload, _PAYLOAD_KEYS, "payload")
        payload = cls.__new__(cls)
        payload.id = _require_str(raw_payload, "id")
        payload.category = _require_str(raw_payload, "category")
        payload.digest = _decode_optional_b64(raw_payload["digest"], "payload.digest")
        payload.raw = _decode_optional_b64(raw_payload["raw"], "payload.raw")
        return payload

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, IPayload):
            return NotImplemented
        return _slots_match(self, other, IPayload.__slots__)


class Data(IData):
    __slots__ = ()

    def __init__(self) -> None:
        self.flow = ""
        self.name = ""
        self.src = ""
        self.header = Header()
        self.payload = Payload()

    @classmethod
    def _from_dict(cls, raw_data: dict[str, Any]) -> Data:
        _validate_keys(raw_data, _DATA_KEYS, "data")
        raw_header = raw_data["header"]
        if not isinstance(raw_header, dict):
            raise ValueError("event data missing 'header' object")
        raw_payload = raw_data["payload"]
        if not isinstance(raw_payload, dict):
            raise ValueError("event data missing 'payload' object")

        data = cls.__new__(cls)
        data.flow = _require_str(raw_data, "flow")
        data.name = _require_str(raw_data, "name")
        data.src = _require_str(raw_data, "src")
        data.header = Header._from_dict(raw_header)
        data.payload = Payload._from_dict(raw_payload)
        return data

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, IData):
            return NotImplemented
        return _slots_match(self, other, IData.__slots__)


def _data_to_dict(data: IData) -> dict[str, Any]:
    header = data.header
    payload = data.payload
    return {
        "flow": data.flow,
        "name": data.name,
        "src": data.src,
        "header": {
            "id": header.id,
            "namespace": header.namespace,
            "timestamp": header.timestamp.isoformat()
            if isinstance(header.timestamp, datetime)
            else str(header.timestamp),
            "version": header.version,
            "request_id": header.request_id,
            "sender": header.sender,
        },
        "payload": {
            "id": payload.id,
            "category": payload.category,
            "digest": base64.b64encode(payload.digest).decode("ascii")
            if isinstance(payload.digest, (bytes, bytearray))
            else payload.digest,
            "raw": base64.b64encode(payload.raw).decode("ascii")
            if isinstance(payload.raw, (bytes, bytearray))
            else payload.raw,
        },
    }


class Event(IEvent):
    __slots__ = ()

    def __init__(self, data: IData | None = None, sig: bytes | None = None) -> None:
        if not data:
            self.data = Data()
        else:
            self.data = data
        self.signature = sig

    def set_event_id(self, event_id: str) -> None:
        self.data.header.id = event_id

    def set_event_namespace(self, namespace: str) -> None:
        self.data.header.namespace = namespace

    def set_event_version(self, version: str) -> None:
        self.data.header.version = version

    def set_request_id(self, req_id: str) -> None:
        self.data.header.request_id = req_id

    def set_sender(self, sender: str) -> None:
        self.data.header.sender = sender

    def set_flow(self, flow: str) -> None:
        self.data.flow = flow

    def set_name(self, name: str) -> None:
        self.data.name = name

    def set_src(self, src: str) -> None:
        self.data.src = src

    def set_payload(self, payload: IPayload) -> None:
        self.data.payload = payload

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, IEvent):
            return NotImplemented
        return _slots_match(self, other, IEvent.__slots__)

    def add_payload(self, payload_id: str, category: str, raw: bytes, hash_alg: str | None = None) -> None:
        """Set payload metadata, bytes, and optional digest (clears digest when omitted)."""
        if not payload_id:
            raise ValueError("payload ID is empty")
        if not category:
            raise ValueError("category is empty")
        if not raw:
            raise ValueError("payload raw is empty")

        computed_digest = digest.get(raw, hash_alg) if hash_alg else None
        self.data.payload.id = payload_id
        self.data.payload.category = category
        self.data.payload.raw = raw
        self.data.payload.digest = computed_digest

    def _canonical_bytes(self) -> bytes:
        """Stable JSON encoding used for signing and marshaling."""
        payload = _data_to_dict(self.data)
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def sign(self, certificate: bytes, hash_alg: str, passphrase: bytes | None = None) -> bytes:
        sig = ecdsa.sign(self._canonical_bytes(), certificate, hash_alg, passphrase)
        self.signature = sig
        return sig

    def verify(self, certificate: bytes, hash_alg: str) -> bool:
        if self.signature is None:
            return False
        return ecdsa.verify(self._canonical_bytes(), certificate, self.signature, hash_alg)

    def marshal(self) -> str:
        body = _data_to_dict(self.data)
        envelope = {
            "data": body,
            "signature": base64.b64encode(self.signature).decode("ascii") if self.signature else None,
        }
        return json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def unmarshal(
        cls,
        raw: str | bytes,
        *,
        max_bytes: int | None = DEFAULT_MAX_EVENT_BYTES,
    ) -> Event:
        """Reconstruct an Event (including binary payload and signature) from marshaled JSON."""
        if not isinstance(raw, (str, bytes)):
            raise ValueError("event payload must be a JSON string or UTF-8 bytes")
        _check_unmarshal_size(raw, max_bytes)
        try:
            envelope = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise ValueError("invalid event JSON") from exc

        if not isinstance(envelope, dict):
            raise ValueError("event envelope must be a JSON object")
        _validate_keys(envelope, _ENVELOPE_KEYS, "envelope")

        raw_data = envelope["data"]
        if not isinstance(raw_data, dict):
            raise ValueError("event envelope missing 'data' object")

        data = Data._from_dict(raw_data)
        sig = _decode_optional_b64(envelope["signature"], "signature", allow_empty=False)
        return cls(data=data, sig=sig)


def new(name: str | None = None, src: str | None = None) -> Event:
    evt = Event()
    if name is not None:
        evt.set_name(name)
    if src is not None:
        evt.set_src(src)
    return evt


def unmarshal(raw: str | bytes, *, max_bytes: int | None = DEFAULT_MAX_EVENT_BYTES) -> Event:
    """Unmarshal a JSON string or UTF-8 bytes into an Event."""
    return Event.unmarshal(raw, max_bytes=max_bytes)
