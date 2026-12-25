"""The controller client: GET only, HTTPS only, certificate checks on, no redirects, bounded,
and the password in no output. A fake TLS layer stands in for the network."""

import ast
import json
import secrets
import ssl
import unittest
from pathlib import Path

from fake_controller import PATH_OF, FakeHttps, reply
from wifi_analyzer import controller_client as cc

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "pw-" + secrets.token_hex(8)  # random per run: a test value, not a credential
SETTINGS = cc.ConnectionSettings("controller.example", 443, "reader")
LISTS = ("ap-name-mac-map", "capwap-data", "radio-oper-data", "rrm-measurement")


def client(routes=None, **kw):
    fake = FakeHttps(routes)
    return cc.Client(SETTINGS, cc.Secret(PASSWORD), https_handler=fake, **kw), fake


def all_ok():
    return {PATH_OF[n]: reply({"k": [n]}) for n in LISTS}


def forbidden_calls(source: str) -> list[str]:
    """Every use of a way to send something other than GET: a method= or data= argument, a
    non-GET method name, or an import of a lower-level HTTP or socket module."""
    bad = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.keyword) and node.arg in ("method", "data", "body"):
            bad.append(f"argument {node.arg}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.upper() in {"POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
                bad.append(f"string {node.value}")
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
            for name in names:
                if name.split(".")[0] in {"socket", "requests", "subprocess", "ftplib"}:
                    bad.append(f"import {name}")
                if name == "http.client" or (name == "client" and node.module == "http"):
                    bad.append("import http.client")
    return bad


class GetOnlyTests(unittest.TestCase):
    def test_every_request_is_a_get_without_a_body(self):
        c, fake = client(all_ok())
        c.fetch_all()
        self.assertEqual(len(fake.requests), 4)  # one request per list
        for method, url, _headers, data in fake.requests:
            self.assertEqual(method, "GET")
            self.assertIsNone(data)
            self.assertTrue(url.startswith("https://controller.example:443/restconf/data/"))
        self.assertEqual([r[1].rsplit("/", 1)[-1] for r in fake.requests][0], "ap-name-mac-map")

    def test_the_request_asks_for_yang_data_json(self):
        c, fake = client(all_ok())
        c.get_json("capwap-data")
        headers = {k.lower(): v for k, v in fake.requests[0][2].items()}
        self.assertEqual(headers["accept"], "application/yang-data+json")
        self.assertTrue(headers["authorization"].startswith("Basic "))

    def test_a_request_cannot_carry_a_method_or_a_body(self):
        with self.assertRaises(TypeError):
            cc._GetRequest("https://host.example/x", data=b"x")
        with self.assertRaises(TypeError):
            cc._GetRequest("https://host.example/x", method="POST")
        self.assertEqual(cc._GetRequest("https://host.example/x").get_method(), "GET")

    def test_the_client_module_has_no_way_to_send_anything_else(self):
        source = (ROOT / "wifi_analyzer" / "controller_client.py").read_text(encoding="utf-8")
        self.assertEqual(forbidden_calls(source), [])

    def test_the_guard_bites(self):
        self.assertTrue(forbidden_calls("urllib.request.Request(u, method='POST')"))
        self.assertTrue(forbidden_calls("urllib.request.Request(u, data=b'x')"))
        self.assertTrue(forbidden_calls("x = 'delete'"))
        self.assertTrue(forbidden_calls("import socket"))
        self.assertTrue(forbidden_calls("from http import client"))
        self.assertEqual(forbidden_calls("x = 'GET'"), [])

    def test_only_the_client_module_touches_the_network(self):
        found = []
        for path in sorted((ROOT / "wifi_analyzer").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mods = [node.module or ""]
                for m in mods:
                    if m.split(".")[0] in {"urllib", "http", "socket", "ssl"}:
                        found.append((path.name, m))
        self.assertTrue(found)  # the guard collected something
        for name, mod in found:
            if mod.startswith("urllib"):
                self.assertIn(
                    name,
                    {"controller_client.py"},
                    f"{name} imports {mod}",
                )


class TlsTests(unittest.TestCase):
    def test_context_verifies_certificates_and_names(self):
        ctx = cc.make_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertGreaterEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_there_is_no_option_to_turn_verification_off(self):
        source = (ROOT / "wifi_analyzer" / "controller_client.py").read_text(encoding="utf-8")
        for needle in ("CERT_NONE", "_create_unverified_context", "check_hostname = False"):
            self.assertNotIn(needle, source)
        with self.assertRaises(TypeError):
            cc.make_ssl_context("", verify=False)
        with self.assertRaises(TypeError):
            cc.ConnectionSettings("controller.example", 443, "u", verify=False)

    def test_the_default_opener_uses_that_context(self):
        c = cc.Client(SETTINGS, cc.Secret("x"))
        https = [h for h in c._opener.handlers if h.__class__.__name__ == "HTTPSHandler"]
        self.assertEqual(len(https), 1)
        self.assertEqual(https[0]._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(https[0]._context.check_hostname)

    def test_a_missing_ca_file_is_a_clear_config_error(self):
        with self.assertRaises(cc.ControllerError) as ctx:
            cc.make_ssl_context("/path/to/missing-ca.pem")
        self.assertEqual(ctx.exception.kind, "config")
        self.assertIn("CA", str(ctx.exception))

    def test_a_failed_verification_says_so_and_how_to_fix_it(self):
        err = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed")
        err.verify_message = "self-signed certificate"
        import urllib.error

        c, _ = client({PATH_OF["capwap-data"]: urllib.error.URLError(err)})
        with self.assertRaises(cc.ControllerError) as ctx:
            c.get_json("capwap-data")
        self.assertEqual(ctx.exception.kind, "cert")
        text = str(ctx.exception)
        self.assertIn("certificate", text)
        self.assertIn("self-signed certificate", text)
        self.assertIn("CA", text)
        self.assertNotIn(PASSWORD, text)


class RedirectTests(unittest.TestCase):
    def test_a_redirect_is_refused_and_nothing_is_sent_elsewhere(self):
        other = "https://other.example/restconf/data/x"
        routes = {PATH_OF["capwap-data"]: reply(b"", 302, {"Location": other})}
        c, fake = client(routes)
        with self.assertRaises(cc.ControllerError) as ctx:
            c.get_json("capwap-data")
        self.assertEqual(ctx.exception.kind, "redirect")
        self.assertEqual(len(fake.requests), 1)
        self.assertTrue(all("other.example" not in r[1] for r in fake.requests))
        self.assertNotIn(PASSWORD, str(ctx.exception))

    def test_every_redirect_code_is_refused(self):
        for code in (301, 302, 303, 307, 308):
            routes = {PATH_OF["capwap-data"]: reply(b"", code, {"Location": "/elsewhere"})}
            c, fake = client(routes)
            with self.assertRaises(cc.ControllerError, msg=str(code)):
                c.get_json("capwap-data")
            self.assertEqual(len(fake.requests), 1, code)

    def test_the_opener_has_no_proxy_and_no_following_handler(self):
        c = cc.Client(SETTINGS, cc.Secret("x"))
        names = {h.__class__.__name__ for h in c._opener.handlers}
        self.assertNotIn("ProxyHandler", names)
        self.assertNotIn("HTTPRedirectHandler", names)
        self.assertNotIn("HTTPBasicAuthHandler", names)
        self.assertNotIn("FileHandler", names)
        self.assertNotIn("HTTPHandler", names)  # plain http does not exist


class SettingsTests(unittest.TestCase):
    def test_parse_host_forms(self):
        self.assertEqual(cc.parse_host("host.example"), ("host.example", 443))
        self.assertEqual(cc.parse_host(" host.example:8443 "), ("host.example", 8443))
        self.assertEqual(cc.parse_host("192.0.2.10"), ("192.0.2.10", 443))
        self.assertEqual(cc.parse_host("[2001:db8::1]:444"), ("2001:db8::1", 444))

    def test_bad_hosts_are_refused_before_anything_is_sent(self):
        bad = [
            "",
            "http://host.example",
            "https://host.example",
            "host.example/path",
            "user@host.example",
            "host.example:0",
            "host.example:70000",
            "host.example:x",
            "host example",
            "host.example?x=1",
            "host.example#f",
            "host\\example",
            "host.example\nx",
            "ho$t.example",
            "a" * 300,
        ]
        for text in bad:
            with self.assertRaises(cc.ControllerError, msg=repr(text)) as ctx:
                cc.parse_host(text)
            self.assertEqual(ctx.exception.kind, "config")

    def test_bad_user_names_are_refused(self):
        for user in ("", "a:b", "a\nb", "x" * 200):
            with self.assertRaises(cc.ControllerError, msg=repr(user)):
                cc.Client(cc.ConnectionSettings("host.example", 443, user), cc.Secret("x"))

    def test_an_empty_password_is_refused(self):
        with self.assertRaises(cc.ControllerError):
            cc.Client(SETTINGS, cc.Secret(""))


class SecretTests(unittest.TestCase):
    def test_the_password_is_in_no_text_form(self):
        secret = cc.Secret(PASSWORD)
        c = cc.Client(SETTINGS, secret, https_handler=FakeHttps())
        for obj in (secret, c, SETTINGS):
            for text in (repr(obj), str(obj), f"{obj}", f"{obj!r:>80}"):
                self.assertNotIn(PASSWORD, text)
        self.assertNotIn(PASSWORD, repr(vars(c)))

    def test_it_cannot_be_pickled_or_copied_into_a_file(self):
        import copy
        import pickle

        secret = cc.Secret(PASSWORD)
        with self.assertRaises(TypeError):
            pickle.dumps(secret)
        with self.assertRaises(TypeError):
            copy.deepcopy(secret)
        with self.assertRaises(TypeError):
            json.dumps(secret)

    def test_no_error_message_holds_the_password(self):
        import urllib.error

        cases = {
            "401": reply(b"", 401),
            "403": reply(b"", 403),
            "500": reply(b"", 500),
            "conn": urllib.error.URLError(ConnectionRefusedError(61, "refused")),
            "timeout": urllib.error.URLError(TimeoutError("timed out")),
            "badjson": reply(b"{" + PASSWORD.encode()),
        }
        for name, route in cases.items():
            c, _ = client({PATH_OF["capwap-data"]: route})
            try:
                c.get_json("capwap-data")
            except cc.ControllerError as exc:
                self.assertNotIn(PASSWORD, str(exc), name)
                self.assertNotIn(PASSWORD, repr(exc), name)
                self.assertNotIn("Basic", str(exc), name)
            else:
                self.fail(name)

    def test_the_header_is_built_per_request_not_kept_in_the_opener(self):
        c, fake = client(all_ok())
        c.get_json("capwap-data")
        self.assertNotIn(PASSWORD, repr(c._opener.addheaders))


class ResponseTests(unittest.TestCase):
    def test_too_large_a_response_is_refused(self):
        body = b'{"a": "' + b"x" * 5000 + b'"}'
        c, _ = client({PATH_OF["capwap-data"]: reply(body)}, max_bytes=1000)
        with self.assertRaises(cc.ControllerError) as ctx:
            c.get_json("capwap-data")
        self.assertEqual(ctx.exception.kind, "too-large")

    def test_the_read_never_asks_for_more_than_the_cap_plus_one(self):
        reads = []

        class Spy:
            def __init__(self, data):
                self.data = data

            def read(self, n=-1):
                reads.append(n)
                return self.data[:n]

        with self.assertRaises(cc.ControllerError):
            cc._read_capped(Spy(b"x" * 10), 4, lambda: 0.0, 60.0)
        self.assertTrue(reads and all(0 < n <= 5 for n in reads), reads)

    def test_the_deadline_stops_a_slow_response(self):
        ticks = iter([0.0, 1.0, 100.0, 200.0, 300.0])

        class Slow:
            def read(self, n=-1):
                return b"x"

        with self.assertRaises(cc.ControllerError) as ctx:
            cc._read_capped(Slow(), 10_000, lambda: next(ticks), 60.0)
        self.assertEqual(ctx.exception.kind, "timeout")

    def test_bad_json_is_a_format_error(self):
        for body in (b"{", b"not json", b'{"a": NaN}', b"\xff\xfe", b"[" * 100000):
            c, _ = client({PATH_OF["capwap-data"]: reply(body)})
            with self.assertRaises(cc.ControllerError, msg=body[:10]) as ctx:
                c.get_json("capwap-data")
            self.assertEqual(ctx.exception.kind, "format")

    def test_no_content_and_not_found_are_an_empty_list(self):
        for route in (reply(b"", 204), reply(b"", 200), reply(b"", 404)):
            c, _ = client({PATH_OF["capwap-data"]: route})
            self.assertIsNone(c.get_json("capwap-data"))

    def test_status_codes_map_to_kinds(self):
        for code, kind in ((401, "auth"), (403, "privilege"), (500, "http"), (503, "http")):
            c, _ = client({PATH_OF["capwap-data"]: reply(b"", code)})
            with self.assertRaises(cc.ControllerError, msg=str(code)) as ctx:
                c.get_json("capwap-data")
            self.assertEqual(ctx.exception.kind, kind)

    def test_an_unknown_list_name_is_refused(self):
        c, fake = client()
        with self.assertRaises(KeyError):
            c.get_json("../../something")
        self.assertEqual(fake.requests, [])

    def test_fetch_all_collects_the_four_lists_and_notes_the_missing(self):
        routes = all_ok()
        routes[PATH_OF["rrm-measurement"]] = reply(b"", 404)
        c, fake = client(routes)
        got = c.fetch_all()
        self.assertEqual(set(got.docs), set(LISTS))
        self.assertIsNone(got.docs["rrm-measurement"])
        self.assertIn("rrm-measurement", got.notes)
        self.assertEqual(len(fake.requests), 4)

    def test_a_fatal_error_stops_before_the_other_lists(self):
        routes = all_ok()
        routes[PATH_OF["ap-name-mac-map"]] = reply(b"", 401)
        c, fake = client(routes)
        with self.assertRaises(cc.ControllerError) as ctx:
            c.fetch_all()
        self.assertEqual(ctx.exception.kind, "auth")
        self.assertEqual(len(fake.requests), 1)

    def test_a_non_fatal_error_on_one_list_does_not_stop_the_rest(self):
        routes = all_ok()
        routes[PATH_OF["capwap-data"]] = reply(b"", 500)
        c, fake = client(routes)
        got = c.fetch_all()
        self.assertIsNone(got.docs["capwap-data"])
        self.assertIn("capwap-data", got.notes)
        self.assertEqual(len(fake.requests), 4)


class PollingTests(unittest.TestCase):
    def test_auto_refresh_is_never_faster_than_30_seconds(self):
        self.assertEqual(cc.MIN_AUTO_REFRESH_S, 30)
        for asked, want in ((0, 0), (None, 0), (-5, 0), (1, 30), (29, 30), (30, 30), (60, 60)):
            self.assertEqual(cc.clamp_auto_refresh(asked), want, asked)
        self.assertEqual(cc.clamp_auto_refresh(10**9), cc.MAX_AUTO_REFRESH_S)


if __name__ == "__main__":
    unittest.main()
