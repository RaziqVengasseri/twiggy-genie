"""Headers that tell the browser what our pages may do.

The rules about diet, allergies, money and orders are in app/commerce. This is the layer around them: no foreign script runs in
the page, and no other site can show Twiggy in a hidden frame and make somebody click "Yes, place it".
On Vercel the page itself comes from its file server, so vercel.json sends the same headers. A test compares the two lists.
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

SECURITY_HEADERS = {
    # scripts, styles and connections only from our own address; the icon is a data: picture
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; "
                               "frame-ancestors 'none'",
    "X-Frame-Options": "DENY",  # the same as frame-ancestors, for old browsers
    "X-Content-Type-Options": "nosniff",  # a file is what its type says, and never "perhaps a script"
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",  # the microphone is for voice orders
}
_LOADS_FOREIGN_SCRIPTS = ("/docs", "/redoc")  # FastAPI's API pages, which exist only when Python runs on its own


class SecurityHeaders:
    """Written as plain ASGI: Starlette's BaseHTTPMiddleware can hold back streamed answers, and the chat and /mcp stream."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in _LOADS_FOREIGN_SCRIPTS:
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if scope["path"].startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")  # carts, addresses and orders stay out of every cache
            await send(message)

        await self.app(scope, receive, send_with_headers)
