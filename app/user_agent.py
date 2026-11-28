"""实例级阿里云 SDK User-Agent 预设。保存具体值，运行时不重新抽取。"""

from __future__ import annotations

import secrets
from typing import Any

# 内核存完整的 uname -r，架构用 uname -m 的名称。发行版名称用来标记下拉选项。
KERNEL_PRESETS = (
    # https://packages.ubuntu.com/noble/linux-image-6.8.0-31-generic
    # https://packages.ubuntu.com/noble-updates/linux-image-6.8.0-41-generic
    # https://packages.ubuntu.com/noble-updates/linux-image-6.8.0-71-generic
    {"kernel": "6.8.0-31-generic", "arch": "x86_64", "label": "Ubuntu 24.04 · 6.8.0-31 · x86_64"},
    {"kernel": "6.8.0-31-generic", "arch": "aarch64", "label": "Ubuntu 24.04 · 6.8.0-31 · aarch64"},
    {"kernel": "6.8.0-41-generic", "arch": "x86_64", "label": "Ubuntu 24.04 · 6.8.0-41 · x86_64"},
    {"kernel": "6.8.0-41-generic", "arch": "aarch64", "label": "Ubuntu 24.04 · 6.8.0-41 · aarch64"},
    {"kernel": "6.8.0-71-generic", "arch": "x86_64", "label": "Ubuntu 24.04 · 6.8.0-71 · x86_64"},
    {"kernel": "6.8.0-71-generic", "arch": "aarch64", "label": "Ubuntu 24.04 · 6.8.0-71 · aarch64"},

    # https://ubuntu.com/security/notices/USN-7516-1
    {"kernel": "5.4.0-216-generic", "arch": "x86_64", "label": "Ubuntu 20.04 · 5.4.0-216 · x86_64"},
    {"kernel": "5.4.0-216-generic", "arch": "aarch64", "label": "Ubuntu 20.04 · 5.4.0-216 · aarch64"},
    # https://packages.ubuntu.com/eu/jammy-updates/kernel/linux-image-5.15.0-139-generic
    {"kernel": "5.15.0-139-generic", "arch": "x86_64", "label": "Ubuntu 22.04 · 5.15.0-139 · x86_64"},
    {"kernel": "5.15.0-139-generic", "arch": "aarch64", "label": "Ubuntu 22.04 · 5.15.0-139 · aarch64"},
    # https://packages.ubuntu.com/resolute/linux-image-7.0.0-31-generic
    {"kernel": "7.0.0-31-generic", "arch": "x86_64", "label": "Ubuntu 26.04 · 7.0.0-31 · x86_64"},
    {"kernel": "7.0.0-31-generic", "arch": "aarch64", "label": "Ubuntu 26.04 · 7.0.0-31 · aarch64"},

    # https://packages.debian.org/bookworm/kernel/
    {"kernel": "6.1.0-47-amd64", "arch": "x86_64", "label": "Debian 12 · 6.1.0-47 · x86_64"},
    {"kernel": "6.1.0-47-arm64", "arch": "aarch64", "label": "Debian 12 · 6.1.0-47 · aarch64"},
    # https://packages.debian.org/trixie/kernel/
    {"kernel": "6.12.116+deb13-amd64", "arch": "x86_64", "label": "Debian 13 · 6.12.116+deb13 · x86_64"},
    {"kernel": "6.12.116+deb13-arm64", "arch": "aarch64", "label": "Debian 13 · 6.12.116+deb13 · aarch64"},

    # https://dl.rockylinux.org/vault/rocky/9.5/BaseOS/x86_64/os/Packages/k/
    # https://dl.rockylinux.org/vault/rocky/9.5/BaseOS/aarch64/os/Packages/k/
    {
        "kernel": "5.14.0-503.40.1.el9_5.x86_64",
        "arch": "x86_64",
        "label": "Rocky Linux 9.5 · 5.14.0-503.40.1.el9_5 · x86_64",
    },
    {
        "kernel": "5.14.0-503.40.1.el9_5.aarch64",
        "arch": "aarch64",
        "label": "Rocky Linux 9.5 · 5.14.0-503.40.1.el9_5 · aarch64",
    },

    # https://www.alibabacloud.com/help/en/alinux/product-overview/release-notes-for-alibaba-cloud-linux
    {
        "kernel": "5.10.134-19.2.al8.x86_64",
        "arch": "x86_64",
        "label": "Alibaba Cloud Linux 3 · 5.10.134-19.2.al8 · x86_64",
    },
    {
        "kernel": "5.10.134-19.2.al8.aarch64",
        "arch": "aarch64",
        "label": "Alibaba Cloud Linux 3 · 5.10.134-19.2.al8 · aarch64",
    },
)

# 已发布的 CPython 版本。均可在上述 Linux 内核/架构上构建，且满足 SDK 的 Python >=3.7。
# 来源：https://www.python.org/downloads/source/
PYTHON_VERSIONS = ("3.11.18", "3.12.16", "3.13.18")


def catalog() -> dict[str, Any]:
    return {"presets": list(KERNEL_PRESETS), "python_versions": list(PYTHON_VERSIONS)}


def validate(profile: Any) -> dict[str, str]:
    """只接受预设组合，绝不把任意文本拼进 HTTP header。"""
    if not isinstance(profile, dict):
        raise ValueError("请选择有效的 User-Agent 预设")
    kernel, arch, python = profile.get("kernel"), profile.get("arch"), profile.get("python")
    if not all(isinstance(value, str) for value in (kernel, arch, python)):
        raise ValueError("请选择有效的 User-Agent 预设")
    if not any(item["kernel"] == kernel and item["arch"] == arch for item in KERNEL_PRESETS):
        raise ValueError("内核与架构不属于同一 User-Agent 预设")
    if python not in PYTHON_VERSIONS:
        raise ValueError("请选择预设中的 Python 版本")
    return {"kernel": kernel, "arch": arch, "python": python}


def random_profile(exclude: dict[str, str] | None = None) -> dict[str, str]:
    choices = [
        {"kernel": item["kernel"], "arch": item["arch"], "python": python}
        for item in KERNEL_PRESETS
        for python in PYTHON_VERSIONS
    ]
    if not choices:
        raise ValueError("当前没有可用的 User-Agent 预设")
    if exclude:
        choices = [item for item in choices if item != exclude]
        if not choices:
            raise ValueError("当前没有其他可用的 User-Agent 组合")
    return secrets.choice(choices)
