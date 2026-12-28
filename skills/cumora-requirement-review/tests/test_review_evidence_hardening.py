from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_evidence as evidence  # noqa: E402


class EvidenceHardeningTests(unittest.TestCase):
    def _create_directory_link(self, link: Path, target: Path) -> None:
        if os.name == "nt":
            completed = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode != 0:
                self.skipTest(f"cannot create junction: {completed.stderr}")
            return
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"cannot create directory symlink: {exc}")

    def _remove_directory_link(self, link: Path) -> None:
        if not link.exists():
            return
        try:
            if os.name == "nt" and getattr(link, "is_junction", lambda: False)():
                link.rmdir()
            elif link.is_symlink():
                link.unlink()
        except OSError:
            pass

    def test_redacts_quoted_json_keys_and_structured_secret_values(self) -> None:
        text = (
            '{"token": "abc12345", "apiKey": "qmeccj720714", '
            '"cookie": "sid=abc123", "authorization": "Bearer zzqivdqo-123456"}'
        )
        redacted = evidence.redact_sensitive_text(text)
        for secret_value in (
            "abc12345",
            "qmeccj720714",
            "sid=abc123",
            "zzqivdqo-123456",
        ):
            self.assertNotIn(secret_value, redacted)
        self.assertIn('"token": "[REDACTED]"', redacted)
        self.assertIn('"apiKey": "[REDACTED]"', redacted)
        self.assertIn('"cookie": "[REDACTED]"', redacted)
        self.assertIn('"authorization": "[REDACTED]"', redacted)

        payload = evidence.redact_sensitive_value(
            {
                "token": "abc12345",
                "nested": {"accessToken": "qmeccj720714"},
                "user_phone": "13800138000",
                "safe": "keep-me",
            }
        )
        self.assertEqual(payload["token"], "[REDACTED]")
        self.assertEqual(payload["nested"]["accessToken"], "[REDACTED]")
        self.assertEqual(payload["user_phone"], "[REDACTED]")
        self.assertEqual(payload["safe"], "keep-me")

    def test_collect_configured_secrets_rejects_profile_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            snapshot = root / "sekeuitest"
            (snapshot / "config").mkdir(parents=True)
            outside_secret = "outside-secret-12345"
            (snapshot / "outside.yml").write_text(
                f'user:\n  passwd: "{outside_secret}"\n',
                encoding="utf-8",
            )
            secrets = evidence.collect_configured_secrets(
                sekeuitest_snapshot=snapshot,
                profile="../outside",
            )
            self.assertNotIn(outside_secret, secrets)

    def test_redacts_camel_case_header_credentials_and_local_paths(self) -> None:
        text = json.dumps(
            {
                "menuToken": "menu-token-value-123",
                "accessToken": "access-value-123",
                "refreshToken": "refresh-value-456",
                "X-Menu-Token": "x-menu-value-789",
                "Set-Cookie": "set-cookie-nhlnm-gvkx",
                "path": r"C:\Users\zijun\AppData\Local\Temp\shot.png",
                "posix": "/home/zijun/project/shot.png",
                "url": "https://test.example.com/warehouse/add",
                "api": "/api/warehouse/list",
                "relative": "docs/web_ai/仓储管理/4187-阶段四-测试用例文档.md",
            },
            ensure_ascii=False,
        )
        redacted = evidence.redact_sensitive_text(text)
        for secret in (
            "menu-token-value-123",
            "access-value-123",
            "refresh-value-456",
            "x-menu-value-789",
            "set-cookie-nhlnm-gvkx",
            "C:\\Users\\zijun",
            "/home/zijun",
        ):
            self.assertNotIn(secret, redacted)
        self.assertIn("https://test.example.com/warehouse/add", redacted)
        self.assertIn("/api/warehouse/list", redacted)
        self.assertIn("docs/web_ai/仓储管理/4187-阶段四-测试用例文档.md", redacted)
        self.assertIn("[LOCAL_PATH]", redacted)

        bare = evidence.redact_sensitive_text(
            r"open C:\Users\zijun\AppData\Local\Temp\shot.png then "
            "GET /api/warehouse/list and /home/zijun/project/shot.png "
            "from https://test.example.com/home/warehouse"
        )
        self.assertNotIn("C:\\Users\\zijun", bare)
        self.assertNotIn("/home/zijun", bare)
        self.assertIn("/api/warehouse/list", bare)
        self.assertIn("https://test.example.com/home/warehouse", bare)

        header = evidence.redact_sensitive_text(
            "X-Menu-Token: header-menu-secret-xyz menuToken=bare-menu-secret-xyz"
        )
        self.assertNotIn("header-menu-secret-xyz", header)
        self.assertNotIn("bare-menu-secret-xyz", header)

        payload = evidence.redact_sensitive_value(
            {
                "menuToken": "menu-token-value-123",
                "X-Menu-Token": "x-menu-token-value-123",
                "accessToken": "access-token-value-123",
                "refreshToken": "refresh-token-value-123",
                "safe": "keep-visible",
            }
        )
        for key in (
            "menuToken",
            "X-Menu-Token",
            "accessToken",
            "refreshToken",
        ):
            self.assertEqual(payload[key], "[REDACTED]")
        self.assertEqual(payload["safe"], "keep-visible")

    def test_prepare_redacts_utf16_and_unknown_text_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            source_dir = run_dir / "evidence" / "ut" / "module"
            source_dir.mkdir(parents=True)
            (source_dir / "powershell.log").write_text(
                "token=secret123456\n",
                encoding="utf-16",
            )
            (source_dir / "nobom.log").write_bytes(
                "token=rkpljt040806\n".encode("utf-16-le")
            )
            boundary_text = (
                "a" * 4095
                + "中"
                + "\ntoken=secret654321\n"
            )
            (source_dir / "browser.out").write_text(
                boundary_text,
                encoding="utf-8",
            )
            destination = root / "publish" / "evidence"
            config = {
                "publish": {
                    "evidence": {
                        "maxFileBytes": 64 * 1024,
                        "maxTotalBytes": 1024 * 1024,
                    }
                }
            }
            summary = evidence.prepare_evidence_tree(
                run_dir=run_dir,
                destination_root=destination,
                config=config,
            )
            self.assertEqual(summary["skippedCount"], 0)
            for name, secret in (
                ("powershell.log", "secret123456"),
                ("nobom.log", "rkpljt040806"),
                ("browser.out", "secret654321"),
            ):
                output = (destination / "ut" / "module" / name).read_text(
                    encoding="utf-8"
                )
                self.assertNotIn(secret, output)
                self.assertIn("[REDACTED]", output)

    def test_sanitize_file_handles_utf16_unknown_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "report.out"
            destination = root / "copy" / "report.out"
            source.write_text("token=secret123456\n", encoding="utf-16")
            evidence.sanitize_file_to(source, destination)
            output = destination.read_text(encoding="utf-8")
            self.assertNotIn("secret123456", output)
            self.assertIn("[REDACTED]", output)

    def test_sanitize_streams_redaction_across_small_chunk_boundaries(self) -> None:
        secret = "topsecretvalue123"
        payloads = (
            '{"pad": "' + "x" * 68 + '", "token": "' + secret + '"}',
            '{"pad": "' + "x" * 68 + '", "authorization": "Bearer '
            + secret
            + '"}',
            "Authorization: Bearer " + secret + "\n",
            "Cookie: sid=" + secret + "; theme=dark\n",
        )
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            with patch.multiple(
                evidence,
                TEXT_READ_CHUNK_BYTES=16,
                STREAM_HOLD_CHARS=8,
                STREAM_HARD_BUFFER_CHARS=64,
            ):
                for index, payload in enumerate(payloads):
                    source = root / f"stream-{index}.log"
                    destination = root / f"stream-{index}.out"
                    source.write_text(payload, encoding="utf-8")
                    evidence.sanitize_file_to(source, destination)
                    output = destination.read_text(encoding="utf-8")
                    self.assertNotIn(secret, output)
                    self.assertIn("[REDACTED]", output)
                    self.assertTrue(output.startswith(payload[:1]))
                    self.assertTrue(output.endswith(payload[-1:]))

    def test_prepare_blocks_source_junction_escape(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            outside = root / "outside"
            outside.mkdir()
            (outside / "secret.log").write_text(
                "token=secret123456\n",
                encoding="utf-8",
            )
            run_dir = root / "run"
            source_dir = run_dir / "evidence" / "tc"
            source_dir.mkdir(parents=True)
            junction = source_dir / "leakdir"
            self._create_directory_link(junction, outside)
            try:
                destination = root / "publish" / "evidence"
                summary = evidence.prepare_evidence_tree(
                    run_dir=run_dir,
                    destination_root=destination,
                    config={},
                )
                self.assertEqual(summary["files"], [])
                self.assertFalse(
                    (destination / "tc" / "leakdir" / "secret.log").exists()
                )
            finally:
                self._remove_directory_link(junction)

    def test_prepare_large_text_is_bounded_and_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            source = run_dir / "evidence" / "ut" / "large.log"
            source.parent.mkdir(parents=True)
            source.write_text(
                "token=headSecret123\n"
                + ("x" * 200_000)
                + "\ntoken=tailSecret456\n",
                encoding="utf-8",
            )
            destination = root / "publish" / "evidence"
            config = {
                "publish": {
                    "evidence": {
                        "maxFileBytes": 1024,
                        "maxTotalBytes": 4096,
                    }
                }
            }
            with patch.object(
                Path,
                "read_bytes",
                side_effect=AssertionError("unbounded read_bytes must not be used"),
            ):
                summary = evidence.prepare_evidence_tree(
                    run_dir=run_dir,
                    destination_root=destination,
                    config=config,
                )
            output_path = destination / "ut" / "large.log"
            output_bytes = output_path.read_bytes()
            self.assertLessEqual(len(output_bytes), 1024)
            output = output_bytes.decode("utf-8")
            self.assertIn("仅保留首尾片段", output)
            self.assertNotIn("headSecret123", output)
            self.assertNotIn("tailSecret456", output)
            self.assertIn("[REDACTED]", output)
            index = json.loads(
                (destination / "evidence-index.json").read_text(encoding="utf-8")
            )
            self.assertTrue(index["included"][0]["truncated"])
            self.assertEqual(index["publishedBytes"], len(output_bytes))
            self.assertEqual(summary["publishedBytes"], len(output_bytes))

    def test_safe_target_rejects_traversal_and_linked_destination_root(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            destination = root / "publish"
            destination.mkdir()
            with self.assertRaises(ValueError):
                evidence._safe_target(destination, Path("../escaped.txt"))
            with self.assertRaises(ValueError):
                evidence._safe_target(destination, Path("nested/../../escaped.txt"))

            outside = root / "outside"
            outside.mkdir()
            marker = outside / "keep.txt"
            marker.write_text("do not delete", encoding="utf-8")
            linked_destination = root / "linked-destination"
            self._create_directory_link(linked_destination, outside)
            try:
                with self.assertRaises(ValueError):
                    evidence.prepare_evidence_tree(
                        run_dir=root / "run",
                        destination_root=linked_destination,
                        config={},
                    )
                self.assertTrue(marker.is_file())
            finally:
                self._remove_directory_link(linked_destination)

    def test_lightweight_summary_skips_raw_artifacts_and_redacts(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            run_id = "20261228-100000-abcdef0"
            ut_dir = run_dir / "evidence" / "ut" / run_id / "svc"
            ut_dir.mkdir(parents=True)
            (ut_dir / "summary.json").write_text(
                json.dumps({"target": "svc", "password": "topsecret99"}),
                encoding="utf-8",
            )
            (ut_dir / "command.json").write_text(
                json.dumps({"command": ["mvn"], "exitCode": 1, "extraField": "x"}),
                encoding="utf-8",
            )
            (ut_dir / "TEST-svc.xml").write_text("<testsuite/>", encoding="utf-8")
            (ut_dir / "coverage-final.json").write_text("{}", encoding="utf-8")
            staging = run_dir / "evidence" / "ut" / run_id / ".staging" / "svc" / "r0"
            staging.mkdir(parents=True)
            (staging / "TEST-long.xml").write_text("<testsuite/>", encoding="utf-8")

            tc_case = run_dir / "evidence" / "tc" / run_id / "d01" / "TC-001"
            (tc_case / "screenshots").mkdir(parents=True)
            (tc_case / "screenshots" / "s1.png").write_bytes(b"\x89PNG")
            (tc_case / "browser.log").write_text('{"action":"click"}\n', encoding="utf-8")
            (tc_case / "api.log").write_text(
                '{"stage":"assertion"}\n{"stage":"fixture"}\n',
                encoding="utf-8",
            )

            payload = evidence.build_lightweight_evidence_summary(
                run_dir=run_dir,
                run_id=run_id,
                extra_secrets=("topsecret99",),
            )
            encoded = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn("topsecret99", encoded)
            self.assertNotIn("coverage-final.json", encoded)
            self.assertEqual(payload["ut"]["moduleCount"], 1)
            module = payload["ut"]["modules"][0]
            self.assertEqual(module["module"], "svc")
            self.assertNotIn("extraField", module["command"])
            self.assertEqual(payload["tc"]["caseCount"], 1)
            case = payload["tc"]["cases"][0]
            self.assertEqual(case["screenshots"], 1)
            self.assertTrue(case["hasBrowserLog"])
            self.assertEqual(case["apiEntries"], 2)
            self.assertEqual(case["apiAssertions"], 1)


if __name__ == "__main__":
    unittest.main()
