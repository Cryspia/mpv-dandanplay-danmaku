"""Select and query DandanPlay v2 routes without sharing credentials."""

from __future__ import annotations

import gzip
import http.client
import json
import os
import time
from typing import NamedTuple
import urllib.error
import urllib.parse
import urllib.request


DDP_API = "https://api.dandanplay.net"
KALOSCOPE_API = "https://danmaku.kaloscope.org"
DEFAULT_CORS_PROXY = "https://ddplay-api.930524.xyz/cors/"
USER_AGENT = "mpv-dandanplay-danmaku/1.0"


class Route(NamedTuple):
    name: str
    base: str

    def request(self, path: str, cfg: dict, sign):
        headers = {"Accept": "application/json", "Accept-Encoding": "gzip",
                   "User-Agent": USER_AGENT}
        if self.name == "direct":
            headers.update(sign(urllib.parse.urlsplit(path).path,
                                cfg["app_id"], cfg["app_secret"]))
        return urllib.request.Request(self.base + path, headers=headers)


def _api_base(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("danmaku-config.json: api_base must be a string")
    base = value.strip()
    if not base:
        return ""
    try:
        parsed = urllib.parse.urlsplit(base)
        if (parsed.scheme in ("http", "https") and parsed.hostname
                and parsed.username is None and parsed.password is None
                and "?" not in base and "#" not in base and "\\" not in base
                and not any(ch.isspace() or ord(ch) < 32 for ch in base)
                and (parsed.port is None or parsed.port > 0)):
            base = base.rstrip("/")
            return base[:-7] if base.endswith("/api/v2") else base
    except ValueError:
        pass
    raise ValueError("danmaku-config.json: api_base must be an HTTP(S) URL without credentials, a query, or a fragment")


def routes_for(cfg: dict) -> tuple[Route, ...]:
    mode = os.environ.get("DANMAKU_API_ROUTE", "").strip().lower() or "auto"
    if mode not in ("auto", "api", "kaloscope", "cors", "direct"):
        raise ValueError("DANMAKU_API_ROUTE must be auto, api, kaloscope, cors, or direct")
    if mode == "kaloscope":
        return (Route("api", KALOSCOPE_API),)
    if mode in ("direct", "auto"):
        if cfg["app_id"] and cfg["app_secret"]:
            # Keep official credentials and the titles they access off public proxies.
            return (Route("direct", DDP_API),)
        if mode == "direct":
            raise ValueError("DANMAKU_API_ROUTE=direct requires AppId and AppSecret")

    cors = cfg["cors_proxy"] or DEFAULT_CORS_PROXY
    cors_route = Route("cors", cors.rstrip("/") + "/" + DDP_API)
    if mode == "cors":
        return (cors_route,)
    custom = _api_base(cfg["api_base"])
    if not custom:
        if mode == "api":
            raise ValueError("DANMAKU_API_ROUTE=api requires api_base")
        return (cors_route,)
    primary = Route("api", custom)
    if mode == "auto" and custom == KALOSCOPE_API:
        # Both proxies use official episode IDs; unrelated compatible APIs may not.
        return primary, cors_route
    return (primary,)


def _transient_status(code: int) -> bool:
    return code in (408, 429) or 500 <= code < 600


def _request_json(request, timeout: float):
    deadline = time.monotonic() + timeout
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = bytearray()
        while True:
            chunk = response.read1(64 * 1024)
            if time.monotonic() >= deadline:
                raise TimeoutError("DandanPlay response download timed out")
            if not chunk:
                break
            body.extend(chunk)
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            body = gzip.decompress(body)
        data = json.loads(body)
    if isinstance(data, dict):
        code = data.get("errorCode")
        if isinstance(code, str) and code.isascii() and code.isdecimal() and len(code) == 3:
            code = int(code)
        if isinstance(code, int) and _transient_status(code):
            raise urllib.error.HTTPError(request.full_url, code, "API error", {}, None)
    return data


def fetch_json(path: str, cfg: dict, sign, log, *, timeout: float = 15.0):
    routes = routes_for(cfg)
    attempts = 3 if len(routes) == 1 else 1
    for index, route in enumerate(routes):
        for attempt in range(attempts):
            try:
                return _request_json(route.request(path, cfg, sign), timeout)
            except urllib.error.HTTPError as exc:
                if not _transient_status(exc.code):
                    raise
                exc.close()
                if index == len(routes) - 1 and (exc.code == 429 or attempt == attempts - 1):
                    raise
                reason = f"HTTP {exc.code}"
            except (OSError, http.client.HTTPException, EOFError, ValueError) as exc:
                if index == len(routes) - 1 and attempt == attempts - 1:
                    raise
                reason = type(exc).__name__
            if attempt + 1 < attempts:
                log(f"{route.name} route failed ({reason}); retrying")
                time.sleep((0.7, 1.8)[attempt])
            elif index + 1 < len(routes):
                log(f"{route.name} route failed ({reason}); falling back to {routes[index + 1].name}")
    raise AssertionError("no danmaku route attempted")
