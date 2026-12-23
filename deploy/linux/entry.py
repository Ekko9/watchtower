"""Network boundary for new single-host deployments, without a proxy dependency."""
import ipaddress
import os
from urllib.parse import urlsplit

from watchtower.main import app as backend

allowed = [ipaddress.ip_network(value) for value in os.environ["WATCH_ALLOWED"].split(",")]


async def app(scope, receive, send):
    if scope["type"] == "http":
        headers = dict(scope["headers"])
        origin = headers.get(b"origin")
        host = headers.get(b"host", b"").lower()
        client = ipaddress.ip_address(scope["client"][0])
        try:
            host_ip = ipaddress.ip_address(urlsplit("http://" + host.decode("ascii")).hostname)
            accepted = host_ip == ipaddress.ip_address(scope["server"][0])
        except (ValueError, TypeError, UnicodeError):
            accepted = False
        if (not accepted or not any(client in net for net in allowed)
                or origin and origin.lower() != b"http://" + host
                or headers.get(b"sec-fetch-site") == b"cross-site" and scope["method"] != "GET"):
            await send({"type": "http.response.start", "status": 403, "headers": []})
            await send({"type": "http.response.body", "body": b"Access denied"})
            return
    await backend(scope, receive, send)
