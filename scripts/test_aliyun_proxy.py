#!/usr/bin/env python3
"""只用回环地址验证实例代理配置及官方 SDK 的 SOCKS5/HTTPS 请求。"""

import datetime as dt
import json
import os
import socket
import socketserver
import sqlite3
import ssl
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_DATA = tempfile.TemporaryDirectory(prefix="cdt-proxy-test-")
os.environ["CDT_DATA_DIR"] = _DATA.name

from app import aliyun, api, db, repo, security, settings, shift  # noqa: E402


SERVER = {
    "label": "测试实例",
    "access_key_id": "LTAIFakeProxyTest",
    "access_key_secret": "fake-aliyun-secret",
    "region_id": "cn-hongkong",
    "instance_id": "i-proxy-test",
}


def tls_fixture(path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CDT loopback test")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain) for domain in (
            "ecs.cn-hongkong.aliyuncs.com", "cdt.aliyuncs.com", "business.aliyuncs.com",
        )]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = path / "test-ca.pem"
    key_path = path / "test-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context, cert_path


class SocksHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(8)
        try:
            self.exchange()
        except (EOFError, OSError):
            # TLS 校验失败和连接中断会让对端提前关闭 socket。
            pass

    def exchange(self):
        with self.request.makefile("rb") as incoming:
            version, count = incoming.read(2)
            assert version == 5
            methods = incoming.read(count)
            credentials = self.server.credentials
            method = 2 if credentials else 0
            assert method in methods
            self.request.sendall(bytes((5, method)))
            if credentials:
                version, length = incoming.read(2)
                assert version == 1
                username = incoming.read(length)
                password = incoming.read(incoming.read(1)[0])
                if (username, password) != credentials:
                    self.request.sendall(b"\x01\x01")
                    return
                self.request.sendall(b"\x01\x00")

            assert incoming.read(4) == b"\x05\x01\x00\x03", "必须由代理解析阿里云域名"
            host = incoming.read(incoming.read(1)[0]).decode("ascii")
            port = int.from_bytes(incoming.read(2), "big")
            assert port == 443
            self.request.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")

        # 在同一个 socket 上模拟阿里云 HTTPS 响应，夹具不转发任何数据。
        with self.server.tls.wrap_socket(self.request, server_side=True) as tls:
            with tls.makefile("rb") as http:
                line = http.readline().decode("ascii")
                params = parse_qs(urlsplit(line.split()[1]).query)
                action = params["Action"][0]
                self.server.actions.append((host, action))
                response = self.server.responses[action]
                body = json.dumps(response).encode("utf-8")
                tls.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
                )


@contextmanager
def socks_fixture(tls, *, credentials=None, status="Running", instance_id=SERVER["instance_id"]):
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), SocksHandler) as proxy:
        proxy.tls = tls
        proxy.credentials = credentials
        proxy.actions = []
        proxy.responses = {
            "DescribeInstances": {"Instances": {"Instance": [{"InstanceId": instance_id, "Status": status}]}},
            "ListCdtInternetTraffic": {"TrafficDetails": []},
            "QueryAccountBalance": {"Data": {"AvailableAmount": "100.00"}},
            "DescribeInstanceBill": {"Data": {"Items": []}},
            "StartInstances": {},
            "StopInstances": {},
        }
        thread = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield proxy
        finally:
            proxy.shutdown()
            thread.join()


def connection_payload(proxy, username="", password=""):
    return {
        **SERVER,
        "proxy": {
            "host": "127.0.0.1", "port": proxy.server_address[1], "username": username, "password": password,
        },
    }


class ProxyStorageTests(unittest.TestCase):
    def setUp(self):
        db.init_db()
        db.execute("DELETE FROM servers")

    def test_upgrade_preserves_existing_instance(self):
        with sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row
            conn.executescript("\n".join(line for line in db.SCHEMA.splitlines() if "proxy_" not in line))
            conn.execute(
                "INSERT INTO servers(label, access_key_id, access_key_secret, region_id, instance_id) "
                "VALUES ('legacy', 'id', '', 'cn-hongkong', 'i-legacy')"
            )
            db._migrate(conn)
            self.assertIsNone(repo._server_row(conn.execute("SELECT * FROM servers").fetchone())["proxy"])

    def test_saved_credentials_and_editing(self):
        password = "secret' @:/% 密"
        proxy = {"host": "[2001:0db8::1]", "port": 1080, "username": "proxy-user", "password": password}
        server_id = repo.upsert_server({**SERVER, "proxy": proxy})
        stored = db.query_one("SELECT proxy_password FROM servers WHERE id=?", (server_id,))["proxy_password"]
        self.assertTrue(stored.startswith("v1:"))
        self.assertEqual(security.decrypt(stored), password)
        expected = {"host": "2001:db8::1", "port": 1080, "username": "proxy-user", "password_configured": True}
        self.assertEqual(repo.get_server(server_id)["proxy"], expected)
        self.assertEqual(api.server_summary(repo.get_server(server_id, decrypt_secret=True))["proxy"], {
            **expected, "read_error": "",
        })

        edit = {**SERVER, "id": server_id, "access_key_id": "", "access_key_secret": ""}
        repo.upsert_server(edit)
        edit["proxy"] = {**proxy, "password": ""}
        repo.upsert_server(edit)
        runtime = repo.connection_test_account(edit)
        self.assertEqual(runtime["access_key_secret"], SERVER["access_key_secret"])
        self.assertEqual(runtime["proxy"]["encrypted_password"], stored)
        with self.assertRaisesRegex(ValueError, "请填写 SOCKS5 密码"):
            repo.upsert_server({**edit, "proxy": {**edit["proxy"], "port": 1081}})

        repo.upsert_server({**edit, "proxy": {**edit["proxy"], "username": ""}})
        self.assertFalse(repo.get_server(server_id)["proxy"]["password_configured"])
        repo.upsert_server({**edit, "proxy": None})
        self.assertIsNone(repo.get_server(server_id)["proxy"])

    def test_invalid_proxy_values_are_rejected_for_save_and_probe(self):
        proxy = {"host": "proxy.example.com", "port": 1080, "username": "user", "password": "secret"}
        for field, value in (
            ("host", "socks5://user@proxy.example.com"), ("host", "proxy.example.com/path"),
            ("port", True), ("port", 1080.5), ("port", 65536), ("username", ""), ("password", "密" * 86),
        ):
            with self.subTest(field=field, value=value):
                payload = {**SERVER, "proxy": {**proxy, field: value}}
                with self.assertRaises(ValueError):
                    repo.upsert_server(payload)
                with self.assertRaises(ValueError):
                    repo.connection_test_account(payload)


class ProxyTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tls, cls.ca = tls_fixture(Path(_DATA.name))

    def setUp(self):
        settings_patch = patch.object(settings, "DRY_RUN", False)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)

        getaddrinfo = socket.getaddrinfo

        def loopback_only(host, *args, **kwargs):
            self.assertEqual(host, "127.0.0.1", "禁止从代理测试连接外部地址")
            return getaddrinfo(host, *args, **kwargs)

        dns_patch = patch.object(socket, "getaddrinfo", loopback_only)
        dns_patch.start()
        self.addCleanup(dns_patch.stop)

    def test_routes_are_isolated_for_reads_writes_and_billing(self):
        credentials = ("租户@a".encode(), "p:/ #%字".encode())
        with (
            socks_fixture(self.tls, credentials=credentials) as primary,
            socks_fixture(self.tls, status="Stopped") as secondary,
            patch.dict(os.environ, {"ALIBABA_CLOUD_CA_BUNDLE": str(self.ca), "HTTP_PROXY": "http://invalid.test",
                                    "HTTPS_PROXY": "http://invalid.test", "NO_PROXY": "*"}),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = repo.connection_test_account(connection_payload(primary, *(value.decode() for value in credentials)))
            second = repo.connection_test_account(connection_payload(secondary))
            futures = [pool.submit(aliyun.get_instance, account, probe=True) for account in (first, second)]
            self.assertEqual([future.result().status for future in futures], ["Running", "Stopped"])
            self.assertEqual(aliyun.test_connection(first), {"ecs": {"status": "ok"}, "cdt": {"status": "no_data"}})
            aliyun.start_instance(first)
            aliyun.stop_instance(first)
            aliyun.get_instance_bill(first, "2026-11")
            self.assertEqual(aliyun.get_account_balance(first)["amount"], 100)
            self.assertEqual(aliyun.get_account_balance(second)["amount"], 100)
            self.assertEqual(secondary.actions, [
                ("ecs.cn-hongkong.aliyuncs.com", "DescribeInstances"),
                ("business.aliyuncs.com", "QueryAccountBalance"),
            ])
            self.assertEqual(primary.actions[-6:], [
                ("ecs.cn-hongkong.aliyuncs.com", "DescribeInstances"),
                ("cdt.aliyuncs.com", "ListCdtInternetTraffic"),
                ("ecs.cn-hongkong.aliyuncs.com", "StartInstances"),
                ("ecs.cn-hongkong.aliyuncs.com", "StopInstances"),
                ("business.aliyuncs.com", "DescribeInstanceBill"),
                ("business.aliyuncs.com", "QueryAccountBalance"),
            ])

            wrong = repo.connection_test_account(connection_payload(primary, "wrong", "bad password"))
            bad, good = [pool.submit(aliyun.test_connection, item) for item in (wrong, second)]
            for check in bad.result().values():
                self.assertEqual(check["status"], "error")
                self.assertIn("SOCKS5 代理认证失败", check["message"])
                self.assertNotIn("bad password", check["message"])
            self.assertEqual(good.result()["ecs"]["status"], "ok")

    def test_probe_checks_tls_and_matches_instance_id(self):
        with socks_fixture(self.tls, instance_id="i-other") as proxy, patch.dict(os.environ):
            os.environ.pop("ALIBABA_CLOUD_CA_BUNDLE", None)
            account = repo.connection_test_account(connection_payload(proxy))
            self.assertIn("TLS", aliyun.test_connection(account)["ecs"]["message"])
            os.environ["ALIBABA_CLOUD_CA_BUNDLE"] = str(self.ca)
            result = aliyun.test_connection(account)
            self.assertIn("请检查实例 ID 与地域", result["ecs"]["message"])
            self.assertEqual(result["cdt"]["status"], "no_data")

    def test_unreachable_proxy_preserves_last_reading_and_does_not_block_other_instance(self):
        db.init_db()
        db.execute("DELETE FROM servers")
        with (
            socket.socket() as offline,
            socks_fixture(self.tls) as online,
            patch.dict(os.environ, {"ALIBABA_CLOUD_CA_BUNDLE": str(self.ca)}),
        ):
            offline.bind(("127.0.0.1", 0))
            bad_id = repo.upsert_server({**SERVER, "proxy": {"host": "127.0.0.1", "port": offline.getsockname()[1]}})
            good_id = repo.upsert_server(connection_payload(online))
            repo.update_server_runtime(bad_id, traffic=32, status="Running")
            shift.engine.reconcile_idle_limits(repo.get_settings(), dt.datetime.now(dt.timezone.utc), set(), set())
            stale = repo.get_server(bad_id)
            self.assertEqual((stale["traffic_used"], stale["instance_status"]), (32, "Running"))
            self.assertIn("SOCKS5 出口连接失败", api.server_summary(stale)["proxy"]["read_error"])
            self.assertEqual(repo.get_server(good_id)["instance_status"], "Running")


if __name__ == "__main__":
    unittest.main(verbosity=2)
