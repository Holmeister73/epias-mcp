"""Offline tests for EpiasClient: fake server responses, no account needed.

Run:  .venv/Scripts/python.exe -m pytest -q
The client must send every HTTP call through self.session (so the fake can intercept it).
"""
import json

import pytest
import requests

from epias_mcp.client import CAS_URL, BASE_URL, EpiasAuthError, EpiasClient, EpiasError

PATH = "/v1/markets/dam/data/mcp"


def make_resp(status, body=None, headers=None, text=None):
    r = requests.Response()
    r.status_code = status
    if body is not None:
        r._content = json.dumps(body).encode()
        r.headers["Content-Type"] = "application/json"
    else:
        r._content = (text or "").encode()
    r.headers.update(headers or {})
    r.url = "https://example.invalid"
    return r


class FakeSession:
    """Plays back scripted responses: one queue for the CAS server, one for data calls."""

    def __init__(self, cas, data):
        self.cas, self.data = list(cas), list(data)
        self.cas_calls, self.data_calls = [], []

    def post(self, url, **kw):
        if url == CAS_URL:
            self.cas_calls.append(kw)
            return self.cas.pop(0)
        assert url == BASE_URL + PATH, f"unexpected URL {url}"
        self.data_calls.append(kw)
        return self.data.pop(0)


def client_with(cas, data):
    c = EpiasClient(username="u", password="p")
    c.session = FakeSession(cas, data)
    return c


OK = {"items": [{"price": 2500.0}]}
TGT1, TGT2 = make_resp(201, text="TGT-1\n"), make_resp(201, text="TGT-2")
UNAUTH = make_resp(401, body={"status": "401 UNAUTHORIZED"})
LOGIN_REDIRECT = make_resp(302, headers={"Location": "https://giris.epias.com.tr/cas/login?service=x"})


def test_happy_path_sends_tgt_header_and_json_body():
    c = client_with([TGT1], [make_resp(200, body=OK)])
    assert c.post(PATH, {"a": 1}) == OK
    call = c.session.data_calls[0]
    assert call["headers"]["TGT"] == "TGT-1"          # header, stripped
    assert call["json"] == {"a": 1}
    assert call.get("allow_redirects") is False
    assert "params" not in call or not call["params"]  # ticket never in the URL
    assert call.get("timeout")                          # never wait forever


def test_ticket_is_reused_across_calls():
    c = client_with([TGT1], [make_resp(200, body=OK), make_resp(200, body=OK)])
    c.post(PATH, {}); c.post(PATH, {})
    assert len(c.session.cas_calls) == 1
    assert len(c.session.data_calls) == 2               # one request per call, no double send


def test_expired_ticket_refreshes_and_retries_once():
    c = client_with([TGT1, TGT2], [UNAUTH, make_resp(200, body=OK)])
    assert c.post(PATH, {}) == OK
    assert len(c.session.cas_calls) == 2
    assert c.session.data_calls[1]["headers"]["TGT"] == "TGT-2"


def test_login_redirect_counts_as_auth_failure():
    c = client_with([TGT1, TGT2], [LOGIN_REDIRECT, make_resp(200, body=OK)])
    assert c.post(PATH, {}) == OK


def test_second_auth_failure_raises_and_stops():
    c = client_with([TGT1, TGT2], [UNAUTH, UNAUTH])
    with pytest.raises(EpiasAuthError):
        c.post(PATH, {})
    assert len(c.session.cas_calls) == 2 and len(c.session.data_calls) == 2


def test_wrong_password_raises_without_data_call():
    c = client_with([make_resp(401, text="bad creds")], [])
    with pytest.raises(EpiasAuthError):
        c.post(PATH, {})
    assert c.session.data_calls == []

def test_html_tgt_raises_without_data_call():
    c = client_with([make_resp(201, text="<html>login page</html>")], [])
    with pytest.raises(EpiasError):
        c.post(PATH, {})
    assert c.session.data_calls == []

def test_cas_unexpected_status_does_not_return_none():
    c = client_with([make_resp(200, text="<html>login page</html>")], [])
    with pytest.raises(Exception):
        c.post(PATH, {})


@pytest.mark.parametrize("status", [400, 404, 500, 503])
def test_http_errors_raise_without_retry(status):
    c = client_with([TGT1], [make_resp(status, text="err")])
    with pytest.raises(requests.HTTPError):
        c.post(PATH, {})
    assert len(c.session.cas_calls) == 1 and len(c.session.data_calls) == 1


def test_other_redirect_raises_and_names_location():
    c = client_with([TGT1], [make_resp(302, headers={"Location": "https://elsewhere.example/x"})])
    with pytest.raises(Exception, match="elsewhere.example"):
        c.post(PATH, {})


def test_nothing_printed_to_stdout(capsys):
    c = client_with([TGT1, TGT2], [UNAUTH, make_resp(200, body=OK)])
    c.post(PATH, {})
    assert capsys.readouterr().out == ""
