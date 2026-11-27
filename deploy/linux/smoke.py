"""Run the release archive in a minimal Ubuntu image and exercise its HTTP API."""

import json
import re
import subprocess
import sys
import time
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


START = """
for runtime in python python3 node npm docker; do
    if command -v "$runtime"; then exit 1; fi
done
mkdir -p /tmp/release
tar -xzf /tmp/cdt-management.tar.gz -C /tmp/release
bundle=/tmp/release/cdt-management
test -s "$bundle/_internal/aliyunsdkcore/data/endpoints.json"
test -s "$bundle/_internal/certifi/cacert.pem"
exec "$bundle/cdt-management"
"""


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


def fetch(opener, url: str, payload: dict | None = None, csrf: str = "") -> bytes:
    if payload is None:
        request = Request(url)
    else:
        headers = {"Content-Type": "application/json", "X-CDT-CSRF": csrf}
        request = Request(url, data=json.dumps(payload).encode(), headers=headers)
    with opener.open(request, timeout=5) as response:
        return response.read()


def wait_for_app(container: str, opener) -> str:
    url = "http://" + docker("port", container, "8282/tcp")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            health = json.loads(fetch(opener, url + "/api/health"))
            assert health["status"] == "ok", health
            return url
        except (URLError, ConnectionError, TimeoutError):
            time.sleep(0.5)
    raise RuntimeError("Linux 发布包未就绪")


def smoke(archive: Path) -> None:
    if not archive.is_file():
        raise FileNotFoundError(archive)

    container = docker(
        "run", "--detach", "--user", "1000:1000", "--publish", "127.0.0.1::8282",
        "--mount", f"type=bind,source={archive.resolve()},target=/tmp/cdt-management.tar.gz,readonly",
        "--env", "CDT_DRY_RUN=1", "--env", "PYTHONTZPATH=", "ubuntu:22.04", "bash", "-euc", START,
    )
    try:
        cookies = CookieJar()
        opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(cookies))
        url = wait_for_app(container, opener)
        html = fetch(opener, url + "/").decode()
        for extension in ("js", "css"):
            asset = re.search(rf'"(/assets/[^" ]+\.{extension})"', html)
            assert asset, f"首页缺少 {extension} 资源"
            content = fetch(opener, url + asset[1])
            assert content and content != html.encode(), asset[1]
        print("首页与静态资源通过")

        admin = {"username": "release-smoke", "password": "release-smoke-password"}
        assert json.loads(fetch(opener, url + "/api/v1/setup", admin))["ok"]
        assert json.loads(fetch(opener, url + "/api/v1/auth/login", admin))["ok"]
        settings = json.loads(fetch(opener, url + "/api/v1/settings"))
        assert settings["sdk_ready"] and settings["dry_run"], settings
        csrf_token = next(cookie.value for cookie in cookies if cookie.name == "cdt_mgmt_csrf")
        payload = {"timezone": "America/Phoenix"}
        fetch(opener, url + "/api/v1/settings", payload, csrf_token)
        print("初始化、登录、SDK 和证书文件通过")

        for filename in ("cdt-management.db", "master.key"):
            docker("exec", container, "test", "-s", f"/tmp/release/cdt-management/data/{filename}")
        docker("restart", "--time", "20", container)
        url = wait_for_app(container, opener)
        user = json.loads(fetch(opener, url + "/api/v1/auth/me"))
        assert user["username"] == admin["username"], user
        overview = json.loads(fetch(opener, url + "/api/v1/overview"))
        assert overview["timezone"] == "America/Phoenix" and overview["now"].endswith("-07:00"), overview
        print("重启后的数据库、会话密钥和内置时区通过")
    except Exception:
        subprocess.run(["docker", "logs", container], check=False)
        raise
    finally:
        docker("rm", "--force", container)


if __name__ == "__main__":
    smoke(Path(sys.argv[1]))
