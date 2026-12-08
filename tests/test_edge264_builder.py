import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import build_edge264_macos, edge264_upstream_watch


REPO_ROOT = Path(__file__).resolve().parents[1]


class Edge264BuilderTests(unittest.TestCase):
    def test_load_provenance_reads_all_build_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest_path = Path(temp_dir) / "edge264.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "repository": "https://example.invalid/edge264.git",
                        "revision": "a" * 40,
                        "platform": "macOS arm64",
                        "minimum_macos": "14.0",
                        "xcode_version": "26.5",
                        "xcode_build_version": "17F42",
                        "sdk_version": "26.5",
                        "architecture_flags": "-arch arm64",
                        "linkage": "static",
                        "unsigned_sha256": "c" * 64,
                    }
                ),
                encoding="utf-8",
            )

            provenance = build_edge264_macos.load_provenance(manifest_path)

        self.assertEqual(provenance.repository, "https://example.invalid/edge264.git")
        self.assertEqual(provenance.revision, "a" * 40)
        self.assertEqual(provenance.minimum_macos, "14.0")
        self.assertEqual(provenance.xcode_version, "26.5")
        self.assertEqual(provenance.sdk_version, "26.5")
        self.assertEqual(provenance.architecture_flags, "-arch arm64")

    def test_load_provenance_rejects_missing_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest_path = Path(temp_dir) / "edge264.json"
            manifest_path.write_text("{}", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "repository"):
                build_edge264_macos.load_provenance(manifest_path)

    def test_load_provenance_rejects_unexpected_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest_path = Path(temp_dir) / "edge264.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "repository": "https://example.invalid/edge264.git",
                        "revision": "a" * 40,
                        "platform": "macOS arm64",
                        "minimum_macos": "14.0",
                        "xcode_version": "26.5",
                        "xcode_build_version": "17F42",
                        "sdk_version": "26.5",
                        "architecture_flags": "-arch arm64",
                        "linkage": "static",
                        "unsigned_sha256": "c" * 64,
                        "patch": "obsolete.patch",
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(RuntimeError, "unexpected edge264 provenance fields: patch"):
                build_edge264_macos.load_provenance(manifest_path)

    def test_committed_binary_matches_provenance_checksum(self) -> None:
        provenance = build_edge264_macos.load_provenance(REPO_ROOT / build_edge264_macos.PROVENANCE_RELATIVE_PATH)

        self.assertEqual(
            build_edge264_macos.sha256(REPO_ROOT / "bd_to_avp" / "bin" / "edge264_test"),
            provenance.unsigned_sha256,
        )

    def test_load_provenance_rejects_invalid_checksum(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest_path = Path(temp_dir) / "edge264.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "repository": "https://example.invalid/edge264.git",
                        "revision": "a" * 40,
                        "platform": "macOS arm64",
                        "minimum_macos": "14.0",
                        "xcode_version": "26.5",
                        "xcode_build_version": "17F42",
                        "sdk_version": "26.5",
                        "architecture_flags": "-arch arm64",
                        "linkage": "static",
                        "unsigned_sha256": "ABC123",
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(RuntimeError, "64 lowercase hexadecimal"):
                build_edge264_macos.load_provenance(manifest_path)

    def test_verify_checksum_rejects_mismatch(self) -> None:
        with tempfile.NamedTemporaryFile() as binary_file:
            binary_path = Path(binary_file.name)
            binary_path.write_bytes(b"binary")

            with self.assertRaisesRegex(RuntimeError, "edge264_test checksum"):
                build_edge264_macos.verify_checksum(binary_path, "0" * 64, "edge264_test")

    def test_build_edge264_uses_manifest_values(self) -> None:
        for upstream_binary in ("edge264_test", "edge264mvc_test"):
            with self.subTest(upstream_binary=upstream_binary):
                self.check_build_uses_manifest_values(upstream_binary, verify=False, target="check")

    def test_reproducing_the_pin_builds_without_upstream_checks(self) -> None:
        # Upstream's checks have wall-clock limits that flake on busy CI runners; the
        # checksum, not a rerun of those checks, proves the reproduced binary.
        self.check_build_uses_manifest_values("edge264mvc_test", verify=True, target="edge264mvc_test")

    def check_build_uses_manifest_values(self, upstream_binary: str, *, verify: bool, target: str) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository_root = Path(temp_dir)
            output_path = repository_root / "bin" / "edge264_test"
            binary_sha256 = hashlib.sha256(b"binary").hexdigest()
            provenance = build_edge264_macos.BuildProvenance(
                repository="https://example.invalid/edge264.git",
                revision="a" * 40,
                platform="macOS arm64",
                minimum_macos="15.0",
                xcode_version="26.5",
                xcode_build_version="17F42",
                sdk_version="26.5",
                architecture_flags="-arch arm64",
                linkage="static",
                unsigned_sha256=binary_sha256,
            )
            commands: list[tuple[list[str], Path | None, dict[str, str] | None]] = []

            def fake_run(command: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
                commands.append((command, cwd, env))
                if command[:3] == ["git", "clone", "--filter=blob:none"]:
                    Path(command[-1]).mkdir(parents=True)
                if command == build_edge264_macos.make_command(provenance, target) and cwd:
                    (cwd / upstream_binary).write_bytes(b"binary")

            def fake_check_output(command: list[str], text: bool) -> str:
                self.assertTrue(text)
                if command[0] == "otool":
                    self.assertTrue(Path(command[-1]).is_file(), "Inspect the executable produced by upstream")
                    return f"{upstream_binary}:\n\t/usr/lib/libSystem.B.dylib\n"
                if command[0] == "vtool":
                    return "platform macos\nminos 15.0\nsdk 26.5\n"
                return "Mach-O 64-bit executable arm64"

            with (
                patch.object(build_edge264_macos, "run", side_effect=fake_run),
                patch.object(build_edge264_macos.subprocess, "check_output", side_effect=fake_check_output),
            ):
                actual_sha256 = build_edge264_macos.build_edge264(output_path, provenance, verify=verify)
            output_bytes = output_path.read_bytes()

        self.assertEqual(actual_sha256, binary_sha256)
        self.assertEqual(output_bytes, b"binary")
        self.assertTrue(
            any(
                command[:4] == ["git", "clone", "--filter=blob:none", provenance.repository]
                for command, _, _ in commands
            )
        )
        self.assertTrue(
            any(command == ["git", "checkout", "--detach", provenance.revision] for command, _, _ in commands)
        )
        make_commands = [item for item in commands if item[0][0] == "make"]
        self.assertEqual([item[0] for item in make_commands], [build_edge264_macos.make_command(provenance, target)])
        build_command = make_commands[0]
        self.assertEqual(
            build_command[0][:5],
            ["make", "OS=macos", "HOST_OS=distribution", "CFLAGS=-arch arm64", "STATIC=yes"],
        )
        self.assertFalse(any(command[:2] == ["git", "apply"] for command, _, _ in commands))
        build_env = build_command[2]
        self.assertIsNotNone(build_env)
        assert build_env is not None
        self.assertEqual(build_env["MACOSX_DEPLOYMENT_TARGET"], provenance.minimum_macos)

    def test_verify_toolchain_accepts_pinned_xcode_and_sdk(self) -> None:
        provenance = build_edge264_macos.BuildProvenance(
            repository="https://example.invalid/edge264.git",
            revision="a" * 40,
            platform="macOS arm64",
            minimum_macos="14.0",
            xcode_version="26.5",
            xcode_build_version="17F42",
            sdk_version="26.5",
            architecture_flags="-arch arm64",
            linkage="static",
            unsigned_sha256="c" * 64,
        )

        with patch.object(
            build_edge264_macos.subprocess,
            "check_output",
            side_effect=["Xcode 26.5\nBuild version 17F42\n", "26.5\n"],
        ):
            build_edge264_macos.verify_toolchain(provenance)

    def test_verify_toolchain_rejects_other_xcode(self) -> None:
        provenance = build_edge264_macos.BuildProvenance(
            repository="https://example.invalid/edge264.git",
            revision="a" * 40,
            platform="macOS arm64",
            minimum_macos="14.0",
            xcode_version="26.5",
            xcode_build_version="17F42",
            sdk_version="26.5",
            architecture_flags="-arch arm64",
            linkage="static",
            unsigned_sha256="c" * 64,
        )

        with (
            patch.object(
                build_edge264_macos.subprocess,
                "check_output",
                return_value="Xcode 27.0\nBuild version 27A5194q\n",
            ),
            self.assertRaisesRegex(RuntimeError, "Xcode 26.5"),
        ):
            build_edge264_macos.verify_toolchain(provenance)


def git(repository: Path, *arguments: str) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    return subprocess.check_output(["git", "-C", str(repository), *identity, *arguments], text=True).strip()


class Edge264PinUpdateTests(unittest.TestCase):
    def test_resolve_revision_names_the_commit_behind_tags_latest_and_full_shas(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            upstream = Path(temp_dir)
            git(upstream, "init", "--quiet")
            commits = {}
            # Version order, not creation or alphabetical order, decides "latest".
            # A same-day re-release ("-2") must outrank the release it follows.
            for tag in ("v2026.10.02", "v2026.9.30", "v2026.10.02-2"):
                git(upstream, "commit", "--quiet", "--allow-empty", "-m", tag)
                git(upstream, "tag", "--annotate", "-m", tag, tag)
                commits[tag] = git(upstream, "rev-parse", "HEAD")
            git(upstream, "commit", "--quiet", "--allow-empty", "-m", "untagged")
            git(upstream, "tag", "lightweight")
            head = git(upstream, "rev-parse", "HEAD")

            self.assertEqual(build_edge264_macos.resolve_revision(str(upstream), "latest"), commits["v2026.10.02-2"])
            self.assertEqual(build_edge264_macos.resolve_revision(str(upstream), "v2026.10.02"), commits["v2026.10.02"])
            self.assertEqual(build_edge264_macos.resolve_revision(str(upstream), "v2026.9.30"), commits["v2026.9.30"])
            self.assertEqual(build_edge264_macos.resolve_revision(str(upstream), "lightweight"), head)
            self.assertEqual(build_edge264_macos.resolve_revision(str(upstream), "f" * 40), "f" * 40)
            with self.assertRaisesRegex(RuntimeError, "no tag matching"):
                build_edge264_macos.resolve_revision(str(upstream), "v1")

    def test_latest_refuses_a_commit_that_does_not_descend_from_the_pin(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            upstream = Path(temp_dir) / "upstream"
            upstream.mkdir()
            git(upstream, "init", "--quiet", "--initial-branch", "main")
            git(upstream, "commit", "--quiet", "--allow-empty", "-m", "older")
            older = git(upstream, "rev-parse", "HEAD")
            git(upstream, "commit", "--quiet", "--allow-empty", "-m", "pinned")
            pinned = git(upstream, "rev-parse", "HEAD")
            provenance = build_edge264_macos.load_provenance(REPO_ROOT / build_edge264_macos.PROVENANCE_RELATIVE_PATH)
            downgrade = build_edge264_macos.dataclasses.replace(provenance, repository=str(upstream), revision=older)

            # The ancestry check runs on a real clone, before anything is built.
            with self.assertRaisesRegex(RuntimeError, "does not descend from the pinned"):
                build_edge264_macos.build_edge264(
                    Path(temp_dir) / "edge264_test", downgrade, verify=False, must_descend_from=pinned
                )

    def test_writing_the_loaded_manifest_reproduces_the_committed_file(self) -> None:
        committed = REPO_ROOT / build_edge264_macos.PROVENANCE_RELATIVE_PATH
        with tempfile.TemporaryDirectory() as temp_dir:
            rewritten = Path(temp_dir) / "edge264.json"
            build_edge264_macos.write_provenance(rewritten, build_edge264_macos.load_provenance(committed))

            self.assertEqual(rewritten.read_bytes(), committed.read_bytes())


class Edge264UpstreamWatchTests(unittest.TestCase):
    """Run the watcher against a stand-in gh that serves one listing and records every call."""

    TITLE = edge264_upstream_watch.DEFAULT_TITLE

    def run_watch(self, pending: str, open_issues: list[dict[str, object]]) -> list[tuple[list[str], str]]:
        with tempfile.TemporaryDirectory() as temp_dir:
            bin_directory = Path(temp_dir)
            calls = bin_directory / "calls.jsonl"
            listing = bin_directory / "listing.json"
            listing.write_text(json.dumps(open_issues), encoding="utf-8")
            gh = bin_directory / "gh"
            gh.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "stdin = sys.stdin.read()\n"
                f"with open({str(calls)!r}, 'a') as log:\n"
                "    log.write(json.dumps({'args': sys.argv[1:], 'stdin': stdin}) + '\\n')\n"
                "if sys.argv[1:3] == ['issue', 'list']:\n"
                f"    print(open({str(listing)!r}).read())\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)
            with patch.dict(os.environ, {"PATH": f"{bin_directory}:{os.environ['PATH']}"}):
                self.assertEqual(edge264_upstream_watch.main(["--pending", pending, "--title", self.TITLE]), 0)
            if not calls.exists():
                return []
            records = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]
            return [(record["args"], record["stdin"]) for record in records]

    @staticmethod
    def writes(calls: list[tuple[list[str], str]]) -> list[list[str]]:
        return [arguments[:2] for arguments, _ in calls if arguments[:2] != ["issue", "list"]]

    def open_issue(self, named: str) -> dict[str, object]:
        return {
            "number": 954,
            "title": self.TITLE,
            "body": "## Original request\n\n<!-- start -->\n"
            + edge264_upstream_watch.issue_body(named)
            + "\n<!-- end -->\n\n## Current Status\n\nParked in a draft pull request.",
        }

    def test_a_current_pin_touches_no_issue(self) -> None:
        self.assertEqual(self.run_watch(pending="", open_issues=[]), [])

    def test_a_stale_pin_without_an_issue_opens_one_naming_the_commit(self) -> None:
        calls = self.run_watch(pending="a" * 40, open_issues=[])

        self.assertEqual(self.writes(calls), [["issue", "create"]])
        self.assertIn("a" * 40, calls[-1][1])

    def test_an_issue_with_a_similar_title_does_not_count_as_the_tracking_issue(self) -> None:
        similar = {**self.open_issue("a" * 40), "title": f"Re: {self.TITLE}"}

        self.assertEqual(self.writes(self.run_watch(pending="a" * 40, open_issues=[similar])), [["issue", "create"]])

    def test_an_open_issue_naming_the_same_commit_is_left_alone(self) -> None:
        calls = self.run_watch(pending="a" * 40, open_issues=[self.open_issue("a" * 40)])

        self.assertEqual(self.writes(calls), [])

    def test_an_open_issue_naming_an_older_commit_is_rewritten_and_commented(self) -> None:
        issue = self.open_issue("a" * 40)
        calls = self.run_watch(pending="b" * 40, open_issues=[issue])

        self.assertEqual(self.writes(calls), [["issue", "edit"], ["issue", "comment"]])
        (edit_arguments, edited_body), (_, comment) = calls[1:]
        self.assertEqual(edit_arguments[2], "954")
        self.assertEqual(edited_body, str(issue["body"]).replace("a" * 40, "b" * 40))
        self.assertIn("b" * 40, comment)
        # Once updated, the next weekly run sees the new commit and stays quiet.
        self.assertEqual(
            self.writes(self.run_watch(pending="b" * 40, open_issues=[{**issue, "body": edited_body}])), []
        )


class Edge264UpdateBranchTests(unittest.TestCase):
    """Run the update workflow's push step against a throwaway repository and remote."""

    FRAMEWORK_BINARIES = tuple(
        f"macos/Vendor/Edge264MVC.xcframework/{slice_name}/Edge264MVC.framework/Edge264MVC"
        for slice_name in ("device-slice", "simulator-slice")
    )

    def run_push(self, change_pin: bool) -> tuple[str, str]:
        workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/update-edge264.yml").read_text(encoding="utf-8"))
        (step,) = [
            step for job in workflow["jobs"].values() for step in job["steps"] if "git push" in step.get("run", "")
        ]
        manifest = build_edge264_macos.PROVENANCE_RELATIVE_PATH
        with tempfile.TemporaryDirectory() as temp_dir:
            remote = Path(temp_dir) / "remote.git"
            checkout = Path(temp_dir) / "checkout"
            subprocess.run(["git", "init", "--quiet", "--bare", str(remote)], check=True)
            subprocess.run(["git", "init", "--quiet", "--initial-branch", "main", str(checkout)], check=True)
            (checkout / manifest).parent.mkdir(parents=True)
            (checkout / manifest).write_text(json.dumps({"revision": "a" * 40}), encoding="utf-8")
            (checkout / "bd_to_avp/bin").mkdir(parents=True)
            (checkout / "bd_to_avp/bin/edge264_test").write_bytes(b"old")
            (checkout / "bd_to_avp/bin/edge264_test").chmod(0o755)
            for binary in self.FRAMEWORK_BINARIES:
                (checkout / binary).parent.mkdir(parents=True)
                (checkout / binary).write_bytes(b"old")
                (checkout / binary).chmod(0o755)
            git(checkout, "add", "--all")
            git(checkout, "commit", "--quiet", "-m", "pinned")
            git(checkout, "remote", "add", "origin", str(remote))
            if change_pin:
                # Artifact downloads do not keep the executable bit.
                (checkout / manifest).write_text(json.dumps({"revision": "b" * 40}), encoding="utf-8")
                (checkout / "bd_to_avp/bin/edge264_test").write_bytes(b"new")
                (checkout / "bd_to_avp/bin/edge264_test").chmod(0o644)
                for binary in self.FRAMEWORK_BINARIES:
                    (checkout / binary).write_bytes(b"new")
                    (checkout / binary).chmod(0o644)
            summary = Path(temp_dir) / "summary"
            subprocess.run(
                ["/bin/bash", "-e", "-c", step["run"]],
                env={
                    **os.environ,
                    **step["env"],
                    "REQUESTED": "latest",
                    "GITHUB_STEP_SUMMARY": str(summary),
                    "GITHUB_SERVER_URL": "https://example.invalid",
                    "GITHUB_REPOSITORY": "owner/repository",
                },
                cwd=checkout,
                check=True,
                capture_output=True,
            )
            pushed = subprocess.run(
                ["git", "-C", str(remote), "ls-tree", "-r", step["env"]["BRANCH"]],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            return pushed, summary.read_text(encoding="utf-8")

    def test_a_new_pin_is_pushed_with_both_files_and_an_executable_decoder(self) -> None:
        pushed, summary = self.run_push(change_pin=True)

        self.assertRegex(pushed, r"(?m)^100755 blob \S+\tbd_to_avp/bin/edge264_test$")
        for binary in self.FRAMEWORK_BINARIES:
            self.assertRegex(pushed, rf"(?m)^100755 blob \S+\t{re.escape(binary)}$")
        self.assertIn(str(build_edge264_macos.PROVENANCE_RELATIVE_PATH), pushed)
        self.assertIn("b" * 40, summary)

    def test_an_unchanged_pin_pushes_nothing(self) -> None:
        pushed, _ = self.run_push(change_pin=False)

        self.assertEqual(pushed, "")


if __name__ == "__main__":
    unittest.main()
