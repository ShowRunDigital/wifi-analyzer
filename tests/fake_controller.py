"""A stand-in for the TLS layer: an HTTPS handler that answers from a table and records every
request. Nothing here opens a socket; no test contacts a host."""

import email.message
import io
import json
import urllib.request
import urllib.response

BASE = "/restconf/data/"
AP_OPER = BASE + "Cisco-IOS-XE-wireless-access-point-oper:access-point-oper-data/"
RRM = BASE + "Cisco-IOS-XE-wireless-rrm-oper:rrm-oper-data/rrm-measurement"
PATH_OF = {
    "ap-name-mac-map": AP_OPER + "ap-name-mac-map",
    "capwap-data": AP_OPER + "capwap-data",
    "radio-oper-data": AP_OPER + "radio-oper-data",
    "rrm-measurement": RRM,
}


def reply(body, status=200, headers=None):
    if not isinstance(body, bytes):
        body = json.dumps(body).encode("utf-8")
    return status, dict(headers or {}), body


class FakeHttps(urllib.request.BaseHandler):
    """routes: path -> (status, headers, body), or an exception to raise."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.requests = []  # (method, full_url, headers, data)

    def https_open(self, req):
        self.requests.append((req.get_method(), req.full_url, dict(req.header_items()), req.data))
        route = self.routes.get(req.selector)
        if route is None:
            route = reply(b"", 404)
        if isinstance(route, BaseException):
            raise route
        status, headers, body = route
        msg = email.message.Message()
        for key, value in headers.items():
            msg[key] = value
        resp = urllib.response.addinfourl(io.BytesIO(body), msg, req.full_url, status)
        resp.msg = "x"
        return resp
