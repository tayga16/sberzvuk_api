from __future__ import annotations

import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence


GRAPHQL_URL = "https://zvuk.com/api/v1/graphql"
AUTH_REFRESH_URL = "https://id.zvuk.com/web-api/v2/token/refresh"
PROFILE_URL = "https://zvuk.com/api/tiny/profile"
LYRICS_URL = "https://zvuk.com/api/tiny/musixmatch/lyrics"
OPERATIONS_PATH = Path(__file__).with_name("operations.json")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0"
)
_LYRIC_TIMESTAMP = re.compile(r"\[(\d{1,4}):(\d{2})(?:[.:](\d{1,3}))?\]")
_LYRIC_METADATA = re.compile(r"\[[a-zA-Z]+:.*\]")
_DEVICE_LIMIT_MESSAGE = "device id limit exceeded"
_STREAM_TTL_SECONDS = 60


class ZvukError(Exception):
    """Base error raised by the client."""


class ZvukAuthError(ZvukError):
    """The API rejected the current or anonymous session."""


class ZvukHTTPError(ZvukError):
    def __init__(self, status: int, reason: str, body: bytes = b"") -> None:
        self.status = status
        self.reason = reason
        self.body = body
        super().__init__(f"HTTP {status} {reason}")


class GraphQLError(ZvukError):
    def __init__(self, errors: Sequence[Mapping[str, Any]]) -> None:
        self.errors = list(errors)
        messages = "; ".join(str(item.get("message", "GraphQL error")) for item in self.errors)
        super().__init__(messages)


class DeviceLimitExceeded(GraphQLError):
    """Zvuk refused the request because the account reached its device limit."""


@dataclass(slots=True)
class SessionConfig:
    cookie: str | None = field(default=None, repr=False)
    cookie_file: str | Path | None = field(default=None, repr=False)
    auth_token: str | None = field(default=None, repr=False)
    timeout: float = 30.0
    user_agent: str = USER_AGENT
    browser_token: str | None = field(default=None, repr=False)
    device_id: str | None = None

    @classmethod
    def from_env(cls) -> "SessionConfig":
        return cls(
            cookie=os.environ.get("ZVUK_COOKIE"),
            cookie_file=os.environ.get("ZVUK_COOKIE_FILE"),
            auth_token=os.environ.get("ZVUK_AUTH_TOKEN"),
            browser_token=os.environ.get("ZVUK_BROWSER_TOKEN"),
            device_id=os.environ.get("ZVUK_DEVICE_ID"),
        )


@dataclass(frozen=True, slots=True)
class Stream:
    url: str
    is_preview: bool
    quality: str


@dataclass(frozen=True, slots=True)
class LyricLine:
    text: str
    start_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ListeningItem:
    id: str
    title: str
    kind: str
    image_url: str | None = None


def _saved_device_id() -> str:
    state_dir = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_STATE_HOME")
    root = Path(state_dir) if state_dir else Path.home() / ".local" / "state"
    path = root / "SenkoFlowerSDK" / "device-id"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="ascii") as output:
                device_id = str(uuid.uuid4())
                output.write(device_id + "\n")
            return device_id
        except FileExistsError:
            # A second process can open the file while its creator is still writing it.
            for attempt in range(5):
                value = path.read_text(encoding="ascii").strip()
                if value:
                    return str(uuid.UUID(value))
                if attempt < 4:
                    time.sleep(0.05)
    except (OSError, ValueError) as error:
        raise ZvukError("Could not load the SDK device ID. Set ZVUK_DEVICE_ID to an existing ID.") from error
    raise ZvukError("The SDK device ID file is empty. Set ZVUK_DEVICE_ID to an existing ID.")


def _json_object(raw: bytes) -> dict[str, Any]:
    try:
        result = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ZvukError("The API returned an invalid JSON response") from error
    if not isinstance(result, dict):
        raise ZvukError("The API returned an unexpected response")
    return result


def _parse_lyrics(text: str) -> list[LyricLine]:
    lines = []
    for row in text.strip().splitlines():
        line = row.strip()
        times = _LYRIC_TIMESTAMP.findall(line)
        if times:
            words = _LYRIC_TIMESTAMP.sub("", line).strip()
            for minutes, seconds, fraction in times:
                start = int(minutes) * 60_000 + int(seconds) * 1000 + int(fraction.ljust(3, "0"))
                lines.append(LyricLine(words, start))
        elif not _LYRIC_METADATA.fullmatch(line):
            lines.append(LyricLine(line))
    return lines if any(line.text for line in lines) else []


def _stream_url(source: Any, key: str) -> str | None:
    if not isinstance(source, Mapping):
        return None
    value = source.get(key)
    if not isinstance(value, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        return None
    return value if parsed.scheme in {"http", "https"} and parsed.hostname else None


class _SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        origin = urllib.parse.urlsplit(req.full_url)
        target = urllib.parse.urlsplit(newurl)
        if (origin.scheme, origin.netloc) != (target.scheme, target.netloc):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def load_operations(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    payload = json.loads(Path(path or OPERATIONS_PATH).read_text(encoding="utf-8"))
    operations: dict[str, dict[str, Any]] = {}
    for item in payload.get("operations", []):
        name = item.get("name")
        if name:
            operations[str(name)] = item
    return operations


def _read_cookie_source(value: str | Path) -> str:
    candidate = Path(value)
    if candidate.is_file():
        return candidate.read_text(encoding="utf-8-sig")
    return str(value)


def _cookie_from_parts(
    name: str, value: str, domain: str = ".zvuk.com", path: str = "/", *, host_only: bool = False,
) -> http.cookiejar.Cookie:
    domain = domain or ".zvuk.com"
    return http.cookiejar.Cookie(
        version=0,
        name=name.strip(),
        value=value.strip(),
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=not host_only,
        domain_initial_dot=domain.startswith("."),
        path=path or "/",
        path_specified=True,
        secure=True,
        expires=None,
        discard=True,
        comment=None,
        comment_url=None,
        rest={"HttpOnly": None},
        rfc2109=False,
    )


def _cookie_token(jar: http.cookiejar.CookieJar) -> str | None:
    for name in ("AT", "access_token"):
        for cookie in jar:
            if (
                cookie.name == name and cookie.value and not cookie.is_expired()
                and cookie.domain.lower().lstrip(".") in {"zvuk.com", "id.zvuk.com"}
            ):
                return cookie.value
    return None


def load_cookie_jar(source: str | Path | None) -> http.cookiejar.CookieJar:
    jar = http.cookiejar.CookieJar(policy=http.cookiejar.DefaultCookiePolicy(
        strict_ns_domain=http.cookiejar.DefaultCookiePolicy.DomainStrictNonDomain,
    ))
    if not source:
        return jar
    text = _read_cookie_source(source).strip()
    if not text:
        return jar

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None

    if isinstance(parsed, Mapping):
        if {"name", "value"} <= set(parsed):
            parsed = [parsed]
        else:
            parsed = [{"name": str(name), "value": str(value)} for name, value in parsed.items()]

    if isinstance(parsed, list):
        for item in parsed:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name", "")).strip()
            value = str(item.get("value", ""))
            if name:
                jar.set_cookie(
                    _cookie_from_parts(
                        name,
                        value,
                        str(item.get("domain") or ".zvuk.com"),
                        str(item.get("path") or "/"),
                    )
                )
        return jar

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        http_only = line.startswith("#HttpOnly_")
        if line.startswith("#") and not http_only:
            continue
        if http_only:
            line = line.removeprefix("#HttpOnly_")
        fields = line.split("\t")
        if len(fields) >= 7:
            domain, _flag, cookie_path, _secure, _expires, name, value = fields[:7]
            jar.set_cookie(_cookie_from_parts(name, value, domain, cookie_path))
            continue
        for pair in line.split(";"):
            if "=" not in pair:
                continue
            name, value = pair.split("=", 1)
            if name.strip():
                jar.set_cookie(_cookie_from_parts(name, value))
    return jar


class ZvukClient:
    """JSON/GraphQL client with anonymous bootstrap and optional account cookies."""

    def __init__(
        self,
        config: SessionConfig | None = None,
        *,
        operations: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        config = config or SessionConfig.from_env()
        cookie_source = (
            config.cookie_file
            or config.cookie
            or os.environ.get("ZVUK_COOKIE_FILE")
            or os.environ.get("ZVUK_COOKIE")
        )
        auth_token = config.auth_token or os.environ.get("ZVUK_AUTH_TOKEN")

        self.config = config
        self.operations = dict(operations or load_operations())
        self._browser_token_only = config.browser_token is not None
        if config.browser_token is not None:
            token = config.browser_token.strip().strip('"')
            if not re.fullmatch(r"[a-zA-Z0-9._~+/=\-]+", token):
                raise ValueError("Provide the token value from the Zvuk browser profile")
            self._auth_token = token
            self._cookie_jar = load_cookie_jar(None)
            self._cookie_jar.set_cookie(_cookie_from_parts("AT", token, "zvuk.com", host_only=True))
        else:
            self._cookie_jar = load_cookie_jar(cookie_source)
            self._auth_token = (auth_token or "").strip() or _cookie_token(self._cookie_jar)
        self._opener = urllib.request.build_opener(
            _SameOriginRedirect(), urllib.request.HTTPCookieProcessor(self._cookie_jar)
        )
        self._device_id = config.device_id or None
        self._app_instance = str(uuid.uuid4())
        self._imported_credentials = bool(self._auth_token or self._cookie_jar)
        self._session_ready = False
        self._account_session = False
        self._stream_cache: dict[str, tuple[float, Stream]] = {}

    @property
    def account_session(self) -> bool:
        """Whether Zvuk confirmed that the current session belongs to an account."""
        return self._account_session

    def sign_out(self) -> None:
        """Clear the current client's account and cached streams."""
        self._cookie_jar.clear()
        self._auth_token = None
        self._browser_token_only = False
        self._imported_credentials = False
        self._invalidate_session()

    def _invalidate_session(self) -> None:
        self._session_ready = False
        self._account_session = False
        self._stream_cache.clear()

    def _base_headers(self) -> dict[str, str]:
        if self._device_id is None:
            self._device_id = _saved_device_id()
        headers = {
            "User-Agent": self.config.user_agent,
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
            "Origin": "https://zvuk.com",
            "Referer": "https://zvuk.com/",
            "X-Device-Id": self._device_id,
            "X-App-Instance": self._app_instance,
        }
        if self._auth_token:
            headers["X-Auth-Token"] = self._auth_token
        return headers

    def _send(
        self,
        url: str,
        data: bytes | None,
        headers: Mapping[str, str],
    ) -> bytes:
        request = urllib.request.Request(url, data=data, headers=dict(headers))
        try:
            with self._opener.open(request, timeout=self.config.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            body = error.read()
            if error.code == 401:
                raise ZvukAuthError("Zvuk rejected the current session") from error
            raise ZvukHTTPError(error.code, str(error.reason), body) from error
        except urllib.error.URLError as error:
            raise ZvukError(f"Network error: {error.reason}") from error
        except TimeoutError as error:
            raise ZvukError("The Zvuk request timed out") from error

    def refresh_session(self) -> None:
        """Obtain a fresh anonymous token or rotate an imported account session."""
        if self._browser_token_only:
            raise ZvukAuthError("The browser token cannot be refreshed here. Use the current Zvuk profile token.")
        self._invalidate_session()
        headers = self._base_headers()
        headers["Accept"] = "application/json"
        try:
            self._send(AUTH_REFRESH_URL, b"", headers)
        except ZvukAuthError as error:
            raise ZvukAuthError(
                "Could not refresh the Zvuk session. Re-import cookies from a logged-in browser."
            ) from error
        if self._imported_credentials:
            self._auth_token = _cookie_token(self._cookie_jar) or self._auth_token
            self._account_session = self._account_profile() is not None
        self._session_ready = True

    def _ensure_session(self) -> None:
        if self._session_ready:
            return
        if self._browser_token_only:
            self.verify_account()
        elif self._imported_credentials and self._account_profile() is not None:
            self._account_session = True
            self._session_ready = True
        else:
            self.refresh_session()

    def execute(self, operation_name: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Execute a named operation and return its GraphQL ``data`` object."""
        operation = self.operations.get(operation_name)
        if operation is None:
            raise KeyError(f"Unknown GraphQL operation: {operation_name}")

        payload = json.dumps(
            {
                "query": operation["document"],
                "variables": dict(variables or {}),
                "operationName": operation_name,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")

        self._ensure_session()
        for attempt in range(2):
            try:
                headers = self._base_headers()
                headers.update(
                    {
                        "Content-Type": "application/json",
                        "Accept": "application/graphql-response+json",
                        "x-request-id": str(uuid.uuid4()),
                    }
                )
                raw = self._send(GRAPHQL_URL, payload, headers)
                break
            except ZvukAuthError as error:
                self._invalidate_session()
                if self._browser_token_only:
                    raise
                if attempt != 0:
                    raise ZvukAuthError("GraphQL rejected the refreshed session") from error
                self.refresh_session()

        response = _json_object(raw)
        errors = response.get("errors")
        if errors:
            if not isinstance(errors, list) or not all(isinstance(item, dict) for item in errors):
                raise ZvukError("The API returned an invalid GraphQL error")
            if any(str(item.get("message", "")).strip().casefold() == _DEVICE_LIMIT_MESSAGE for item in errors):
                raise DeviceLimitExceeded(errors)
            raise GraphQLError(errors)
        result = response.get("data")
        if result is None:
            return {}
        if not isinstance(result, dict):
            raise ZvukError("The API returned invalid GraphQL data")
        return result

    def _get_json(self, url: str) -> dict[str, Any]:
        headers = self._base_headers()
        headers["Accept"] = "application/json"
        raw = self._send(url, None, headers)
        return _json_object(raw) if raw else {}

    def profile(self) -> dict[str, Any]:
        """Read the profile for the supplied session."""
        profile = self._get_json(PROFILE_URL).get("result")
        if not isinstance(profile, dict):
            raise ZvukError("Zvuk did not return a profile")
        return profile

    def _account_profile(self) -> dict[str, Any] | None:
        try:
            profile = self.profile()
        except ZvukAuthError:
            return None
        except ZvukHTTPError as error:
            if error.status == 403:
                return None
            raise
        anonymous = profile.get("is_anonymous")
        if anonymous is False or (anonymous is None and profile.get("is_registered") is True):
            return profile
        return None

    def verify_account(self) -> dict[str, Any]:
        """Confirm an existing account session without refreshing the supplied token."""
        profile = self._account_profile()
        if profile is None:
            self._invalidate_session()
            raise ZvukAuthError("Zvuk did not confirm the account. Use the current Zvuk profile token.")
        if not self._account_session:
            self._stream_cache.clear()
        self._account_session = True
        self._session_ready = True
        return profile

    def search(self, query: str, limit: int = 30, *, include_artists: bool = True) -> dict[str, list]:
        query = query.strip()
        if not query:
            return {"tracks": [], "artists": []}
        variables = {
            "query": query, "limit": min(max(limit, 1), 50), "tracks": True,
            "artists": include_artists, "releases": False, "playlists": False,
            "books": False, "bookAuthors": False, "episodes": False, "podcasts": False,
        }
        data = self.execute("getSearchAll", variables).get("search") or {}
        return {key: (data.get(key) or {}).get("items") or [] for key in ("tracks", "artists")}

    def search_tracks(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        return self.search(query, limit, include_artists=False)["tracks"]

    def track(self, track_id: str) -> dict[str, Any]:
        rows = self.execute("getShortsTracksInfo", {"ids": [track_id]}).get("getTracks") or []
        for row in rows:
            if isinstance(row, dict):
                return row
        raise ZvukError("Zvuk did not return the track")

    def artist_profile(self, artist_id: str) -> dict[str, Any]:
        rows = self.execute("artist", {"ids": [artist_id], "withPopularTracks": True}).get("getArtists")
        if not rows:
            raise ZvukError("Zvuk did not return the artist")
        return rows[0]

    def release_tracks(self, release_id: str) -> list[dict[str, Any]]:
        rows = self.execute("getReleasesTracks", {"ids": [release_id]}).get("getReleases") or []
        return rows[0].get("tracks") or [] if rows else []

    def playlist_tracks(self, playlist_id: str) -> list[dict[str, Any]]:
        return self.execute("getPlaylistTracks", {"id": playlist_id, "limit": 100}).get("playlistTracks") or []

    def personal_wave(self) -> list[dict[str, Any]]:
        return self.execute("getPersonalWave", {"first": 24}).get("personalWaveContent") or []

    def recent(self) -> list[dict[str, Any]]:
        return self.execute("getListeningRecent", {"limit": 30}).get("listeningRecentV1") or []

    def listening_items(self) -> list[ListeningItem]:
        """Return the recent entries displayed by Senko Flower, without duplicates."""
        items: dict[tuple[str, str], ListeningItem] = {}
        for row in self.recent():
            content = row.get("mediaContent") if isinstance(row, dict) else None
            if not isinstance(content, dict):
                continue
            kind = content.get("__typename")
            if kind == "PersonalWave":
                item = ListeningItem("wave", "Мой поток", "wave")
            elif kind == "FavoriteTracks":
                item = ListeningItem("favorites", "Любимое", "favorites")
            else:
                if kind in ("RadioArtist", "RadioTrack"):
                    kind = kind.removeprefix("Radio")
                    content = content.get(kind.lower())
                if kind not in ("Artist", "Release", "Playlist", "Track") or not isinstance(content, dict):
                    continue
                item_id, title = content.get("id"), content.get("title")
                if not isinstance(item_id, str) or not isinstance(title, str):
                    continue
                release = content.get("release")
                images = (
                    content.get("image"),
                    content.get("coverV1"),
                    release.get("image") if isinstance(release, dict) else None,
                )
                image_url = next((
                    image["src"] for image in images
                    if isinstance(image, dict) and isinstance(image.get("src"), str)
                ), None)
                item = ListeningItem(item_id, title, kind.lower(), image_url)
            items.setdefault((item.kind, item.id), item)
        return list(items.values())

    def listening_tracks(self, item: ListeningItem) -> list[dict[str, Any]]:
        if item.kind == "release":
            return self.release_tracks(item.id)
        if item.kind == "playlist":
            return self.playlist_tracks(item.id)
        if item.kind == "track":
            return [self.track(item.id)]
        return []

    def favorites(self, *, after: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
        """Return the favorite tracks and a cursor for the next page."""
        variables = {"limit": 30}
        if after is not None:
            variables["after"] = after
        data = self.execute("getPaginatedCollection", variables)
        page = (data.get("paginatedCollection") or {}).get("tracks")
        if page is None:
            raise ZvukError("Zvuk did not return favorite tracks")
        items = page.get("items") or []
        cursor = (page.get("page") or {}).get("endCursor")
        return items, cursor if cursor != after and len(items) >= 30 else None

    def favorite_ids(self) -> set[str]:
        rows = (self.execute("getCollectionIds").get("collection") or {}).get("tracks") or []
        return {row["id"] for row in rows if row and row.get("id")}

    def set_favorite(self, track_id: str, favorite: bool) -> None:
        operation = "addItemToCollection" if favorite else "removeItemFromCollection"
        data = self.execute(operation, {"id": track_id, "type": "track"}).get("collection") or {}
        confirmed = data.get("addItemV1") is not None if favorite else data.get("removeItem") is True
        if not confirmed and (track_id in self.favorite_ids()) != favorite:
            raise ZvukError("Zvuk did not confirm the collection update")

    def lyrics(self, track_id: str) -> list[LyricLine]:
        self._ensure_session()
        url = f"{LYRICS_URL}?{urllib.parse.urlencode({'track_id': track_id})}"
        try:
            response = self._get_json(url)
        except ZvukHTTPError as error:
            if error.status == 404:
                return []
            raise
        return _parse_lyrics((response.get("result") or {}).get("lyrics") or "")

    def stream_for(self, track_id: str) -> Stream:
        """Resolve the stream Zvuk grants to this session."""
        now = time.monotonic()
        cached = self._stream_cache.get(track_id)
        if cached and cached[0] > now:
            return cached[1]
        variables = {"ids": [track_id], "quality": "sq", "encodeType": "fp", "useHLSv2": True}
        media = self.execute("getStream", variables).get("mediaContents") or []
        if not isinstance(media, list) or not media or not isinstance(media[0], dict):
            raise ZvukError("Zvuk did not return stream data")
        stream = media[0].get("stream") or {}
        preview = _stream_url(stream, "preview")
        high = _stream_url(stream, "high")
        mid = _stream_url(stream, "mid")
        hls = _stream_url(media[0].get("streamV3") or {}, "hls")
        if high and high != preview:
            result = Stream(high, False, "high")
        elif mid and mid != preview:
            result = Stream(mid, False, "mid")
        elif self._account_session and hls:
            result = Stream(hls, False, "hls")
        elif preview:
            result = Stream(preview, True, "preview")
        else:
            raise ZvukError("Zvuk did not grant a playable stream")
        now = time.monotonic()
        self._stream_cache = {key: entry for key, entry in self._stream_cache.items() if entry[0] > now}
        self._stream_cache[track_id] = (now + _STREAM_TTL_SECONDS, result)
        return result

    def list_operations(self) -> list[dict[str, str]]:
        return [
            {"name": name, "operation": str(item.get("operation", "query"))}
            for name, item in sorted(self.operations.items())
        ]
