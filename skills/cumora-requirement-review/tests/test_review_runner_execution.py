from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_evidence as evidence  # noqa: E402
import review_runner as runner  # noqa: E402


RUN_ID = "20261222-163654-abcdef0"


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


class EvidenceTests(unittest.TestCase):
    def test_evidence_tree_redacts_truncates_and_skips_oversized_binary(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            log = run_dir / "evidence" / "ut" / RUN_ID / "module" / "run.log"
            log.parent.mkdir(parents=True)
            log.write_text(
                "password=very-secret-value\n"
                "Authorization: Bearer synthetic-token-123456789\n"
                "phone=13800138000\n"
                + ("normal log line\n" * 300),
                encoding="utf-8",
            )
            image = run_dir / "evidence" / "tc" / RUN_ID / "shot.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"f" * 1500)
            config = {
                "publish": {
                    "evidence": {
                        "enabled": True,
                        "maxFileBytes": 1024,
                        "maxTotalBytes": 4096,
                    }
                }
            }
            destination = root / "publish" / ".data" / "evidence"
            summary = evidence.prepare_evidence_tree(
                run_dir=run_dir,
                destination_root=destination,
                config=config,
            )
            log_text = (
                destination / "ut" / RUN_ID / "module" / "run.log"
            ).read_text(encoding="utf-8")
            self.assertNotIn("very-secret-value", log_text)
            self.assertNotIn("synthetic-token-123456789", log_text)
            self.assertNotIn("13800138000", log_text)
            self.assertIn("仅保留首尾片段", log_text)
            self.assertEqual(summary["skippedCount"], 1)
            self.assertEqual(summary["skipped"][0]["reason"], "file_too_large")
            index = json.loads((destination / "evidence-index.json").read_text(encoding="utf-8"))
            self.assertEqual(index["includedCount"], 1)
            self.assertEqual(index["skippedCount"], 1)


class RunnerExtensionCommandTests(unittest.TestCase):
    def _base_run(
        self,
        root: Path,
        *,
        requested_ut: bool = True,
        requested_tc: bool = True,
    ) -> tuple[Path, Path, Path, dict]:
        snapshot = root / "sekeuitest"
        snapshot.mkdir(parents=True)
        run_dir = root / "run"
        run_dir.mkdir(parents=True)
        config_path = root / "review.config.json"
        write_json(
            config_path,
            {
                "temp_root": str(root / "worktrees"),
                "timezone": "Asia/Shanghai",
                "sekeuitest": {
                    "path": str(snapshot),
                    "branch": "test",
                    "report_root": "docs/审查报告",
                },
                "repos": [],
                "publish": {"branch": "test", "require_yes": True},
                "execution": {
                    "ut": {"enabledByDefault": True, "timeoutSeconds": 120},
                    "tc": {
                        "enabledByDefault": True,
                        "profile": "v1_test",
                        "testDbConfig": str(root / "missing-test-db.json"),
                    },
                },
            },
        )
        manifest = {
            "run_id": RUN_ID,
            "schema_version": "6.0",
            "spec_version": "6.0",
            "status": "running",
            "timezone": "Asia/Shanghai",
            "sekeuitest": {"report_root": "docs/审查报告"},
            "scope": {
                "requirements": ["4187"],
                "requirement_key": "4187",
                "end": "",
                "module": "",
                "scope_groups": [],
            },
            "execution": runner.build_execution_request(
                no_ut=not requested_ut,
                no_tc=not requested_tc,
            ),
            "repos": [
                {
                    "name": "sekeuitest",
                    "kind": "documentation",
                    "snapshot_sha": "1" * 40,
                    "snapshot_path": str(snapshot),
                    "is_document_repo": True,
                }
            ],
            "paths": {"run_dir": str(run_dir)},
        }
        write_json(run_dir / "run-manifest.json", manifest)
        return run_dir, snapshot, config_path, manifest

    def _parsed_stage4(self) -> dict:
        return {
            "valid": True,
            "errors": [],
            "documents": [
                {
                    "name": "4187-阶段四-测试用例文档.md",
                    "path": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                    "sha256": "abc123",
                    "caseCount": 1,
                }
            ],
            "cases": [
                {
                    "id": "TC-001",
                    "priority": "P0",
                    "title": "创建后列表可见",
                    "requirements": ["4187"],
                    "sourceDigest": "digest-1",
                    "documentPath": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                }
            ],
        }

    def _make_scan_repo(
        self,
        root: Path,
        *,
        subject: str = "4187 change",
    ) -> tuple[Path, str]:
        repo = root / "svc"
        repo.mkdir()

        def git(*args: str) -> str:
            completed = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if completed.returncode != 0:
                raise AssertionError(
                    f"git {' '.join(args)} failed: "
                    f"{completed.stderr or completed.stdout}"
                )
            return completed.stdout.strip()

        git("init", "-q")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "Test")
        git("config", "commit.gpgsign", "false")
        git("config", "core.autocrlf", "false")
        source = repo / "src.txt"
        source.write_text("v1\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "init")
        source.write_text("v2\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", subject)
        return repo, git("rev-parse", "HEAD")

    def _plan_run(self, root: Path) -> tuple[Path, Path, dict, str]:
        run_dir, _, config_path, _ = self._base_run(root)
        generated_at = "2026-12-22 16:36:54"
        plan = {
            "schemaVersion": "6.0",
            "runId": RUN_ID,
            "generatedAt": generated_at,
            "cases": [
                {
                    "id": "TC-001",
                    "documentPath": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                }
            ],
        }
        plan_path = run_dir / "tc-plan.json"
        write_json(plan_path, plan)
        digest = hashlib.sha256(plan_path.read_bytes()).hexdigest()
        manifest = runner.load_run(run_dir)
        manifest["execution"]["tc"]["status"] = "PENDING"
        manifest["paths"].update(
            {
                "tc_plan": str(plan_path),
                "tc_plan_sha256": digest,
                "tc_plan_generated_at": generated_at,
            }
        )
        capabilities_path = run_dir / "api-capabilities.json"
        write_json(
            capabilities_path,
            {
                "binding": {},
                "allowed": [],
                "blocked": [],
                "allowedCount": 0,
            },
        )
        manifest["paths"]["api_capabilities"] = str(capabilities_path)
        runner.save_run(run_dir, manifest)
        return run_dir, config_path, runner.load_run(run_dir), digest

    def test_retry_requires_completed_result_before_reset_or_environment_checks(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, config_path, manifest, _ = self._plan_run(Path(raw))
            result_path = run_dir / "tc-result.json"
            args = Namespace(
                run=str(run_dir), config=str(config_path), retry=True, retry_blocked=True,
            )
            partial = {
                "progress": {"completed": 1, "total": 2},
                "data": {"cases": [
                    {"id": "TC-001", "documentPath": "a.md", "status": "blocked"},
                    {"id": "TC-002", "documentPath": "a.md", "status": "not_run"},
                ]},
            }

            def snapshot():
                return {p: p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}

            for status in ("PARTIAL", "BLOCKED", "FAILED", "SKIPPED_BY_USER", "COMPLETED", "invalid"):
                with self.subTest(status=status):
                    manifest["execution"]["tc"].update(
                        status=status if status in ("PARTIAL", "FAILED") else "PENDING",
                        progress=partial["progress"],
                    )
                    runner.save_run(run_dir, manifest)
                    if status == "invalid":
                        result_path.write_bytes(b"{")
                    elif status == "COMPLETED":
                        write_json(result_path, {"status": status, "data": None})
                    else:
                        write_json(result_path, {"status": status, **partial})
                    before = snapshot()
                    with patch.object(runner, "load_config") as load_config:
                        for command in (runner.cmd_prepare_tc_plan, runner.cmd_execute_tc):
                            result = command(args)
                            self.assertFalse(result["ok"])
                            self.assertEqual(result["status"], "BLOCKED")
                            self.assertIn("RETRY_BLOCKED_", result["message"])
                            self.assertEqual(snapshot(), before)
                        load_config.assert_not_called()

    def test_retry_blocked_preserves_previous_tc_result_on_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir, config_path, manifest, _ = self._plan_run(root)
            previous = {
                "status": "COMPLETED",
                "message": "",
                "progress": {"completed": 2, "total": 2},
                "finishedAt": "2026-12-22 16:40",
                "data": {
                    "totalCases": 2,
                    "passed": 1,
                    "failed": 0,
                    "blocked": 1,
                    "notRun": 0,
                    "cases": [
                        {"id": "TC-001", "documentPath": "docs/web/仓储/4187-阶段四-测试用例文档.md", "status": "passed"},
                        {"id": "TC-002", "documentPath": "docs/web/仓储/4187-阶段四-测试用例文档.md", "status": "blocked"},
                    ],
                },
            }
            write_json(run_dir / "tc-result.json", previous)
            before_bytes = (run_dir / "tc-result.json").read_bytes()

            stored_caps = json.loads((run_dir / "api-capabilities.json").read_text(encoding="utf-8"))
            refusal = {
                "status": "BLOCKED",
                "message": "REPAIR_LIMIT_EXCEEDED：TC-002 已达上限",
                "progress": {"completed": 0, "total": 2},
                "finishedAt": "2026-12-22 16:50",
                "data": None,
                "_notPersisted": True,
            }
            with patch.object(
                runner, "load_tc_environment", return_value=object()
            ), patch.object(
                runner, "discover_api_capabilities", return_value=stored_caps
            ), patch.object(
                runner, "execute_tc_plan", return_value=refusal
            ) as exec_mock:
                result = runner.cmd_execute_tc(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        timeout=None,
                        retry_blocked=True,
                    )
                )
            self.assertFalse(result["ok"])
            self.assertIn("REPAIR_LIMIT_EXCEEDED", result["message"])
            exec_mock.assert_called_once()
            self.assertTrue(exec_mock.call_args.kwargs.get("retry_blocked"))
            self.assertEqual((run_dir / "tc-result.json").read_bytes(), before_bytes)
            saved = runner.load_run(run_dir)
            self.assertEqual(saved["execution"]["tc"]["status"], "COMPLETED")
            self.assertTrue((run_dir / "tc-plan.json").is_file())

            # Missing previous tc-result.json -> refused without executing or creating a fake result.
            (run_dir / "tc-result.json").unlink()
            with patch.object(runner, "execute_tc_plan") as exec_mock2:
                missing_result = runner.cmd_execute_tc(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        timeout=None,
                        retry_blocked=True,
                    )
                )
            self.assertFalse(missing_result["ok"])
            exec_mock2.assert_not_called()
            self.assertFalse((run_dir / "tc-result.json").exists())

    def test_persist_extension_result_updates_manifest_and_redacts(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _, _, _ = self._base_run(Path(raw))
            manifest = runner.load_run(run_dir)
            result = {
                "status": "COMPLETED",
                "message": "Authorization: Bearer synthetic-token-123456789",
                "progress": {"completed": 1, "total": 1},
                "finishedAt": "2026-12-22 16:00",
                "data": {"ok": True},
            }
            path = runner._persist_extension_result(
                run_dir,
                manifest,
                "ut",
                result,
                extra_secrets=("synthetic-token-123456789",),
            )
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("synthetic-token", saved["message"])
            reloaded = runner.load_run(run_dir)
            self.assertEqual(reloaded["execution"]["ut"]["status"], "COMPLETED")
            self.assertEqual(
                reloaded["execution"]["ut"]["progress"],
                {"completed": 1, "total": 1},
            )

    def test_prepare_tc_plan_blocks_invalid_stage4_document(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _, config_path, _ = self._base_run(Path(raw))
            write_json(
                run_dir / "docs-index.json",
                {
                    "status": "ok",
                    "requirements": ["4187"],
                    "documents": [
                        {
                            "stage": "阶段四-测试用例",
                            "path": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                        }
                    ],
                },
            )
            parsed = {
                "valid": False,
                "documents": [],
                "cases": [],
                "errors": [
                    {
                        "code": "DOC_SCHEMA_INVALID",
                        "path": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                        "line": 12,
                        "message": "列结构不匹配。",
                    }
                ],
            }
            with patch.object(
                runner,
                "parse_stage4_documents",
                return_value=parsed,
            ):
                result = runner.cmd_prepare_tc_plan(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        actions=None,
                        emit_actions_template=None,
                    )
                )
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("DOC_SCHEMA_INVALID", result["message"])
            tc_result = json.loads(
                (run_dir / "tc-result.json").read_text(encoding="utf-8")
            )
            self.assertIsNone(tc_result["data"])
            self.assertFalse((run_dir / "tc-plan.json").exists())

    def test_prepare_tc_plan_compiles_all_cases(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _, config_path, _ = self._base_run(Path(raw))
            write_json(
                run_dir / "docs-index.json",
                {
                    "status": "ok",
                    "requirements": ["4187"],
                    "documents": [
                        {
                            "stage": "阶段四-测试用例",
                            "path": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                        }
                    ],
                },
            )
            actions_path = run_dir / "tc-actions.json"
            write_json(
                actions_path,
                {
                    "schemaVersion": "6.0",
                    "cases": [
                        {
                            "id": "TC-001",
                            "documentPath": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                            "fixtures": [],
                            "browser": [
                                {"type": "goto", "path": "/warehouse/list"},
                                {
                                    "type": "assertText",
                                    "text": "仓库列表",
                                },
                            ],
                            "apiAssertions": [],
                            "dbAssertions": [],
                            "dataSummary": "无需新增数据",
                        }
                    ]
                },
            )
            with patch.object(
                runner,
                "parse_stage4_documents",
                return_value=self._parsed_stage4(),
            ):
                result = runner.cmd_prepare_tc_plan(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        actions=str(actions_path),
                        emit_actions_template=None,
                    )
                )
            self.assertEqual(result["status"], "READY")
            self.assertEqual(result["plannedCases"], 1)
            plan = json.loads((run_dir / "tc-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["cases"][0]["id"], "TC-001")
            self.assertEqual(plan["cases"][0]["browser"][0]["type"], "goto")
            manifest = runner.load_run(run_dir)
            self.assertEqual(manifest["execution"]["tc"]["status"], "PENDING")
            plan_path = run_dir / "tc-plan.json"
            self.assertEqual(manifest["paths"]["tc_plan"], str(plan_path))
            self.assertEqual(
                manifest["paths"]["tc_plan_sha256"],
                hashlib.sha256(plan_path.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                manifest["paths"]["tc_plan_generated_at"],
                plan["generatedAt"],
            )

    def test_prepare_tc_plan_failure_and_template_remove_stale_plan(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir, _, config_path, _ = self._base_run(root)

            def write_stale_state() -> None:
                write_json(run_dir / "tc-plan.json", {"stale": True})
                write_json(run_dir / "tc-result.json", {"status": "COMPLETED"})
                manifest = runner.load_run(run_dir)
                manifest["execution"]["tc"]["status"] = "COMPLETED"
                manifest["paths"].update(
                    {
                        "tc_plan": str(run_dir / "tc-plan.json"),
                        "tc_plan_sha256": "a" * 64,
                        "tc_plan_generated_at": "2026-12-22 16:36:54",
                        "tc_result": str(run_dir / "tc-result.json"),
                    }
                )
                runner.save_run(run_dir, manifest)

            write_stale_state()
            failed = runner.cmd_prepare_tc_plan(
                Namespace(
                    run=str(run_dir),
                    config=str(config_path),
                    actions=None,
                    emit_actions_template=None,
                )
            )
            self.assertEqual(failed["status"], "BLOCKED")
            self.assertFalse((run_dir / "tc-plan.json").exists())
            self.assertEqual(
                json.loads((run_dir / "tc-result.json").read_text(encoding="utf-8"))[
                    "status"
                ],
                "BLOCKED",
            )
            manifest = runner.load_run(run_dir)
            self.assertEqual(manifest["execution"]["tc"]["status"], "BLOCKED")
            for key in ("tc_plan", "tc_plan_sha256", "tc_plan_generated_at"):
                self.assertNotIn(key, manifest["paths"])

            write_json(
                run_dir / "docs-index.json",
                {
                    "status": "ok",
                    "requirements": ["4187"],
                    "documents": [
                        {
                            "stage": "阶段四-测试用例",
                            "path": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                        }
                    ],
                },
            )
            write_stale_state()
            template_path = root / "tc-actions.template.json"
            with patch.object(
                runner,
                "parse_stage4_documents",
                return_value=self._parsed_stage4(),
            ):
                templated = runner.cmd_prepare_tc_plan(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        actions=None,
                        emit_actions_template=str(template_path),
                    )
                )
            self.assertEqual(templated["status"], "TEMPLATE_READY")
            self.assertTrue(template_path.is_file())
            self.assertFalse((run_dir / "tc-plan.json").exists())
            self.assertFalse((run_dir / "tc-result.json").exists())
            manifest = runner.load_run(run_dir)
            self.assertEqual(manifest["execution"]["tc"]["status"], "PENDING")
            for key in ("tc_plan", "tc_plan_sha256", "tc_plan_generated_at"):
                self.assertNotIn(key, manifest["paths"])

    def _assert_rescan_rejected(self, run_dir: Path) -> None:
        files = [run_dir / name for name in ("run-manifest.json", "scan.json", "change-set.json")]
        before = [path.read_bytes() if path.exists() else None for path in files]
        with self.assertRaisesRegex(runner.ReviewError, "init-run"):
            runner.cmd_scan(Namespace(run=str(run_dir), dependency=["svc:missing.txt"]))
        self.assertEqual(before, [path.read_bytes() if path.exists() else None for path in files])

    def test_index_docs_rejects_missing_source_even_when_basename_exists(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, snapshot, _, _ = self._base_run(Path(raw))
            source = snapshot / "docs/源需求/说明.md"
            source.parent.mkdir(parents=True)
            source.write_text("其他需求", encoding="utf-8")
            document = snapshot / "docs/web/仓储/4187-阶段一.md"
            document.parent.mkdir(parents=True)
            for reference in (
                "docs/源需求/错误目录/说明.md",
                "错误目录/说明.md",
                r"错误目录\说明.md",
                ".说明.md",
                "./说明.md",
                "../docs/源需求/说明.md",
                "../../../../docs/源需求/说明.md",
            ):
                with self.subTest(reference=reference):
                    document.write_text(
                        "---\nrequirements: ['4187']\n"
                        f"source: ['docs/源需求/说明.md', '{reference}']\n---\n",
                        encoding="utf-8",
                    )
                    with self.assertRaises(runner.ReviewError) as caught:
                        runner.cmd_index_docs(Namespace(run=str(run_dir)))
                    self.assertIn(document.name, str(caught.exception))
                    self.assertIn(reference, str(caught.exception))
                    index = runner.read_json(run_dir / "docs-index.json")
                    self.assertEqual(index["status"], "pending")
                    self.assertNotIn("source_documents", index)

    def test_index_docs_failure_blocks_reuse_of_previously_misresolved_source(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, snapshot, _, manifest = self._base_run(Path(raw))
            manifest["scan_status"] = "ok"
            runner.save_run(run_dir, manifest)
            write_json(run_dir / "change-set.json", {"run_id": RUN_ID})
            previous = "docs/源需求/说明.md"
            (snapshot / previous).parent.mkdir(parents=True)
            (snapshot / previous).write_text("旧版本", encoding="utf-8")
            write_json(
                run_dir / "docs-index.json",
                {"status": "ok", "source_documents": [{"path": previous}]},
            )
            document = snapshot / "docs/web/仓储/4187-阶段一.md"
            document.parent.mkdir(parents=True)
            document.write_text(
                "---\nrequirements: ['4187']\nsource: docs/源需求/新版/说明.md\n---\n",
                encoding="utf-8",
            )
            args = Namespace(run=str(run_dir))
            with self.assertRaisesRegex(runner.ReviewError, "新版/说明.md"):
                runner.cmd_index_docs(args)
            with self.assertRaisesRegex(runner.ReviewError, "docs-index"):
                runner.cmd_source_text(args)
            with self.assertRaisesRegex(runner.ReviewError, "docs-index"):
                runner._load_run_context(run_dir)

            source = snapshot / "docs/源需求/新版/说明.md"
            source.parent.mkdir()
            source.write_text("新版本", encoding="utf-8")
            with patch.object(runner, "git", return_value=""):
                runner.cmd_index_docs(args)
            _, _, index = runner._load_run_context(run_dir)
            self.assertEqual(index["source_documents"][0]["path"], "docs/源需求/新版/说明.md")
            self.assertEqual(
                runner.cmd_source_text(args)["items"][0]["sha256"], runner.sha256_file(source)
            )

    def test_index_docs_preserves_explicit_source_and_merges_shared_references(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, snapshot, _, _ = self._base_run(Path(raw))
            docs = snapshot / "docs"
            source = docs / "源需求/说明.md"
            source.parent.mkdir(parents=True)
            source.write_text("共享需求", encoding="utf-8")
            nested = docs / "源需求/新版/说明.md"
            nested.parent.mkdir()
            nested.write_text("新版需求", encoding="utf-8")
            document_dir = docs / "web/仓储"
            document_dir.mkdir(parents=True)
            (document_dir / "说明.md").write_text("当前模块", encoding="utf-8")
            (snapshot / "说明.md").write_text("仓库根目录", encoding="utf-8")
            (document_dir / "4187-阶段一.md").write_text(
                "---\nrequirements: ['4187']\nsource: ['./说明.md', '说明.md', '新版/说明.md']\n---\n",
                encoding="utf-8",
            )
            (document_dir / "4187-阶段二.md").write_text(
                "---\nrequirements: ['4187', '4201']\n"
                "source: ['../../源需求/说明.md', 'docs\\源需求\\说明.md']\n---\n",
                encoding="utf-8",
            )
            args = Namespace(run=str(run_dir))
            with patch.object(runner, "git", return_value=""):
                runner.cmd_index_docs(args)
            index = runner.read_json(run_dir / "docs-index.json")
            self.assertEqual(
                {item["path"]: item["requirements"] for item in index["source_documents"]},
                {
                    "docs/web/仓储/说明.md": ["4187"],
                    "docs/源需求/说明.md": ["4187", "4201"],
                    "docs/源需求/新版/说明.md": ["4187"],
                },
            )
            extracted = runner.cmd_source_text(args)
            self.assertTrue(extracted["ok"])
            text = (run_dir / "logs/source-text/all-sources.txt").read_text(encoding="utf-8")
            self.assertIn("当前模块", text)
            self.assertIn("共享需求", text)
            self.assertIn("新版需求", text)
            self.assertNotIn("仓库根目录", text)

    def test_scan_rejects_running_and_legacy_completed_runs(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _, _, manifest = self._base_run(Path(raw))
            manifest["scan_status"] = "running"
            runner.save_run(run_dir, manifest)
            write_json(run_dir / "scan.json", {"status": "pending"})
            self._assert_rescan_rejected(run_dir)

            del manifest["scan_status"]
            runner.save_run(run_dir, manifest)
            write_json(run_dir / "scan.json", {"status": "not_found"})
            self._assert_rescan_rejected(run_dir)

    def test_scan_failure_and_not_found_consume_the_only_attempt(self) -> None:
        for expected_status, subject in (
            ("failed", "4187 change"),
            ("not_found", "unrelated change"),
            ("not_found", "documentation\n\nRefs #4187"),
        ):
            with self.subTest(subject=subject), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                run_dir, _, _, _ = self._base_run(root)
                repo, sha = self._make_scan_repo(root, subject=subject)
                manifest = runner.load_run(run_dir)
                manifest["repos"].append(
                    {
                        "name": "svc",
                        "kind": "backend",
                        "snapshot_sha": sha,
                        "fetched_sha": "0" * 40 if expected_status == "failed" else sha,
                        "ls_remote_sha": sha,
                        "snapshot_path": str(repo),
                        "is_document_repo": False,
                    }
                )
                runner.save_run(run_dir, manifest)
                result = runner.cmd_scan(Namespace(run=str(run_dir)))
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], expected_status)
                scan = json.loads(
                    (run_dir / "scan.json").read_text(encoding="utf-8")
                )
                self.assertEqual(scan["status"], expected_status)
                self.assertFalse((run_dir / "change-set.json").exists())
                self._assert_rescan_rejected(run_dir)
                manifest = runner.load_run(run_dir)
                self.assertEqual(manifest["scan_status"], expected_status)
                self.assertNotIn("change_set", manifest)
                if expected_status == "failed":
                    self.assertTrue(scan["errors"])
                else:
                    self.assertIn(
                        "未在已核验的业务仓库快照中找到可纳入的关联提交",
                        result["errors"][0],
                    )

    def test_scan_exception_consumes_the_only_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir, _, _, _ = self._base_run(root)
            repo, sha = self._make_scan_repo(root)
            manifest = runner.load_run(run_dir)
            manifest["repos"].append(
                {
                    "name": "svc",
                    "kind": "backend",
                    "snapshot_sha": sha,
                    "fetched_sha": sha,
                    "ls_remote_sha": sha,
                    "snapshot_path": str(repo),
                    "is_document_repo": False,
                }
            )
            runner.save_run(run_dir, manifest)
            result = runner.cmd_scan(
                Namespace(
                    run=str(run_dir),
                    dependency=["svc:../outside"],
                )
            )
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "failed")
            scan = json.loads(
                (run_dir / "scan.json").read_text(encoding="utf-8")
            )
            self.assertEqual(scan["status"], "failed")
            self.assertTrue(scan["errors"])
            self.assertFalse((run_dir / "change-set.json").exists())
            self._assert_rescan_rejected(run_dir)
            saved = runner.load_run(run_dir)
            self.assertEqual(saved["scan_status"], "failed")
            self.assertNotIn("change_set", saved)

    def test_scan_only_includes_matching_non_merge_subjects(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir, _, _, manifest = self._base_run(root)
            manifest["scope"].update(requirements=["4187", "4201"], requirement_key="4187-4201")
            repo, first = self._make_scan_repo(root, subject="feat: #4187\n\nRefs #4201")
            runner.git(repo, "checkout", "-q", "-b", "topic")
            (repo / "context.txt").write_text("context", encoding="utf-8")
            runner.git(repo, "add", "context.txt")
            runner.git(repo, "commit", "-qm", "notes\n\nRefs #4187")
            body_only = runner.git(repo, "rev-parse", "HEAD")
            runner.git(repo, "checkout", "-q", "--detach", first)
            (repo / "src.txt").write_text("v3", encoding="utf-8")
            runner.git(repo, "commit", "-qam", "fix: !4187 14187 41870")
            overlap = runner.git(repo, "rev-parse", "HEAD")
            runner.git(repo, "merge", "--no-ff", "-qm", "Merge #4187", "topic")
            merge = runner.git(repo, "rev-parse", "HEAD")
            (repo / "shared.txt").write_text("feature", encoding="utf-8")
            runner.git(repo, "add", "shared.txt")
            runner.git(repo, "commit", "-qm", "feat: #4201 / 4187")
            shared = runner.git(repo, "rev-parse", "HEAD")

            other = root / "other"
            other.mkdir()
            second_repo, second = self._make_scan_repo(other, subject="fix: #4201")
            for name, path, sha in (("svc", repo, shared), ("other", second_repo, second)):
                manifest["repos"].append({
                    "name": name,
                    "snapshot_path": str(path),
                    "snapshot_sha": sha,
                    "fetched_sha": sha,
                    "ls_remote_sha": sha,
                })
            runner.save_run(run_dir, manifest)

            args = runner.build_parser().parse_args(
                ["scan", "--run", str(run_dir), "--dependency", "svc:context.txt"]
            )
            result = args.func(args)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["summary"]["commits"], 3)
            self.assertEqual(result["summary"]["files"], 3)
            changes = runner.read_json(run_dir / "change-set.json")
            self.assertEqual(
                {item["sha"]: item["requirements"] for item in changes["commits"]},
                {first: ["4187"], shared: ["4187", "4201"], second: ["4201"]},
            )
            self.assertEqual({item["source"] for item in changes["commits"]}, {"grep"})
            self.assertEqual(
                {(item["repo"], item["path"]) for item in changes["files"]},
                {("svc", "src.txt"), ("svc", "shared.txt"), ("other", "src.txt")},
            )
            self.assertEqual(changes["context_files"], [{"repo": "svc", "path": "context.txt"}])
            self.assertEqual([item["sha"] for item in changes["suspicious_commits"]], [body_only])
            self.assertEqual([item["sha"] for item in changes["suspected_fix_candidates"]], [overlap])
            self.assertEqual([item["sha"] for item in changes["merge_candidates"]], [merge])

    def test_cmd_scan_verified_commit_writes_ok_change_set(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir, _, _, _ = self._base_run(root)
            repo, sha = self._make_scan_repo(root)
            manifest = runner.load_run(run_dir)
            manifest["repos"].append(
                {
                    "name": "svc",
                    "kind": "backend",
                    "snapshot_sha": sha,
                    "fetched_sha": sha,
                    "ls_remote_sha": sha,
                    "snapshot_path": str(repo),
                    "is_document_repo": False,
                }
            )
            runner.save_run(run_dir, manifest)
            write_json(run_dir / "scan.json", {"status": "pending"})
            result = runner.cmd_scan(Namespace(run=str(run_dir)))
            self.assertTrue(result["ok"])
            self._assert_rescan_rejected(run_dir)
            self.assertEqual(result["status"], "ok")
            change_set = json.loads(
                (run_dir / "change-set.json").read_text(encoding="utf-8")
            )
            self.assertEqual(change_set["commits"][0]["sha"], sha)
            manifest = runner.load_run(run_dir)
            self.assertEqual(manifest["scan_status"], "ok")
            self.assertEqual(
                manifest["change_set"],
                str(run_dir / "change-set.json"),
            )

    def test_execute_tc_rejects_stale_or_noncanonical_plan(self) -> None:
        mutations = [
            (
                "digest",
                lambda run_dir, manifest: manifest["paths"].update(
                    {"tc_plan_sha256": "0" * 64}
                ),
                "TC_PLAN_STALE",
            ),
            (
                "generated",
                lambda run_dir, manifest: manifest["paths"].update(
                    {"tc_plan_generated_at": "2020-01-01 00:00"}
                ),
                "TC_PLAN_STALE",
            ),
            (
                "status",
                lambda run_dir, manifest: manifest["execution"]["tc"].update(
                    {"status": "COMPLETED"}
                ),
                "TC_PLAN_INVALID",
            ),
            (
                "noncanonical",
                lambda run_dir, manifest: manifest["paths"].update(
                    {"tc_plan": str(run_dir.parent / "other-plan.json")}
                ),
                "TC_PLAN_INVALID",
            ),
            (
                "missing_digest",
                lambda run_dir, manifest: manifest["paths"].pop(
                    "tc_plan_sha256",
                    None,
                ),
                "TC_PLAN_STALE",
            ),
        ]
        for label, mutate, expected in mutations:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                run_dir, config_path, manifest, _ = self._plan_run(root)
                mutate(run_dir, manifest)
                runner.save_run(run_dir, manifest)
                with patch.object(runner, "execute_tc_plan") as execute_mock:
                    result = runner.cmd_execute_tc(
                        Namespace(
                            run=str(run_dir),
                            config=str(config_path),
                            timeout=None,
                        )
                    )
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn(expected, result["message"])
                execute_mock.assert_not_called()
                self.assertFalse((run_dir / "tc-plan.json").exists())
                self.assertTrue((run_dir / "tc-result.json").is_file())
                saved = runner.load_run(run_dir)
                self.assertEqual(saved["execution"]["tc"]["status"], "BLOCKED")
                for key in ("tc_plan", "tc_plan_sha256", "tc_plan_generated_at"):
                    self.assertNotIn(key, saved["paths"])

    def test_execute_tc_blocks_stale_capability_manifest_and_clears_plan(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir, config_path, manifest, _ = self._plan_run(root)
            fresh = {
                "binding": {"snapshotShas": {"svc": "f" * 40}},
                "allowed": [],
                "blocked": [],
                "allowedCount": 0,
            }
            with patch.object(
                runner,
                "load_tc_environment",
                return_value=object(),
            ), patch.object(
                runner,
                "discover_api_capabilities",
                return_value=fresh,
            ), patch.object(runner, "execute_tc_plan") as execute_mock:
                result = runner.cmd_execute_tc(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        timeout=None,
                    )
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("TC_API_CAPABILITIES_STALE", result["message"])
            execute_mock.assert_not_called()
            self.assertFalse((run_dir / "tc-plan.json").exists())
            saved = runner.load_run(run_dir)
            self.assertEqual(saved["execution"]["tc"]["status"], "BLOCKED")

    def test_execute_tc_verifies_capabilities_and_persists_result(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir, config_path, manifest, _ = self._plan_run(root)
            stored = json.loads(
                (run_dir / "api-capabilities.json").read_text(encoding="utf-8")
            )
            completed = {
                "status": "COMPLETED",
                "message": "",
                "progress": {"completed": 1, "total": 1},
                "finishedAt": "2026-12-22 16:40",
                "data": {
                    "totalCases": 1,
                    "passed": 1,
                    "failed": 0,
                    "blocked": 0,
                    "notRun": 0,
                },
            }
            with patch.object(
                runner,
                "load_tc_environment",
                return_value=object(),
            ), patch.object(
                runner,
                "discover_api_capabilities",
                return_value=stored,
            ) as discover_mock, patch.object(
                runner,
                "execute_tc_plan",
                return_value=completed,
            ) as execute_mock:
                result = runner.cmd_execute_tc(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        timeout=None,
                    )
                )
            discover_mock.assert_called_once()
            execute_mock.assert_called_once()
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["passed"], 1)
            self.assertTrue((run_dir / "tc-plan.json").is_file())
            saved = runner.load_run(run_dir)
            self.assertEqual(saved["execution"]["tc"]["status"], "COMPLETED")

    def test_prepare_tc_plan_blocks_actions_rejected_by_executor(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _, config_path, _ = self._base_run(Path(raw))
            write_json(
                run_dir / "docs-index.json",
                {
                    "status": "ok",
                    "requirements": ["4187"],
                    "documents": [
                        {
                            "stage": "阶段四-测试用例",
                            "path": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                        }
                    ],
                },
            )
            actions_path = run_dir / "tc-actions.json"
            write_json(
                actions_path,
                {
                    "schemaVersion": "6.0",
                    "cases": [
                        {
                            "id": "TC-001",
                            "documentPath": "docs/web/仓储/4187-阶段四-测试用例文档.md",
                            "browser": [{"type": "click"}],
                        }
                    ],
                },
            )
            with patch.object(
                runner,
                "parse_stage4_documents",
                return_value=self._parsed_stage4(),
            ):
                result = runner.cmd_prepare_tc_plan(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        actions=str(actions_path),
                        emit_actions_template=None,
                    )
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("TC_PLAN_INVALID", result["message"])
            self.assertIn("click 需要 target 或 selector", result["message"])
            self.assertFalse((run_dir / "tc-plan.json").exists())

    def test_execute_ut_persists_normalized_result(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _, config_path, _ = self._base_run(Path(raw))
            write_json(
                run_dir / "change-set.json",
                {
                    "requirements": ["4187"],
                    "commits": [],
                    "files": [],
                },
            )
            mocked = {
                "status": "COMPLETED",
                "message": "",
                "progress": {"completed": 1, "total": 1},
                "finishedAt": "2026-12-22 16:00",
                "data": {
                    "finishedAt": "2026-12-22 16:00",
                    "aggregate": {},
                    "modules": [{"name": "repo-a"}],
                },
            }
            with patch.object(
                runner,
                "run_ut_execution",
                return_value=mocked,
            ) as mocked_run:
                result = runner.cmd_execute_ut(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        timeout=None,
                    )
                )
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["modules"], 1)
            self.assertEqual(mocked_run.call_args.kwargs["timeout"], 120)
            self.assertTrue((run_dir / "ut-result.json").is_file())

    def test_skip_commands_do_not_execute_or_write_results(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _, config_path, _ = self._base_run(
                Path(raw),
                requested_ut=False,
                requested_tc=False,
            )
            ut = runner.cmd_execute_ut(
                Namespace(run=str(run_dir), config=str(config_path), timeout=None)
            )
            api = runner.cmd_discover_api(
                Namespace(run=str(run_dir), config=str(config_path))
            )
            plan = runner.cmd_prepare_tc_plan(
                Namespace(
                    run=str(run_dir),
                    config=str(config_path),
                    actions=None,
                    emit_actions_template=None,
                )
            )
            self.assertEqual(ut["status"], "SKIPPED_BY_USER")
            self.assertEqual(api["status"], "SKIPPED_BY_USER")
            self.assertEqual(plan["status"], "SKIPPED_BY_USER")
            self.assertFalse((run_dir / "ut-result.json").exists())
            self.assertFalse((run_dir / "tc-result.json").exists())
            self.assertFalse((run_dir / "api-capabilities.json").exists())

    def test_publish_evidence_summary_is_disabled_by_default(self) -> None:
        self.assertFalse(runner._publish_evidence_enabled({}))
        self.assertFalse(
            runner._publish_evidence_enabled(
                {"publish": {"evidence": {"enabled": True}}}
            )
        )
        self.assertFalse(
            runner._publish_evidence_enabled(
                {"publish": {"evidence": {"enabled": False}}}
            )
        )


if __name__ == "__main__":
    unittest.main()
