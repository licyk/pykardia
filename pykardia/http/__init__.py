"""Standard HTTP and WebSocket client service."""

from pykardia.http.body import Body
from pykardia.http.config import HttpConfig, Redirect, RequestConfig
from pykardia.http.event_stream import EventStream, ServerSentEvent, parse_event_stream
from pykardia.http.service import ClientSocket, Http, HttpError, HttpExt, HttpPlugin, HttpResponse

__all__: list[str] = [
    "Body",
    "ClientSocket",
    "EventStream",
    "Http",
    "HttpConfig",
    "HttpError",
    "HttpExt",
    "HttpPlugin",
    "HttpResponse",
    "Redirect",
    "RequestConfig",
    "ServerSentEvent",
    "parse_event_stream",
]
