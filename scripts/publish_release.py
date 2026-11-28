"""Validate the release version and publish an artifact from the checked-out commit."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SEMVER = r"[0-9]+\.[0-9]+\.[0-9]+"


def project_version() -> str:
    settings = (ROOT / "app/settings.py").read_text(encoding="utf-8")
    match = re.search(rf'^VERSION = "({SEMVER})"$', settings, re.MULTILINE)
    if match is None:
        raise ValueError("app/settings.py 的 VERSION 必须是 X.Y.Z")
    version = match[1]

    workflow = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    default = re.search(rf"^[ \t]+default:[ \t]+['\"]?(v{SEMVER})['\"]?[ \t]*$", workflow, re.MULTILINE)
    versions = {
        "Publish release 默认标签": default[1].removeprefix("v") if default else None,
    }
    for frontend in ("web", "web-glass"):
        package_path = f"{frontend}/package.json"
        lockfile_path = f"{frontend}/package-lock.json"
        package = json.loads((ROOT / package_path).read_text(encoding="utf-8"))
        lockfile = json.loads((ROOT / lockfile_path).read_text(encoding="utf-8"))
        versions[package_path] = package["version"]
        versions[lockfile_path] = lockfile["version"]
        versions[f"{lockfile_path} 根包"] = lockfile["packages"][""]["version"]
    mismatches = [f"{name}={value!r}" for name, value in versions.items() if value != version]
    if mismatches:
        raise ValueError(f"版本不一致。app/settings.py 为 {version}，请同步 {', '.join(mismatches)}")
    return version


def output(*command: str) -> str:
    return subprocess.check_output(command, cwd=ROOT, encoding="utf-8").strip()


def remote_tag_commit(tag: str) -> str | None:
    ref = f"refs/tags/{tag}"
    peeled = f"{ref}^{{}}"
    refs = {}
    for line in output("git", "ls-remote", "origin", ref, peeled).splitlines():
        sha, name = line.split("\t")
        refs[name] = sha
    return refs.get(peeled, refs.get(ref))


def release_notes(tag: str, commit: str, existing_tag: bool) -> str:
    if not existing_tag:
        return output("git", "show", "--no-patch", "--no-show-signature", "--format=%B", commit)

    notes_ref = f"refs/cdt-release/{tag}"
    output("git", "fetch", "--no-tags", "origin", f"refs/tags/{tag}:{notes_ref}")
    if output("git", "rev-parse", f"{notes_ref}^{{commit}}") != commit:
        raise ValueError(f"读取发布说明时发现标签 {tag} 的目标已变化")

    notes, _, signature = output(
        "git", "for-each-ref", "--format=%(contents)%00%(contents:signature)", notes_ref,
    ).partition("\0")
    return notes.rstrip().removesuffix(signature).rstrip() if signature else notes.rstrip()


def release_assets(archive: Path | None) -> tuple[Path, Path]:
    if archive is None or not archive.is_file() or archive.stat().st_size == 0:
        raise ValueError("缺少可上传的 Linux amd64 发布包")
    checksum = archive.with_name(f"{archive.name}.sha256")
    if not checksum.is_file():
        raise ValueError("缺少发布包的 SHA-256 校验文件")
    with archive.open("rb") as package:
        digest = hashlib.file_digest(package, "sha256").hexdigest()
    if checksum.read_text(encoding="utf-8").split() != [digest, archive.name]:
        raise ValueError("发布包与 SHA-256 校验文件不匹配")
    return archive.resolve(), checksum.resolve()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("version", "check", "publish"))
    parser.add_argument("--asset", type=Path)
    args = parser.parse_args()
    version = project_version()
    if args.command == "version":
        print(version)
        return

    event = os.environ["GITHUB_EVENT_NAME"]
    ref_type = os.environ["GITHUB_REF_TYPE"]
    if event == "workflow_dispatch" and ref_type == "branch":
        tag = os.environ.get("INPUT_VERSION_TAG", "")
    elif event == "push" and ref_type == "tag":
        tag = os.environ["GITHUB_REF_NAME"]
    else:
        raise ValueError("请推送版本标签或在 Actions 中选择分支手动发布")
    if not re.fullmatch(rf"v{SEMVER}", tag):
        raise ValueError("版本标签必须符合 vX.Y.Z 格式")
    if tag != f"v{version}":
        raise ValueError(f"标签 {tag} 与程序版本 {version} 不一致")

    commit = output("git", "rev-parse", "HEAD")
    repository = os.environ["GITHUB_REPOSITORY"]
    if args.command == "publish" and (tag != os.environ["VERIFIED_TAG"] or commit != os.environ["VERIFIED_COMMIT"]):
        raise ValueError("发布标签或提交与构建前校验的值不一致")

    # Listing releases also finds drafts visible to the workflow token.
    release_ids = output(
        "gh", "api", "--paginate", f"repos/{repository}/releases?per_page=100",
        "--jq", f".[] | select(.tag_name == {json.dumps(tag)}) | .id",
    )
    if release_ids:
        raise ValueError(f"Release {tag} 已存在，请使用新的版本标签")

    tagged_commit = remote_tag_commit(tag)
    if tagged_commit is not None and tagged_commit != commit:
        raise ValueError(f"标签 {tag} 已指向 {tagged_commit}，所选提交为 {commit}。现有标签不会被移动。")
    if event == "push" and tagged_commit is None:
        raise ValueError(f"远端标签 {tag} 已不存在")

    if args.command == "check":
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
            outputs.write(f"tag={tag}\ncommit={commit}\n")
        print(f"发布校验通过 {tag} {commit}")
        return

    archive, checksum = release_assets(args.asset)
    notes = release_notes(tag, commit, tagged_commit is not None)
    if tagged_commit is None:
        subprocess.run(
            ["gh", "api", "--method", "POST", "--silent", f"repos/{repository}/git/refs",
             "-f", f"ref=refs/tags/{tag}", "-f", f"sha={commit}"],
            cwd=ROOT, check=True,
        )

    # GitHub CLI uploads the asset to a draft before publishing it as Latest.
    subprocess.run(
        ["gh", "release", "create", tag, str(archive), str(checksum), "--repo", repository,
         "--verify-tag", "--title", tag, "--notes-file", "-", "--latest"],
        cwd=ROOT, input=notes, encoding="utf-8", check=True,
    )


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"::error::{error}", file=sys.stderr)
        sys.exit(1)
