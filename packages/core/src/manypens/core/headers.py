"""Security headers for every response.

Content-Security-Policy without 'unsafe-inline' and 'unsafe-eval': scripts, styles, fonts, and
connections only from the instance itself; images also as blob:/data: (export, pasted images); no
embedding in other sites. In addition X-Content-Type-Options, Referrer-Policy, X-Frame-Options,
Permissions-Policy, Cross-Origin-Opener-Policy, Cross-Origin-Resource-Policy and, under https,
Strict-Transport-Security. The application sets them itself instead of leaving them to a reverse
proxy, so they apply in every environment and in the tests.

Cross-Origin-Resource-Policy same-origin: the browser refuses a response of the instance to a page
of another origin (another host, or another scheme or port of the same host) that embeds it as an
image, a script, a style, or a medium, so such a page cannot show the images of a board with the
cookies of the person who opens it. The pages of the instance load only from the instance itself.
The policy applies to requests without CORS only: what the instance offers other origins through
CORS, such as the metadata of OAuth, stays readable for them, and navigations (links, the redirects
of OAuth) are not affected.
"""

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; font-src "
    "'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)

BASE = {
    b"content-security-policy": CSP.encode(),
    b"x-content-type-options": b"nosniff",
    b"referrer-policy": b"no-referrer",
    b"x-frame-options": b"DENY",
    b"permissions-policy": b"camera=(), microphone=(), geolocation=(), payment=()",
    b"cross-origin-opener-policy": b"same-origin",
    b"cross-origin-resource-policy": b"same-origin",
}
HSTS = (b"strict-transport-security", b"max-age=31536000; includeSubDomains")


class SecurityHeaders:
    """ASGI middleware: sets the headers on every HTTP response (existing headers of the same name
    are replaced)."""

    def __init__(self, app, https: bool) -> None:
        self.app = app
        self.extra = dict(BASE)
        if https:
            self.extra[HSTS[0]] = HSTS[1]

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() not in self.extra
                ]
                headers.extend(self.extra.items())
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, wrapped)
