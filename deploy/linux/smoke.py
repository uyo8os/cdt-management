"""Run the unpacked Linux executable directly and exercise its HTTP API."""

import json
import re
import socket
import subprocess
import sys
import tarfile
import threading
from contextlib import contextmanager
from http.cookiejar import CookieJar
from pathlib import Path
from socketserver import StreamRequestHandler, TCPServer
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


def fetch(opener, url: str, payload: dict | None = None, csrf: str = "") -> bytes:
    if payload is None:
        request = Request(url)
    else:
        headers = {"Content-Type": "application/json", "X-CDT-CSRF": csrf}
        request = Request(url, data=json.dumps(payload).encode(), headers=headers)
    with opener.open(request, timeout=5) as response:
        return response.read()


def check_frontend(opener, url: str, skin: str) -> None:
    html = fetch(opener, url + "/").decode("utf-8")
    assert f'window.__BOOT_SKIN__="{skin}"' in html, skin
    prefix = "/glass/assets/" if skin == "glass" else "/assets/"
    for extension in ("js", "css"):
        asset = re.search(rf'"({prefix}[^" ]+\.{extension})"', html)
        assert asset, f"{skin} 首页缺少 {extension} 资源"
        content = fetch(opener, url + asset[1])
        assert content and content != html.encode("utf-8"), asset[1]
    if skin == "glass":
        image = fetch(opener, url + "/glass/bg-blossom.webp")
        assert image[8:12] == b"WEBP", "蓝色玻璃背景图加载失败"


@contextmanager
def running_app(bundle: Path, work_dir: Path, env: dict[str, str]):
    executable = bundle / "cdt-management"
    logs = work_dir / "service.log"
    with logs.open("wb") as output:
        process = subprocess.Popen([executable], cwd=work_dir, env=env, stdout=output, stderr=output)
        try:
            subprocess.run([executable, "--wait-ready"], cwd=work_dir, env=env, check=True, timeout=40)
            assert process.poll() is None, "Linux 服务已退出"
            yield
        except Exception:
            print(logs.read_text(encoding="utf-8"), file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


class RejectSocksAuth(StreamRequestHandler):
    timeout = 5

    def handle(self):
        version, count = self.rfile.read(2)
        assert version == 5
        self.rfile.read(count)
        self.wfile.write(b"\x05\xff")


def check_bundled_socks(bundle, work_dir, env, opener, url, csrf_token):
    with TCPServer(("127.0.0.1", 0), RejectSocksAuth) as proxy:
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        try:
            # 若代理设置意外没有传给 SDK，默认出口仍指向回环地址。
            local_only = {**env, "CDT_DRY_RUN": "0", "HTTP_PROXY": "http://127.0.0.1:1",
                          "HTTPS_PROXY": "http://127.0.0.1:1"}
            with running_app(bundle, work_dir, local_only):
                payload = {
                    "access_key_id": "LTAIFakeSocksSmoke",
                    "access_key_secret": "socks-smoke-test-secret",
                    "region_id": "cn-hongkong",
                    "instance_id": "i-socks-smoke",
                    "proxy": {"host": "127.0.0.1", "port": proxy.server_address[1]},
                }
                endpoint = url + "/api/v1/servers/test-connection"
                for caller, token, status in (
                    (build_opener(ProxyHandler({})), csrf_token, 401), (opener, "", 403),
                ):
                    try:
                        fetch(caller, endpoint, payload, token)
                    except HTTPError as exc:
                        assert exc.code == status, exc
                    else:
                        raise AssertionError(f"连接测试应拒绝该请求（HTTP {status}）")
                results = json.loads(fetch(opener, endpoint, payload, csrf_token))
                for check in (results["ecs"], results["cdt"]):
                    assert check["status"] == "error" and "SOCKS5 代理认证失败" in check["message"], results
        finally:
            proxy.shutdown()
            thread.join()
    print("原生二进制内置 SOCKS5 握手通过")


def smoke(bundle: Path, work_dir: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])

    env = {"PATH": "", "CDT_DRY_RUN": "1", "PYTHONTZPATH": "",
           "CDT_LISTEN_HOST": "127.0.0.1", "CDT_LISTEN_PORT": port}
    url = f"http://127.0.0.1:{port}"
    cookies = CookieJar()
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(cookies))
    for name in ("aliyunsdkcore/data/endpoints.json", "certifi/cacert.pem"):
        assert (bundle / "_internal" / name).stat().st_size > 0, name

    with running_app(bundle, work_dir, env):
        check_frontend(opener, url, "classic")

        admin = {"username": "release-smoke", "password": "release-smoke-password"}
        assert json.loads(fetch(opener, url + "/api/v1/setup", admin))["ok"]
        assert json.loads(fetch(opener, url + "/api/v1/auth/login", admin))["ok"]
        settings = json.loads(fetch(opener, url + "/api/v1/settings"))
        assert settings["sdk_ready"] and settings["dry_run"], settings
        csrf_token = next(cookie.value for cookie in cookies if cookie.name == "cdt_mgmt_csrf")
        payload = {"timezone": "America/Phoenix", "skin": "glass"}
        fetch(opener, url + "/api/v1/settings", payload, csrf_token)
        check_frontend(opener, url, "glass")
        print("两套主题的首页和静态资源通过")
        print("初始化、登录、SDK 和证书文件通过")

    for filename in ("cdt-management.db", "master.key"):
        assert (bundle / "data" / filename).stat().st_size > 0, filename
    with running_app(bundle, work_dir, env):
        user = json.loads(fetch(opener, url + "/api/v1/auth/me"))
        assert user["username"] == admin["username"], user
        overview = json.loads(fetch(opener, url + "/api/v1/overview"))
        assert overview["timezone"] == "America/Phoenix" and overview["now"].endswith("-07:00"), overview
        print("重启后的数据库、会话密钥和内置时区通过")
    check_bundled_socks(bundle, work_dir, env, opener, url, csrf_token)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        work_dir = Path(directory)
        with tarfile.open(sys.argv[1]) as archive:
            archive.extractall(work_dir, filter="data")
        smoke(work_dir / "cdt-management", work_dir)
