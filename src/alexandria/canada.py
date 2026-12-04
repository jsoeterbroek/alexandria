"""Authenticated downloads from Project Gutenberg Canada.

Canada serves scanned editions as PDFs behind a World Public Library login.
The login endpoint is protected by reCAPTCHA v3, which rejects ordinary
scripted logins, so the session is normally established in a browser and its
``npl.session`` cookie exported to a Netscape cookie file.  Credentials plus an
optional ``X-Captcha`` token can still be supplied through the environment.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import unquote, urljoin

from bs4 import BeautifulSoup
from curl_cffi import requests

USER_AGENT = "alexandria/0.1 (personal Project Gutenberg ZIM collection)"
COOKIE_ENV = "GUTENBERG_CA_COOKIES"
USERNAME_ENV = "GUTENBERG_CA_USERNAME"
PASSWORD_ENV = "GUTENBERG_CA_PASSWORD"
CAPTCHA_ENV = "GUTENBERG_CA_CAPTCHA"
LOGIN_URL = "https://gutenberg.ca/api/auth/login"
FILE_URL = "https://gutenberg.ca/api/books/{id}/file?download=true"


class CanadaError(RuntimeError):
    """The Canada session is missing or a download failed."""


def _numeric_id(book_url: str) -> str | None:
    match = re.search(r"/eBooks/WPLBN0*(\d+)", book_url, re.IGNORECASE)
    return match.group(1) if match else None


def book_path(href: str) -> str:
    """Return the ``/eBooks/...`` path from a login or direct Canada link."""
    marker = "returnTo="
    if marker in href:
        return unquote(href.split(marker, 1)[1].split("&", 1)[0])
    return href


class CanadaSession:
    """Cookie-backed HTTP session for gutenberg.ca."""

    def __init__(self, cache_dir: Path, cookie_file: Path | None = None) -> None:
        self.cache_dir = cache_dir
        self.cookie_file = Path(
            os.environ.get(COOKIE_ENV) or cookie_file or cache_dir / "gutenberg-ca-cookies.txt"
        ).expanduser()
        self._session: requests.Session | None = None
        self._reason = ""
        self._login_attempted = False

    def _cookies(self) -> dict[str, str]:
        if not self.cookie_file.is_file():
            return {}
        cookies: dict[str, str] = {}
        try:
            for line in self.cookie_file.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#"):
                    continue
                fields = line.split("\t")
                if len(fields) >= 7 and fields[0].lstrip(".") == "gutenberg.ca":
                    cookies[fields[5]] = fields[6]
        except OSError:
            return {}
        return cookies

    def _client(self) -> requests.Session:
        if self._session is None:
            self._session = requests.Session(impersonate="chrome")
            for name, value in self._cookies().items():
                self._session.cookies.set(name, value, domain="gutenberg.ca", path="/")
        return self._session

    @property
    def available(self) -> bool:
        return bool(self._cookies().get("npl.session"))

    @property
    def reason(self) -> str:
        return self._reason

    def _save(self) -> None:
        cookies = self._client().cookies.get_dict()
        if not cookies:
            return
        self.cookie_file.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# Netscape HTTP Cookie File", ""]
        for name, value in cookies.items():
            lines.append("\t".join(["gutenberg.ca", "FALSE", "/", "TRUE", "0", name, value]))
        self.cookie_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.cookie_file.chmod(0o600)

    def login(self) -> bool:
        """Try the documented username/password login, including a captcha token."""
        username = os.environ.get(USERNAME_ENV)
        password = os.environ.get(PASSWORD_ENV)
        if not username or not password:
            self._reason = (
                f"no Canada session cookie; export it to {self.cookie_file} or set {USERNAME_ENV}/{PASSWORD_ENV}"
            )
            return False
        headers = {"Accept": "application/json", "X-Requested-With": "npl"}
        captcha = os.environ.get(CAPTCHA_ENV)
        if captcha:
            headers["X-Captcha"] = captcha
        try:
            response = self._client().post(
                LOGIN_URL,
                json={"username": username, "password": password, "remember": True},
                headers=headers,
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001 - login failures are reported, not raised
            self._reason = f"Canada login failed: {exc}"
            return False
        if response.status_code != 200:
            try:
                detail = response.json().get("reason") or response.json().get("message")
            except ValueError:
                detail = response.text[:200]
            self._reason = (
                f"Canada login failed ({detail or response.status_code}); export a session cookie to {self.cookie_file}"
            )
            return False
        self._save()
        if not self.available:
            self._reason = "Canada login returned no npl.session cookie"
            return False
        return True

    def ensure(self) -> bool:
        if self.available:
            return True
        if self._login_attempted:
            return False
        self._login_attempted = True
        return self.login()

    def _get(self, url: str, timeout: float = 120.0) -> bytes:
        try:
            response = self._client().get(url, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - network failures become CanadaError
            raise CanadaError(f"could not download {url}: {exc}") from exc
        if response.status_code != 200:
            raise CanadaError(f"could not download {url}: HTTP {response.status_code}")
        return bytes(response.content)

    def fetch_file(self, url: str, cache_key: Path) -> Path:
        target = self.cache_dir / cache_key
        if target.is_file() and target.stat().st_size > 0:
            return target
        payload = self._get(url)
        if not payload:
            raise CanadaError(f"empty response from {url}")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.{os.getpid()}.part")
        partial.write_bytes(payload)
        partial.replace(target)
        return target

    def download_url(self, book_url: str) -> str:
        """Turn a Canada book record into its PDF download endpoint."""
        book_id = _numeric_id(book_url)
        if book_id is not None:
            return FILE_URL.format(id=book_id)
        # Fall back to the link on the record page when the id is unusual.
        page = self._get(book_url)
        soup = BeautifulSoup(page, "html.parser")
        for anchor in soup.find_all("a", href=True):
            href = str(anchor["href"])
            if "/api/books/" in href and "/file" in href:
                return urljoin(book_url, href)
        raise CanadaError(f"no download link on {book_url}")
