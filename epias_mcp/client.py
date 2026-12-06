"""Thin client for the EPİAŞ Transparency Platform (Şeffaflık Platformu 2.0).

Auth flow (https://seffaflik.epias.com.tr/electricity-service/technical/en/index.html#_adding_security_information_to_requests):
  1. POST username/password (form-encoded) to https://giris.epias.com.tr/cas/v1/tickets
     -> 201 Created, body is the ticket text "TGT-...". TTL: 2 hours.
  2. Send that TGT as the "TGT" header on every data request (POST, JSON body).
  3. The docs say a missing/invalid TGT gets a redirect to the login page and list only
     200 / 400 / 500 for data endpoints. Probed on 5 Dec 2026: no TGT and a bogus TGT both
     return 401 with a JSON body ({"status": "401 UNAUTHORIZED", ...}), no redirect.
     So 401 is the auth failure; a 3xx to the login host is treated the same way
     (documented behaviour, kept defensively); any other 3xx is unexpected -> EpiasError.

Design decisions (5 Dec):
  - Refresh reactively: get a new TGT only when a request comes back as "not authenticated".
  - Retry once with a fresh TGT; if it fails again, stop and raise (bad credentials),
    never loop - the CAS server can block clients that request tickets too often.
  - No print(): in a stdio MCP server stdout is the protocol channel. Log to stderr via logging.
"""

from __future__ import annotations

import logging
import os
from urllib.parse import urlparse
import requests

log = logging.getLogger(__name__)

CAS_URL = "https://giris.epias.com.tr/cas/v1/tickets"
BASE_URL = "https://seffaflik.epias.com.tr/electricity-service"



class EpiasError(RuntimeError):
    """Base error class."""
    
class EpiasAuthError(EpiasError):
    """Raised when EPİAŞ rejects our credentials (even with a fresh ticket)."""


class EpiasClient:
    def __init__(self, username: str | None = None, password: str | None = None, timeout: float = 30.0):
        self.username = username or os.environ.get("EPIAS_USERNAME")
        self.password = password or os.environ.get("EPIAS_PASSWORD")
        if not self.username or not self.password:
            raise EpiasAuthError("EPIAS_USERNAME / EPIAS_PASSWORD are not set (see .env.example)")
        self.timeout = timeout
        self.session = requests.Session()
        self._tgt: str | None = None

    # ------------------------------------------------------------------ auth + requests
    def _new_tgt(self) -> str:
        """Request a fresh TGT from the CAS server and return it.

        - POST form data {"username": ..., "password": ...} to CAS_URL,
          headers: Content-Type application/x-www-form-urlencoded, Accept text/plain.
        - Success is HTTP 201; the ticket is the response text (strip it).
        - 401 means wrong username/password -> EpiasAuthError.
        - Any other status (CAS down, unexpected page) -> EpiasError with the status code.
        """

        form_data = {"username":self.username, "password": self.password}
        resp = self.session.post(CAS_URL, data=form_data, timeout=self.timeout, headers={"Accept": "text/plain"})
        if resp.status_code == 201:
            if resp.text.strip().startswith("TGT-"):
                return resp.text.strip()
            else:
                raise EpiasError("Unexpected format for the TGT")
        elif resp.status_code == 401:
            raise EpiasAuthError("EPİAŞ rejected the credentials")
        else:
            raise EpiasError(f"unexpected CAS response {resp.status_code}")
        
    @staticmethod
    def _is_auth_failure(resp: requests.Response) -> bool:
        """True if this data-endpoint response means 'not authenticated'.

        Observed: 401 (JSON body). Documented: a redirect whose Location is on the login
        host (compared by parsed hostname). Any other 3xx is not an auth failure.
        """
        if resp.status_code == 401:
            return True

        elif resp.is_redirect and urlparse(resp.headers.get("Location")).hostname == "giris.epias.com.tr":
            return True

        else:
            return False
          

    def post(self, path: str, body: dict) -> dict:
        """POST `body` as JSON to BASE_URL + path with the TGT header and return parsed JSON.

        - Get a TGT if we don't have one yet.
        - Send the request WITHOUT following redirects (allow_redirects=False).
        - If _is_auth_failure(resp): get a new TGT and retry exactly once.
          If the retry also fails auth -> raise EpiasAuthError.
        - Otherwise raise_for_status() (4xx / 5xx), raise EpiasError on any other redirect
          (raise_for_status ignores 3xx), and return resp.json().
        """
        if self._tgt is None:
            self._tgt = self._new_tgt()

        resp = self.session.post(BASE_URL+path, json = body, headers= {"TGT": self._tgt}, allow_redirects=False, timeout = self.timeout)
        if self._is_auth_failure(resp):
            self._tgt = self._new_tgt()

            resp = self.session.post(BASE_URL+path, json = body, headers= {"TGT": self._tgt}, allow_redirects=False, timeout = self.timeout)
            if self._is_auth_failure(resp):
                raise EpiasAuthError("EPİAŞ rejected the credentials")       

        resp.raise_for_status()
        if resp.is_redirect:
            raise EpiasError(f"Unexpected redirect to {resp.headers.get('Location')}")
        else:
            resp_json = resp.json()
        return resp_json

