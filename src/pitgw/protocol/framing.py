"""Strict, byte-bounded JSON Lines without transport dependencies."""

import json
import math
from collections.abc import Iterator
from typing import Never, cast

VERSION = 1
BOOTSTRAP_MAX_BYTES = 4096
MAX_NESTING = 32
_SURROGATE_PREFIXES = frozenset(b"d" + bytes([digit]) for digit in b"89abcdef")


class ProtocolError(ValueError):
    """Malformed protocol data. Error messages never echo wire data."""


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("duplicate JSON object key")
        result[key] = value
    return result


def _nonfinite(_: str) -> Never:
    raise ProtocolError("non-finite JSON number")


def _number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        return _nonfinite(text)
    return value


def _check_json(value: object, depth: int = 0) -> None:
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ProtocolError("invalid Unicode in JSON string") from None
    elif isinstance(value, (dict, list)):
        if depth >= MAX_NESTING:
            raise ProtocolError("JSON nesting limit exceeded")
        if isinstance(value, dict):
            for key, item in cast(dict[object, object], value).items():
                if not isinstance(key, str):
                    raise ProtocolError("JSON object keys must be strings")
                _check_json(key)
                _check_json(item, depth + 1)
        else:
            for item in cast(list[object], value):
                _check_json(item, depth + 1)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ProtocolError("non-finite JSON number")
    elif value is not None and type(value) not in (int, bool):
        raise ProtocolError("unsupported JSON value")


def _check_wire(data: bytes) -> None:
    depth = 0
    in_string = False
    escaped = False
    for index, character in enumerate(data):
        if in_string:
            if escaped:
                if (
                    character == 117
                    and data[index + 1 : index + 3].lower() in _SURROGATE_PREFIXES
                ):
                    raise ProtocolError("surrogate escape in JSON string")
                escaped = False
            elif character == 92:
                escaped = True
            elif character == 34:
                in_string = False
        elif character == 34:
            in_string = True
        elif character in (91, 123):
            depth += 1
            if depth > MAX_NESTING:
                raise ProtocolError("JSON nesting limit exceeded")
        elif character in (93, 125):
            depth -= 1
            if depth < 0:
                raise ProtocolError("malformed JSON record")


def decode_frame(frame: bytes, max_bytes: int) -> dict[str, object]:
    """Decode exactly one complete LF-terminated JSON object."""
    if not frame.endswith(b"\n") or frame.count(b"\n") != 1:
        raise ProtocolError("expected a single complete JSON Lines record")
    if len(frame) - 1 > max_bytes:
        raise ProtocolError("frame byte limit exceeded")
    _check_wire(frame)
    try:
        value: object = json.loads(
            frame[:-1].decode("utf-8"),
            object_pairs_hook=_pairs,
            parse_constant=_nonfinite,
            parse_float=_number,
        )
    except ProtocolError:
        raise
    except (ValueError, RecursionError):
        raise ProtocolError("malformed JSON record") from None
    if not isinstance(value, dict):
        raise ProtocolError("JSON record must be an object")
    _check_json(value)
    return cast(dict[str, object], value)


def encode_frame(value: object, max_bytes: int) -> bytes:
    """Encode exactly one JSON object and enforce the serialized byte limit."""
    if not isinstance(value, dict):
        raise ProtocolError("JSON record must be an object")
    _check_json(value)
    try:
        frame = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise ProtocolError("cannot encode JSON record") from None
    if len(frame) > max_bytes:
        raise ProtocolError("frame byte limit exceeded")
    return frame + b"\n"


class FrameReader:
    """Accumulate partial records up to the configured per-frame byte limit."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._partial = bytearray()
        self._closed = False

    def feed(self, chunk: bytes) -> Iterator[dict[str, object]]:
        """Yield complete objects. A framing error permanently closes this reader."""
        if self._closed:
            raise ProtocolError("frame reader is closed")
        start = 0
        try:
            while start < len(chunk):
                end = chunk.find(b"\n", start)
                stop = len(chunk) if end < 0 else end
                if len(self._partial) + stop - start > self.max_bytes:
                    raise ProtocolError("frame byte limit exceeded")
                self._partial.extend(memoryview(chunk)[start:stop])
                if end < 0:
                    break
                self._partial.append(10)
                value = decode_frame(bytes(self._partial), self.max_bytes)
                self._partial.clear()
                start = end + 1
                yield value
        except ProtocolError:
            self._closed = True
            self._partial.clear()
            raise

    def finish(self) -> None:
        """Close the reader and reject an incomplete frame at EOF."""
        self._closed = True
        if self._partial:
            self._partial.clear()
            raise ProtocolError("incomplete frame at EOF")
