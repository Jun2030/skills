from __future__ import annotations

import json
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
                    "cases": [
                        {
                            "id": "TC-001",
                            "fixtures": [],
                            "browser": [
                                {"action": "goto", "path": "/warehouse/list"}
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
            self.assertEqual(plan["cases"][0]["browser"][0]["action"], "goto")
            manifest = runner.load_run(run_dir)
            self.assertEqual(manifest["execution"]["tc"]["status"], "PENDING")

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

    def test_publish_evidence_is_enabled_by_default(self) -> None:
        self.assertTrue(runner._publish_evidence_enabled({}))
        self.assertFalse(
            runner._publish_evidence_enabled(
                {"publish": {"evidence": {"enabled": False}}}
            )
        )


if __name__ == "__main__":
    unittest.main()
