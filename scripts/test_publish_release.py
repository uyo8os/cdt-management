"""Regression tests for GitHub Release notes and tag handling."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import call, patch

import publish_release as release


TAG = "v1.2.3"
COMMIT = "1" * 40
REPO = "uyo8os/cdt-management"


class ReleaseNotesTests(unittest.TestCase):
    def test_existing_tag_uses_annotation_without_signature(self) -> None:
        ref = f"refs/cdt-release/{TAG}"
        signature = "-----BEGIN PGP SIGNATURE-----\nexample\n-----END PGP SIGNATURE-----"
        notes = "更新说明\n\n- 修复发布"
        with patch.object(release, "output", side_effect=["", COMMIT, f"{notes}\n\n{signature}\0{signature}"]) as run:
            self.assertEqual(release.release_notes(TAG, COMMIT, existing_tag=True), notes)
        self.assertEqual(run.call_args_list, [
            call("git", "fetch", "--no-tags", "origin", f"refs/tags/{TAG}:{ref}"),
            call("git", "rev-parse", f"{ref}^{{commit}}"),
            call("git", "for-each-ref", "--format=%(contents)%00%(contents:signature)", ref),
        ])

    def test_rejects_tag_that_moves_before_notes_are_read(self) -> None:
        with patch.object(release, "output", side_effect=["", "2" * 40]):
            with self.assertRaisesRegex(ValueError, "目标已变化"):
                release.release_notes(TAG, COMMIT, existing_tag=True)

    def test_manual_release_creates_tag_and_sends_notes_via_stdin(self) -> None:
        archive = Path("cdt-management-linux-amd64.tar.gz").resolve()
        checksum = archive.with_name(archive.name + ".sha256")
        notes = "来自所选提交的说明\n\n- 修复 Release 创建"
        env = {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REF_TYPE": "branch",
            "INPUT_VERSION_TAG": TAG,
            "GITHUB_REPOSITORY": REPO,
            "VERIFIED_TAG": TAG,
            "VERIFIED_COMMIT": COMMIT,
        }
        with (
            patch.object(sys, "argv", ["publish_release.py", "publish", "--asset", str(archive)]),
            patch.dict(os.environ, env),
            patch.object(release, "project_version", return_value=TAG[1:]),
            patch.object(release, "output", side_effect=[COMMIT, "", "", notes]) as read,
            patch.object(release, "release_assets", return_value=(archive, checksum)),
            patch.object(release.subprocess, "run") as write,
        ):
            release.main()

        read.assert_called_with("git", "show", "--no-patch", "--no-show-signature", "--format=%B", COMMIT)
        self.assertEqual(write.call_args_list, [
            call(["gh", "api", "--method", "POST", "--silent", f"repos/{REPO}/git/refs",
                  "-f", f"ref=refs/tags/{TAG}", "-f", f"sha={COMMIT}"], cwd=release.ROOT, check=True),
            call(["gh", "release", "create", TAG, str(archive), str(checksum), "--repo", REPO,
                  "--verify-tag", "--title", TAG, "--notes-file", "-", "--latest"],
                 cwd=release.ROOT, input=notes, encoding="utf-8", check=True),
        ])


if __name__ == "__main__":
    unittest.main()
