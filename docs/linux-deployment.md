# Linux 目录式部署

`cdt-management-linux-amd64.tar.gz` 面向 `uname -m` 显示 `x86_64` 的 Linux 服务器，以 Ubuntu 22.04 的 glibc 2.35 为兼容基线。

在 Linux 上解压以保留执行权限和符号链接。运行时需要完整的 `cdt-management/` 目录，其中 `_internal/` 包含 Python、依赖库和前端资源。

## 直接运行

```bash
tar -xzf cdt-management-linux-amd64.tar.gz
cd cdt-management
./cdt-management
```

访问 `http://服务器地址:8282`，首次启动会引导创建管理员。默认监听 `0.0.0.0:8282`，数据位置为可执行文件同级的 `data/`。可在启动时指定数据目录、监听地址和端口。

```bash
CDT_DATA_DIR=/srv/cdt-data CDT_LISTEN_HOST=127.0.0.1 CDT_LISTEN_PORT=18282 ./cdt-management
```

运行用户需对数据目录有读写权限。用于长期部署时，将 `CDT_DATA_DIR` 指向程序目录外的持久化位置，便于升级时整套替换程序目录。

## systemd 开机自启

准备专用用户和服务。

```bash
id cdt-management >/dev/null 2>&1 || sudo useradd --system --user-group \
  --home-dir /var/lib/cdt-management --shell /usr/sbin/nologin cdt-management
sudo tar --no-same-owner -xzf cdt-management-linux-amd64.tar.gz -C /opt
sudo install -m 0644 /opt/cdt-management/cdt-management.service /etc/systemd/system/
sudo systemctl daemon-reload
```

服务默认把数据存到 `/var/lib/cdt-management`。可在 `/etc/cdt-management.env` 中配置 `CDT_LISTEN_PORT=18282` 等环境变量，每行一项。迁移旧数据时先完成下一节的复制，再启动服务。

```bash
sudo systemctl enable --now cdt-management
sudo journalctl -u cdt-management -f
```

## 从 Docker 迁移

1. 停止旧容器，保留其数据卷。确认 `/data` 对应的宿主机目录或具名卷。
2. 将数据目录完整备份，再把目录内容复制到新服务的 `CDT_DATA_DIR`。`cdt-management.db` 和 `master.key` 必须成对保留，已有的 AccessKey Secret 依赖原密钥解密。
3. 将新数据目录交给运行用户。使用上述 systemd 配置时，目录为 `/var/lib/cdt-management`，用户和组均为 `cdt-management`。
4. 启动新服务，使用原管理员登录，确认实例和设置已恢复。由新服务接管巡检和调度。

## 升级

停止进程并备份数据目录。将新包解压到空目录，用整套新程序目录替换旧目录，再使用原 `CDT_DATA_DIR` 启动。直接运行且使用默认 `data/` 时，需把这份数据目录放到新可执行文件旁。使用 systemd 时，更新服务文件后运行 `sudo systemctl daemon-reload`，再启动服务。

## 从源码构建

在 amd64 Linux 构建机上准备 Python 3.13（含 `venv`）、Node.js 22 和 `binutils`。构建机的 glibc 版本决定发布包的兼容下限。

```bash
bash deploy/linux/build.sh
```

输出位于 `dist/linux/`。GitHub Actions 在 Ubuntu 22.04 上构建，在无 Python 和 Node.js 的 Ubuntu 22.04 环境验证解压启动后，将压缩包附到标签对应的发行版。
