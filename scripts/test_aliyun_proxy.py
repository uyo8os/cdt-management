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

from app import aliyun, api, db, repo, security, settings, shift, user_agent  # noqa: E402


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
                headers = {}
                while header := http.readline().decode("latin-1").strip():
                    key, value = header.split(":", 1)
                    headers[key.lower()] = value.strip()
                self.server.actions.append((host, action))
                self.server.user_agents.append((action, headers["user-agent"]))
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
        proxy.user_agents = []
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
            conn.executescript("\n".join(
                line for line in db.SCHEMA.splitlines() if "proxy_" not in line and "ua_" not in line
            ))
            conn.execute(
                "INSERT INTO servers(label, access_key_id, access_key_secret, region_id, instance_id) "
                "VALUES ('legacy', 'id', '', 'cn-hongkong', 'i-legacy')"
            )
            db._migrate(conn)
            self.assertIsNone(repo._server_row(conn.execute("SELECT * FROM servers").fetchone())["proxy"])
            self.assertIsNone(repo._server_row(conn.execute("SELECT * FROM servers").fetchone())["user_agent"])

    def test_user_agent_is_persisted_per_instance_and_only_rerandomizes_explicitly(self):
        first = repo.upsert_server(SERVER)
        original = repo.get_server(first)["user_agent"]
        self.assertIsNotNone(original)
        self.assertEqual(user_agent.validate(original), original)
        edit = {**SERVER, "id": first, "access_key_id": "", "access_key_secret": ""}
        repo.upsert_server(edit)
        self.assertEqual(repo.get_server(first)["user_agent"], original)
        self.assertEqual(repo.connection_test_account(edit)["user_agent"], original)

        # 另一个实例可独立选预设；修改它不能影响第一台。
        other = next(
            {"kernel": p["kernel"], "arch": p["arch"], "python": user_agent.PYTHON_VERSIONS[0]}
            for p in user_agent.KERNEL_PRESETS if p["kernel"] != original["kernel"] or p["arch"] != original["arch"]
        )
        second = repo.upsert_server({
            **SERVER, "instance_id": "i-second", "user_agent": {"mode": "fixed", **other},
        })
        self.assertEqual(repo.get_server(second)["user_agent"], other)
        self.assertEqual(repo.get_server(first)["user_agent"], original)

        draft = user_agent.random_profile()
        preview = repo.connection_test_account({
            **SERVER, "instance_id": "i-third", "user_agent": draft,
        })["user_agent"]
        self.assertEqual(preview, draft)
        third = repo.upsert_server({
            **SERVER, "instance_id": "i-third", "user_agent": preview,
        })
        self.assertEqual(repo.get_server(third)["user_agent"], preview)

        plain = aliyun._client(repo.get_server(second, decrypt_secret=True))
        self.assertEqual(plain.user_agent_header(), f"AlibabaCloud (Linux {other['kernel']};{other['arch']})")
        self.assertEqual(plain.default_user_agent()["Python"], other["python"])
        plain.session.close()

        repo.upsert_server({**edit, "user_agent": None})
        self.assertIsNone(repo.get_server(first)["user_agent"])

    def test_user_agent_reuses_preselected_profile_for_probe_and_save_retries(self):
        server_id = repo.upsert_server(SERVER)
        original = repo.get_server(server_id)["user_agent"]
        draft = user_agent.random_profile(exclude=original)
        self.assertNotEqual(draft, original)
        payload = {**SERVER, "id": server_id, "user_agent": draft}

        with patch.object(user_agent, "random_profile", side_effect=AssertionError("预设已选定")):
            self.assertEqual(repo.connection_test_account(payload)["user_agent"], draft)
            self.assertEqual(repo.get_server(server_id)["user_agent"], original)
            self.assertEqual(repo.connection_test_account(payload)["user_agent"], draft)
            self.assertEqual(repo.upsert_server(payload), server_id)
            self.assertEqual(api.server_summary(repo.get_server(server_id))["user_agent"], draft)
            self.assertEqual(repo.upsert_server(payload), server_id)
            self.assertEqual(repo.get_server(server_id)["user_agent"], draft)

            # 另一窗口只改备注时省略 UA，测试和保存都使用数据库中的最新值。
            remark_only = {**SERVER, "id": server_id, "remark": "来自旧窗口"}
            self.assertEqual(repo.connection_test_account(remark_only)["user_agent"], draft)
            repo.upsert_server(remark_only)
            updated = repo.get_server(server_id)
            self.assertEqual(updated["remark"], "来自旧窗口")
            self.assertEqual(updated["user_agent"], draft)

    def test_user_agent_retired_profile_can_round_trip_without_accepting_new_mixes(self):
        server_id = repo.upsert_server(SERVER)
        profile = api.server_summary(repo.get_server(server_id))["user_agent"]
        current_kernels = tuple(
            item for item in user_agent.KERNEL_PRESETS
            if (item["kernel"], item["arch"]) != (profile["kernel"], profile["arch"])
        )
        payload = {**SERVER, "id": server_id, "user_agent": profile}
        other_python = next(version for version in user_agent.PYTHON_VERSIONS if version != profile["python"])

        with patch.object(user_agent, "KERNEL_PRESETS", current_kernels):
            self.assertEqual(repo.connection_test_account(payload)["user_agent"], profile)
            self.assertEqual(repo.upsert_server(payload), server_id)
            with self.assertRaisesRegex(ValueError, "内核与架构"):
                repo.upsert_server({**payload, "user_agent": {**profile, "python": other_python}})
            self.assertEqual(repo.get_server(server_id)["user_agent"], profile)
            replacement = user_agent.random_profile(exclude=profile)
            self.assertEqual(repo.upsert_server({**payload, "user_agent": replacement}), server_id)
            self.assertEqual(repo.get_server(server_id)["user_agent"], replacement)

    def test_user_agent_rejects_unlisted_or_mismatched_values_for_save_and_probe(self):
        for value in (
            {"mode": "random"},
            {"mode": "fixed", "kernel": "6.8.0-31-generic", "arch": "armv7", "python": "3.13.18"},
            {"kernel": "6.12.116+deb13-amd64", "arch": "aarch64", "python": "3.13.18"},
            {"mode": "fixed", "kernel": "6.8.0-31-generic\r\nInjected: yes", "arch": "x86_64", "python": "3.13.18"},
            {"mode": "fixed", "kernel": "6.8.0-31-generic", "arch": "x86_64", "python": "3.99.0"},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                repo.upsert_server({**SERVER, "user_agent": value})
            with self.subTest(value=value), self.assertRaises(ValueError):
                repo.connection_test_account({**SERVER, "user_agent": value})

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

    def test_saved_user_agent_reaches_all_sdk_requests(self):
        selected = {"kernel": "6.12.116+deb13-arm64", "arch": "aarch64", "python": "3.12.16"}
        with socks_fixture(self.tls) as proxy, patch.dict(os.environ, {"ALIBABA_CLOUD_CA_BUNDLE": str(self.ca)}):
            server_id = repo.upsert_server({
                **connection_payload(proxy), "user_agent": selected,
            })
            account = repo.get_server(server_id, decrypt_secret=True)
            self.assertEqual(aliyun.test_connection(account)["ecs"]["status"], "ok")
            aliyun.start_instance(account)
            aliyun.stop_instance(account)
            aliyun.get_instance_bill(account, "2026-11")
            aliyun.get_account_balance(account, force=True)
            sdk_versions = aliyun.AcsClient.default_user_agent()
            expected = (
                f"AlibabaCloud (Linux {selected['kernel']};{selected['arch']}) "
                f"Python/{selected['python']} Core/{sdk_versions['Core']} "
                f"python-requests/{sdk_versions['python-requests']}"
            )
            self.assertEqual([action for action, _ in proxy.user_agents], [
                "DescribeInstances", "ListCdtInternetTraffic", "StartInstances", "StopInstances",
                "DescribeInstanceBill", "QueryAccountBalance",
            ])
            self.assertTrue(all(ua == expected for _, ua in proxy.user_agents))

            other = {"kernel": "6.8.0-31-generic", "arch": "x86_64", "python": "3.11.18"}
            second = repo.connection_test_account({
                **connection_payload(proxy), "instance_id": "i-second",
                "user_agent": {"mode": "fixed", **other},
            })
            self.assertNotEqual(aliyun._cache_key(account), aliyun._cache_key(second))
            # 只核对 client 构造，不给第二台真实发请求（夹具只模拟 i-proxy-test）。
            client = aliyun._client(second)
            self.assertEqual(client.user_agent_header(), "AlibabaCloud (Linux 6.8.0-31-generic;x86_64)")
            self.assertEqual(client.default_user_agent()["Python"], "3.11.18")
            client.session.close()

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
    result = unittest.main(verbosity=2, exit=False).result
    connection = getattr(db._local, "conn", None)
    if connection is not None:
        connection.close()
    _DATA.cleanup()
    sys.exit(not result.wasSuccessful())
