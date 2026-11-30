"""Fetch-style requests, responses, media negotiation and form data."""

from __future__ import annotations

import builtins
import json
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qsl

from multidict import CIMultiDict

from pykardia.core.value import JsonValue
from pykardia.http.body import Body
from pykardia.server.mime import EXTENSIONS


@dataclass(frozen=True)
class Blob:
    """Byte content and its media type."""

    bytes: bytes
    content_type: str = ""


@dataclass(frozen=True)
class FormEntry:
    """A named form field with optional file name."""

    name: str
    value: str | Blob
    filename: str | None = None


class FormData(list[FormEntry]):
    """Ordered form entries preserving repeated names and binary uploads."""

    @classmethod
    async def read(cls, body: Body, content_type: str) -> FormData:
        """Read a multipart or URL-encoded form."""
        raw = await body.bytes()
        mime = content_type.partition(";")[0].strip().lower()
        if mime == "application/x-www-form-urlencoded":
            return cls(
                FormEntry(k, v)
                for k, v in parse_qsl(raw.decode(errors="replace"), keep_blank_values=True)
            )
        if mime != "multipart/form-data":
            raise ValueError("unsupported form content type")
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw
        )
        if not message.is_multipart():
            raise ValueError("invalid multipart form")
        entries = cls()
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not isinstance(name, str):
                continue
            filename = part.get_filename()
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                raise ValueError("invalid multipart field")
            value = (
                Blob(payload, part.get_content_type())
                if filename is not None
                else payload.decode(errors="replace")
            )
            entries.append(FormEntry(name, value, filename))
        return entries

    def encode(self) -> tuple[str, bytes]:
        """Return the content type and its matching multipart payload."""
        boundary = uuid.uuid4().hex
        data = bytearray()
        for entry in self:
            name = entry.name.replace('"', "%22").replace("\r", "%0D").replace("\n", "%0A")
            header = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
            if isinstance(entry.value, Blob):
                filename = (
                    (entry.filename or "blob")
                    .replace('"', "%22")
                    .replace("\r", "%0D")
                    .replace("\n", "%0A")
                )
                mime = entry.value.content_type or "application/octet-stream"
                header += f'; filename="{filename}"\r\nContent-Type: {mime}'
                raw = entry.value.bytes
            else:
                raw = entry.value.encode()
            data.extend(header.encode() + b"\r\n\r\n" + raw + b"\r\n")
        data.extend(f"--{boundary}--\r\n".encode())
        return f"multipart/form-data; boundary={boundary}", bytes(data)


class ValidationError(Exception):
    """A request payload failed application validation."""

    def __init__(self, issues: list[JsonValue]) -> None:
        """Store issues to send in the 422 response."""
        self.issues = issues
        super().__init__("Validation failed")


class Message:
    """Body accessors shared by incoming requests and constructed responses."""

    def __init__(self, headers: CIMultiDict[str], body: Body) -> None:
        """Keep one consumable body slot shared across matched request copies."""
        self.headers = headers
        self._slot: list[Body] = [body]

    def body_used(self) -> bool:
        """Report whether the payload has already been taken."""
        return not self._slot

    def take_body(self) -> Body:
        """Take ownership of the payload once."""
        if not self._slot:
            raise ValueError("body already consumed")
        return self._slot.pop()

    async def bytes(self) -> builtins.bytes:
        """Consume all body bytes."""
        return await self.take_body().bytes()

    async def text(self) -> str:
        """Consume UTF-8 text."""
        return await self.take_body().text()

    async def json(self) -> JsonValue:
        """Consume a JSON document."""
        return await self.take_body().json()

    async def blob(self) -> Blob:
        """Consume the bytes and media type."""
        return Blob(await self.bytes(), self.headers.get("content-type", "").lower())

    async def form_data(self) -> FormData:
        """Parse form fields using the declared content type."""
        return await FormData.read(self.take_body(), self.headers.get("content-type", ""))


class Request(Message):
    """An incoming request and the currently matched path parameters."""

    def __init__(self, method: str, url: str, headers: CIMultiDict[str], body: Body) -> None:
        """Parse the query while preserving duplicate names."""
        super().__init__(headers, body)
        self.method, self.url = method, url
        self.path, _, query = url.partition("?")
        self.query = parse_qsl(query, keep_blank_values=True)
        self.params: JsonValue = None

    async def validate_json(self, validate: Callable[[JsonValue], JsonValue]) -> JsonValue:
        """Decode and validate a JSON body, surfacing structured issues."""
        try:
            return validate(await self.json())
        except (ValueError, UnicodeError) as error:
            raise ValidationError([str(error)]) from error

    def _media(self) -> list[tuple[str, float, int]]:
        """Parse the Accept header into ranges and weights."""
        entries = []
        for order, item in enumerate(self.headers.get("accept", "*/*").split(",")):
            mime, *params = item.strip().lower().split(";")
            quality = next((p.strip()[2:] for p in params if p.strip().startswith("q=")), "1")
            try:
                entries.append((mime, float(quality), order))
            except ValueError:
                continue
        return entries

    def accepted_types(self) -> list[str]:
        """Return accepted media ranges by descending preference."""
        return [mime for mime, q, _ in sorted(self._media(), key=lambda m: -m[1]) if q > 0]

    def accepts(self, types: Iterable[str]) -> str | None:
        """Select the preferred offered MIME type or extension."""
        best: tuple[float, int, int, int] | None = None
        selected = None
        for i, item in enumerate(types):
            if not self.headers.get("accept"):
                return item
            mime = (
                item
                if "/" in item
                else EXTENSIONS.get(item.rsplit(".", 1)[-1].lower(), "").partition(";")[0]
            )
            if not mime:
                continue
            matches = [
                (2 if pattern == mime else 0 if pattern == "*/*" else 1, q, -order)
                for pattern, q, order in self._media()
                if pattern in (mime, "*/*", mime.split("/")[0] + "/*")
            ]
            if matches:
                specificity, quality, order = max(matches)
                score = quality, specificity, order, -i
                if quality > 0 and (best is None or score > best):
                    selected, best = item, score
        return selected


class Response(Message):
    """A mutable response shared through the middleware and route chain."""

    def __init__(self) -> None:
        """Start with an unclaimed 200 response."""
        super().__init__(CIMultiDict(), Body())
        self.status = 200
        self.status_text: str | None = None
        self.claimed = False

    def set_status(self, status: int) -> None:
        """Claim the response with an explicit status."""
        self.status = status
        self.claimed = True

    def set_status_text(self, text: str) -> None:
        """Set a custom reason phrase."""
        if "\r" in text or "\n" in text:
            raise ValueError("invalid status text")
        self.status_text = text

    def ok(self) -> bool:
        """Report success status."""
        return 200 <= self.status < 300

    def redirected(self) -> bool:
        """Report redirection status."""
        return 300 <= self.status < 400

    def set_header(self, name: str, value: str) -> None:
        """Replace a response header."""
        self.headers[name] = value

    def append_header(self, name: str, value: str) -> None:
        """Append another value to a response header."""
        self.headers.add(name, value)

    def set_body(self, body: Body) -> None:
        """Claim the response with an explicit body."""
        self._slot[:] = [body]
        self.claimed = True

    def set_text(self, text: str) -> None:
        """Write a UTF-8 text response."""
        self.headers.setdefault("Content-Type", "text/plain;charset=UTF-8")
        self.set_body(Body(text))

    def set_json(self, value: JsonValue) -> None:
        """Write compact JSON."""
        self.headers.setdefault("Content-Type", "application/json")
        self.set_body(Body(json.dumps(value, ensure_ascii=False, separators=(",", ":"))))

    def set_blob(self, blob: Blob) -> None:
        """Write bytes and their supplied media type."""
        if blob.content_type:
            self.headers.setdefault("Content-Type", blob.content_type)
        self.set_body(Body(blob.bytes))

    def set_form_data(self, form: FormData) -> None:
        """Encode a form and publish its matching boundary."""
        content_type, data = form.encode()
        self.headers["Content-Type"] = content_type
        self.set_body(Body(data))
