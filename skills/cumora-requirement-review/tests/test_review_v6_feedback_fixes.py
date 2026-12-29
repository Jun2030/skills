from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import review_common as common  # noqa: E402
import review_evidence as evidence  # noqa: E402
import review_report as report  # noqa: E402
import review_runner as runner  # noqa: E402
import review_tc_env as tc_env  # noqa: E402
import review_tc_runner as tc_runner  # noqa: E402
import review_ut as review_ut  # noqa: E402
from test_review_v6 import (  # noqa: E402
    build_inputs,
    build_valid_tc_plan,
    make_completed_report,
    make_tc_data,
    write_completed_evidence,
    write_stage4_document,
)
from test_review_v6 import RUN_ID as V6_TEST_RUN_ID  # noqa: E402


PW_FIELD = "user_" + "pass" + "word"
CRED_VALUE = "S" + "ynthetic-Pw-Only-9!"


def write_tc_env_snapshot(
    base: Path,
    *,
    profile: str = "v1_test",
    web: str = "https://test.irecircle.com",
    app: str | None = "https://apptest.irecircle.com/mobile/#",
) -> tuple[Path, Path]:
    snapshot = base / "sekeuitest"
    lines = [
        "v1web:",
        f'  base_url: "{web}"',
        '  home_page: "/dashboard"',
        '  company_name: "测试公司"',
    ]
    if app is not None:
        lines.extend(["v1app:", f'  base_url: "{app}"'])
    lines.extend(
        [
            "user:",
            '  user_phone: "13800000001"',
            f'  pass{"word"}: "{CRED_VALUE}"',
        ]
    )
    config_path = snapshot / "config" / f"{profile}.yml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    db_path = base / "test-db.json"
    db_path.write_text(
        json.dumps(
            {
                "environment": "test",
                "driver": "mysql",
                "readOnlyByDefault": True,
                "host": "127.0.0.1",
                "port": 3306,
                "database": "test_db",
                "username": "reader",
                "pass" + "word": "db-" + "secret-only",
            }
        ),
        encoding="utf-8",
    )
    return snapshot.resolve(), db_path.resolve()


class TcEnvironmentFeedbackTests(unittest.TestCase):
    def test_v1_test_app_hash_base_url_loads_and_joins_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = write_tc_env_snapshot(Path(tmp))
            env = tc_env.load_tc_environment(snapshot, db_path, profile="v1_test")
            self.assertEqual(env.web_origin, "https://test.irecircle.com")
            self.assertEqual(
                env.app_origin, "https://apptest.irecircle.com/mobile/#"
            )
            self.assertEqual(env.environment_warnings, ())
            app_url = tc_runner.resolve_browser_url(
                {"origin": "app", "path": "/pages/workbench/index"}, env
            )
            self.assertEqual(
                app_url,
                "https://apptest.irecircle.com/mobile/#/pages/workbench/index",
            )
            web_url = tc_runner.resolve_browser_url(
                {"path": "wms/transfer"}, env
            )
            self.assertEqual(web_url, "https://test.irecircle.com/wms/transfer")
            with self.assertRaises(tc_runner.PlanValidationError):
                tc_runner.resolve_browser_url(
                    {"origin": "app", "path": "../admin"}, env
                )
            with self.assertRaises(tc_runner.PlanValidationError):
                tc_runner.resolve_browser_url(
                    {"origin": "app", "path": "/pages/a?x=1"}, env
                )
            with self.assertRaises(tc_runner.PlanValidationError):
                tc_runner.resolve_browser_url(
                    {"origin": "app", "url": "https://evil.example.com/pages/a"}, env
                )

    def test_non_test_app_base_url_only_warns_for_non_app_and_blocks_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = write_tc_env_snapshot(
                Path(tmp), app="https://appskmom.irecircle.com/mobile/#"
            )
            env = tc_env.load_tc_environment(snapshot, db_path)
            self.assertEqual(env.app_origin, "")
            self.assertTrue(env.environment_warnings)
            with self.assertRaises(tc_env.TcEnvironmentError):
                tc_env.load_tc_environment(snapshot, db_path, require_app=True)

    def test_traversal_and_query_app_base_urls_rejected(self) -> None:
        bad_values = [
            "https://apptest.irecircle.com/mobile/../admin/#",
            "https://apptest.irecircle.com/%2e%2e/admin/#",
            "https://apptest.irecircle.com/mobile/#?token=1",
            "https://apptest.irecircle.com/mobile/#..",
            "http://apptest.irecircle.com/mobile/#",
            "https://apptest.irecircle.com:bad/mobile/#",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for index, bad in enumerate(bad_values):
                with self.subTest(bad=bad):
                    snapshot, db_path = write_tc_env_snapshot(
                        Path(tmp) / str(index), app=bad
                    )
                    env = tc_env.load_tc_environment(snapshot, db_path)
                    self.assertEqual(env.app_origin, "")
                    with self.assertRaises(tc_env.TcEnvironmentError):
                        tc_env.load_tc_environment(
                            snapshot, db_path, require_app=True
                        )

    def test_pre_and_prod_web_origin_still_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for profile, web in (
                ("v1_pre", "https://pre.irecircle.com"),
                ("v1_prod", "https://skmom.irecircle.com"),
            ):
                with self.subTest(profile=profile):
                    snapshot, db_path = write_tc_env_snapshot(
                        Path(tmp) / profile, profile=profile, web=web
                    )
                    with self.assertRaises(tc_env.TcEnvironmentError):
                        tc_env.load_tc_environment(
                            snapshot, db_path, profile=profile
                        )

    def test_discover_api_distinguishes_env_invalid_and_discovery_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot, db_path = write_tc_env_snapshot(
                root / "bad", web="https://pre.irecircle.com"
            )
            run_dir = root / "run-env"
            run_dir.mkdir()
            manifest = {
                "run_id": "20261224-000000-abcdef0",
                "timezone": "Asia/Shanghai",
                "sekeuitest": {},
                "repos": [
                    {
                        "name": "sekeuitest",
                        "snapshot_path": str(snapshot),
                        "snapshot_sha": "a" * 40,
                        "is_document_repo": True,
                    }
                ],
                "execution": {
                    "tc": {
                        "requested": True,
                        "requestSource": "default",
                        "status": "PENDING",
                    }
                },
            }
            (run_dir / "run-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            isolated_credentials = root / "isolated-credentials.json"
            isolated_credentials.write_text("{}", encoding="utf-8")
            cfg = {
                "sekeuitest": {"path": str(snapshot)},
                "execution": {
                    "tc": {
                        "profile": "v1_test",
                        "testDbConfig": str(db_path),
                        "credentialsFile": str(isolated_credentials),
                    }
                },
            }
            with patch.object(runner, "load_config", return_value=cfg):
                env_res = runner.cmd_discover_api(
                    Namespace(run=str(run_dir), config=None)
                )
            self.assertEqual(env_res["status"], "BLOCKED")
            self.assertTrue(env_res["message"].startswith("TC_ENV_INVALID："))
            self.assertNotIn("discover_api_capabilities", env_res["message"])

            good_snapshot, good_db = write_tc_env_snapshot(
                root / "good", app="https://apptest.irecircle.com/mobile/#"
            )
            run_dir2 = root / "run-discovery"
            run_dir2.mkdir()
            manifest["repos"][0]["snapshot_path"] = str(good_snapshot)
            (run_dir2 / "run-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            cfg["execution"]["tc"]["testDbConfig"] = str(good_db)
            with patch.object(runner, "load_config", return_value=cfg), patch.object(
                runner,
                "discover_api_capabilities",
                side_effect=RuntimeError("synthetic discovery boom"),
            ):
                disc_res = runner.cmd_discover_api(
                    Namespace(run=str(run_dir2), config=None)
                )
            self.assertEqual(disc_res["status"], "BLOCKED")
            self.assertTrue(disc_res["message"].startswith("TC_API_DISCOVERY_FAILED："))

    def test_run_requires_app_uses_stage4_documents_and_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "docs-index.json").write_text(
                json.dumps(
                    {
                        "documents": [
                            {"path": "docs/web_ai/仓储/4184-阶段四-测试用例文档.md"}
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertFalse(runner.run_requires_app(run_dir))
            (run_dir / "tc-plan.json").write_text(
                json.dumps(
                    {
                        "cases": [
                            {
                                "browserActions": [
                                    {"action": "goto", "origin": "app", "path": "/pages/a"}
                                ]
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(runner.run_requires_app(run_dir))
            (run_dir / "tc-plan.json").write_text(
                json.dumps({"cases": []}), encoding="utf-8"
            )
            (run_dir / "docs-index.json").write_text(
                json.dumps(
                    {
                        "documents": [
                            {"path": "docs/mobile_ai/仓储/4184-阶段四-测试用例文档.md"}
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(runner.run_requires_app(run_dir))


def make_java_target(base: Path, module: str = "recircle-mes") -> review_ut.UtTarget:
    snapshot = base / "snapshot"
    snapshot.mkdir(parents=True, exist_ok=True)
    (snapshot / "pom.xml").write_text("<project/>", encoding="utf-8")
    contract = {
        "contract_version": review_ut.SUPPORTED_CONTRACT,
        "repository": {"kind": "java"},
        "modes": {
            "evidence": {
                "collect_coverage": True,
                "command": [
                    "mvn",
                    "-q",
                    "-pl",
                    "{test_modules}",
                    "org.jacoco:jacoco-maven-plugin:0.8.12:prepare-agent",
                    "test",
                    "org.jacoco:jacoco-maven-plugin:0.8.12:report",
                ],
            }
        },
        "tests": {
            "report_files": ["{test_module}/target/surefire-reports/TEST-*.xml"]
        },
        "coverage": {
            "report_files": ["{test_module}/target/site/jacoco/jacoco.xml"]
        },
        "source": {"include": ["**/src/main/java/**/*.java"], "exclude": []},
    }
    return review_ut.UtTarget(
        name=f"recircle-platform/{module}",
        repo_name="recircle-platform",
        snapshot=snapshot,
        kind="java",
        module=module,
        contract=contract,
        changed_lines={},
    )


class UtFeedbackTests(unittest.TestCase):
    def test_java_command_inserts_am_and_maven_opts_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = make_java_target(Path(tmp))
            cmd = review_ut._full_test_command(target)
            self.assertIn("-am", cmd)
            self.assertEqual(cmd[cmd.index("-pl") + 1], "recircle-mes")
            self.assertEqual(cmd[cmd.index("recircle-mes") + 1], "-am")
            self.assertIn("-Dmaven.test.failure.ignore=true", cmd)
            env = review_ut._test_environment(target)
            self.assertIn("-Dfile.encoding=UTF-8", env["MAVEN_OPTS"])

            target.contract["modes"]["evidence"]["command"].append("-am")
            self.assertEqual(review_ut._full_test_command(target).count("-am"), 1)

    def test_run_command_decodes_gbk_bytes(self) -> None:
        code = "import sys; sys.stdout.buffer.write('找不到符号\\n'.encode('gbk'))"
        with tempfile.TemporaryDirectory() as tmp:
            rc, _elapsed, out, _err, timed_out = review_ut._run_command(
                [sys.executable, "-c", code],
                cwd=Path(tmp),
                timeout=30,
                environment=dict(os.environ),
            )
            self.assertEqual(rc, 0)
            self.assertFalse(timed_out)
            self.assertIn("找不到符号", out)

    def test_failure_excerpt_prefers_root_cause_over_maven_help_footer(self) -> None:
        stderr = "\n".join(
            [
                "[ERROR] COMPILATION ERROR :",
                "[ERROR] /x/Foo.java:[12,34] 找不到符号",
                "[ERROR]   符号:   类 QmsThing",
                "[ERROR] -> [Help 1]",
                "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/MojoFailureException",
            ]
        )
        excerpt = review_ut._extract_failure_excerpt("", stderr)
        self.assertIn("找不到符号", excerpt)
        self.assertNotIn("cwiki.apache.org", excerpt)
        self.assertEqual(
            review_ut._classify_failure(excerpt), "COMPILE_FAILED"
        )
        self.assertEqual(
            review_ut._classify_failure(
                "'vitest' is not recognized as an internal or external command"
            ),
            "MISSING_DEPENDENCY",
        )

    def test_execute_target_classifies_vitest_missing_and_maven_compile_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run_dir = base / "run"
            run_dir.mkdir()
            java_target = make_java_target(base / "java")
            java_log = (
                "[ERROR] COMPILATION ERROR :\n"
                "[ERROR] /src/Mes.java:[1,1] 程序包com.recircle.common.api不存在\n"
                "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/MojoFailureException\n"
            ).encode("utf-8")
            with patch.object(
                review_ut.subprocess,
                "Popen",
                return_value=_FakePopen(1, b"", java_log),
            ):
                with self.assertRaises(review_ut.UtExecutionError) as ctx:
                    review_ut._execute_target(
                        java_target,
                        run_dir=run_dir,
                        run_id="20261224-000000-abcdef0",
                        timeout=30,
                    )
            self.assertEqual(ctx.exception.category, "COMPILE_FAILED")
            self.assertIn("程序包", str(ctx.exception))

            web_target = _make_web_target(base / "web")
            (web_target.snapshot / "node_modules" / ".bin").mkdir(parents=True)
            web_err = b"'vitest' is not recognized as an internal or external command,\r\noperable program or batch file.\r\n"
            with patch.object(
                review_ut.subprocess,
                "Popen",
                return_value=_FakePopen(1, b"", web_err),
            ):
                with self.assertRaises(review_ut.UtExecutionError) as ctx_web:
                    review_ut._execute_target(
                        web_target,
                        run_dir=run_dir,
                        run_id="20261224-000000-abcdef0",
                        timeout=30,
                    )
            self.assertEqual(ctx_web.exception.category, "MISSING_DEPENDENCY")
            self.assertIn("vitest", str(ctx_web.exception))

    def test_web_node_modules_junction_reuse_and_safe_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source_repo = base / "source-front"
            snapshot = base / "snapshot-front"
            (source_repo / "node_modules" / ".bin").mkdir(parents=True)
            sentinel = source_repo / "node_modules" / "keep.txt"
            sentinel.write_text("do not delete", encoding="utf-8")
            for folder in (source_repo, snapshot):
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
                (folder / "package.json").write_text(
                    json.dumps({"scripts": {"test:unit": "vitest --run --coverage"}}),
                    encoding="utf-8",
                )
            (source_repo / "node_modules" / ".bin" / "vitest.CMD").write_text(
                "@echo off", encoding="utf-8"
            )
            target = _make_web_target(snapshot.parent)
            target = review_ut.UtTarget(
                name=target.name,
                repo_name=target.repo_name,
                snapshot=snapshot,
                kind="web",
                module=".",
                contract=target.contract,
                changed_lines={},
            )
            link, note = review_ut._prepare_web_node_modules(target, source_repo)
            self.assertIsNotNone(link)
            self.assertIn("锁文件一致", note)
            self.assertTrue((snapshot / "node_modules" / "keep.txt").is_file())
            review_ut._remove_directory_link(link)
            self.assertFalse(os.path.lexists(snapshot / "node_modules"))
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not delete")

            (snapshot / "pnpm-lock.yaml").write_text("lockfileVersion: '8.0'\n", encoding="utf-8")
            with self.assertRaises(review_ut.UtExecutionError) as mismatch:
                review_ut._prepare_web_node_modules(target, source_repo)
            self.assertEqual(mismatch.exception.category, "MISSING_DEPENDENCY")

            target2 = _make_web_target(base / "missing-src-case")
            with self.assertRaises(review_ut.UtExecutionError) as no_src:
                review_ut._prepare_web_node_modules(target2, None)
            self.assertEqual(no_src.exception.category, "MISSING_DEPENDENCY")

    def test_module_outcomes_schema_and_provenance(self) -> None:
        from jsonschema import Draft202012Validator

        schema = json.loads(
            (ROOT / "references" / "schemas" / "report-data.schema.json").read_text(encoding="utf-8")
        )
        validator = Draft202012Validator(schema)
        base, (manifest, _cs, _di) = make_completed_report()
        partial = copy.deepcopy(base)
        partial["execution"]["ut"] = {
            "requested": True,
            "requestSource": "default",
            "status": "PARTIAL",
            "message": "1/2 模块未完成",
            "moduleOutcomes": [
                {
                    "name": "recircle-common",
                    "status": "COMPLETED",
                    "category": "COMPLETED",
                    "evidencePath": "",
                    "actual": {
                        "lineCovered": 1844,
                        "lineTotal": 8007,
                        "lineRate": 23.03,
                        "branchCovered": 838,
                        "branchTotal": 2944,
                        "branchRate": 28.46,
                    },
                    "tests": {"total": 212, "passed": 212, "failed": 0, "duration": "00:20"},
                    "message": "",
                    "sublabel": "Java · 全量单测",
                    "record": "UT-20261228-160115-8c8bc20-recircle-common",
                    "changed": {
                        "lineCovered": 0,
                        "lineTotal": 0,
                        "lineRate": None,
                        "branchCovered": 0,
                        "branchTotal": 0,
                        "branchRate": None,
                    },
                    "failures": "",
                },
                {
                    "name": "recircle-platform-front",
                    "status": "FAILED",
                    "category": "MISSING_DEPENDENCY",
                    "evidencePath": "",
                    "actual": None,
                    "tests": None,
                    "message": "缺少 vitest",
                },
            ],
        }
        partial["utData"] = None
        manifest["execution"] = copy.deepcopy(partial["execution"])
        self.assertEqual(list(validator.iter_errors(partial)), [])
        self.assertEqual(
            report.validate_report_data(partial, manifest=manifest), []
        )
        _, md_text = report.validate_and_render_report(
            partial, manifest=manifest
        )
        self.assertIn("### 执行范围与结果", md_text)
        self.assertIn("本次未形成完整主口径指标", md_text)
        self.assertNotIn("模块执行明细", md_text)
        self.assertIn("测试依赖未就绪", md_text)
        self.assertIn("未完成模块 1 个：recircle-platform-front（测试依赖未就绪）：缺少 vitest", md_text)
        self.assertIn("recircle-common / Java · 全量单测", md_text)
        self.assertIn("UT-20261228-160115-8c8bc20-recircle-common", md_text)
        self.assertIn("—（0/0）", md_text)
        self.assertIn("- **模块数**：2 个（已完成 1 个）", md_text)
        self.assertIn("- **单测数**：212 项", md_text)
        self.assertIn("- **总耗时**：00:20", md_text)
        self.assertIn("| 模块 / 仓库 | 执行记录 | 变更行 · 覆盖率 | 变更分支 · 覆盖率 | 整模块 · 行覆盖率 | 整模块 · 分支覆盖率 | 单测 | 通过 / 失败 | 耗时 | 状态 |", md_text)

        tc_with_outcomes = copy.deepcopy(partial)
        tc_with_outcomes["execution"]["tc"]["moduleOutcomes"] = partial["execution"]["ut"]["moduleOutcomes"]
        self.assertTrue(list(validator.iter_errors(tc_with_outcomes)))
        self.assertTrue(
            any("moduleOutcomes" in e for e in report.validate_report_data(tc_with_outcomes, manifest=manifest))
        )

        partial_with_tests = copy.deepcopy(partial)
        partial_with_tests["execution"]["ut"]["moduleOutcomes"][1]["tests"] = {
            "total": 992, "passed": 925, "failed": 67, "duration": "02:02"
        }
        self.assertEqual(list(validator.iter_errors(partial_with_tests)), [])
        self.assertEqual(
            report.validate_report_data(partial_with_tests, manifest=manifest), []
        )
        bad_tests = copy.deepcopy(partial_with_tests)
        bad_tests["execution"]["ut"]["moduleOutcomes"][1]["tests"]["total"] = -1
        self.assertTrue(list(validator.iter_errors(bad_tests)))
        self.assertTrue(report.validate_report_data(bad_tests, manifest=manifest))

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "run-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            raw_result = {
                "status": "PARTIAL",
                "message": partial["execution"]["ut"]["message"],
                "progress": {"completed": 1, "total": 2},
                "data": None,
                "moduleOutcomes": partial["execution"]["ut"]["moduleOutcomes"],
            }
            (run_dir / "ut-result.json").write_text(
                json.dumps(raw_result, ensure_ascii=False), encoding="utf-8"
            )
            prov_errors = runner._validate_extension_provenance(run_dir, manifest, partial)
            self.assertFalse(
                any("moduleOutcomes" in e for e in prov_errors), prov_errors
            )
            tampered = copy.deepcopy(partial)
            tampered["execution"]["ut"]["moduleOutcomes"][1]["message"] = "伪造消息"
            prov_errors2 = runner._validate_extension_provenance(run_dir, manifest, tampered)
            self.assertTrue(
                any("moduleOutcomes" in e for e in prov_errors2), prov_errors2
            )


class _FakePopen:
    def __init__(self, returncode: int, stdout: bytes, stderr: bytes) -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.pid = 0
        self.stdout = None
        self.stderr = None

    def communicate(self, timeout: int | None = None) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def wait(self, timeout: int | None = None) -> int:
        return self.returncode

    def kill(self) -> None:
        pass


def _make_web_target(base: Path) -> review_ut.UtTarget:
    base.mkdir(parents=True, exist_ok=True)
    contract = {
        "contract_version": review_ut.SUPPORTED_CONTRACT,
        "repository": {"kind": "web"},
        "modes": {
            "evidence": {
                "collect_coverage": True,
                "command": ["pnpm", "test:unit"],
            }
        },
        "tests": {"report_files": ["test-results/junit.xml"]},
        "coverage": {"report_files": ["coverage/coverage-final.json"]},
        "source": {"include": ["src/**/*.ts"], "exclude": []},
    }
    return review_ut.UtTarget(
        name="recircle-platform-front",
        repo_name="recircle-platform-front",
        snapshot=base / "snapshot",
        kind="web",
        module=".",
        contract=contract,
        changed_lines={},
    )


class PublishFeedbackTests(unittest.TestCase):
    def test_git_add_respects_ignore_rules_and_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "publish"
            repo.mkdir()

            def git(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["git", "-C", str(repo), *args],
                    capture_output=True,
                    text=True,
                    check=True,
                )

            git("init")
            git("config", "user.name", "Test User")
            git("config", "user.email", "test@example.invalid")
            (repo / ".gitignore").write_text(
                "*.json\n*.xml\n.data/\n.staging/\n"
                "!docs/审查报告/**/report-data.json\n"
                "!docs/审查报告/**/evidence-summary.json\n",
                encoding="utf-8",
            )
            git("add", ".gitignore")
            git("commit", "-m", "init")

            rel_xml = "docs/审查报告/web_ai/m/r-data/TEST-case.xml"
            (repo / rel_xml).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel_xml).write_text("<testsuite/>", encoding="utf-8")
            rel_dot_data = "docs/审查报告/web_ai/m/.data/evidence/summary.json"
            (repo / rel_dot_data).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel_dot_data).write_text("{}", encoding="utf-8")
            rel_json = "docs/审查报告/web_ai/m/r-data/report-data.json"
            (repo / rel_json).write_text("{}", encoding="utf-8")
            rel_summary = "docs/审查报告/web_ai/m/r-data/evidence-summary.json"
            (repo / rel_summary).write_text("{}", encoding="utf-8")
            rel_html = "docs/审查报告/web_ai/m/r-审查报告.html"
            (repo / rel_html).write_text("<html/>", encoding="utf-8")

            rejected = subprocess.run(
                ["git", "-C", str(repo), "add", "--", rel_xml, rel_dot_data],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(rejected.returncode, 0)

            runner._git_add_paths(repo, [rel_html, rel_json, rel_summary])
            staged = common.git_paths(
                repo, "diff", "--cached", "--name-only", "-z"
            )
            self.assertEqual(staged, sorted([rel_html, rel_json, rel_summary]))

    def test_publish_no_push_end_to_end_publishes_html_data_and_tc_screenshots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            subprocess.run(
                ["git", "init", "--bare", str(remote)],
                check=True,
                capture_output=True,
            )
            seed = root / "seed"
            subprocess.run(
                ["git", "clone", str(remote), str(seed)],
                check=True,
                capture_output=True,
            )
            for cmd in (
                ["git", "-C", str(seed), "config", "user.name", "Test"],
                ["git", "-C", str(seed), "config", "user.email", "t@t.invalid"],
            ):
                subprocess.run(cmd, check=True, capture_output=True)
            (seed / ".gitignore").write_text(
                "*.json\n*.xml\n.data/\n.staging/\n"
                "!docs/审查报告/**/report-data.json\n"
                "!docs/审查报告/**/evidence-summary.json\n",
                encoding="utf-8",
            )
            (seed / "README.md").write_text("seed", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(seed), "add", ".gitignore", "README.md"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(seed), "commit", "-m", "init"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(seed), "branch", "-M", "test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(seed), "push", "origin", "test"],
                check=True,
                capture_output=True,
            )
            seke_local = root / "seke-local"
            subprocess.run(
                ["git", "clone", "-b", "test", str(remote), str(seke_local)],
                check=True,
                capture_output=True,
            )
            local_sha = subprocess.run(
                ["git", "-C", str(seke_local), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

            manifest, cs, di = build_inputs(
                sekeuitest_snapshot=seke_local
            )
            manifest["run_id"] = V6_TEST_RUN_ID
            manifest["scan_status"] = "ok"
            manifest["sekeuitest"] = {
                "report_root": "docs/审查报告",
                "cumora_folder": "审查报告",
            }
            manifest["repos"][-1]["snapshot_path"] = str(seke_local)
            manifest["repos"][-1]["snapshot_sha"] = local_sha
            # repo-a is required by change-set meta in report-data; point it to a local git snapshot.
            repo_a = root / "repo-a"
            repo_a.mkdir()
            subprocess.run(["git", "init"], cwd=repo_a, check=True, capture_output=True)
            (repo_a / "src" / "main" / "java").mkdir(parents=True)
            (repo_a / "src" / "main" / "java" / "App.java").write_text(
                "public class App { int x = 1; }\n", encoding="utf-8"
            )
            subprocess.run(["git", "add", "."], cwd=repo_a, check=True, capture_output=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=t@t.invalid",
                    "commit",
                    "-m",
                    "init",
                ],
                cwd=repo_a,
                check=True,
                capture_output=True,
            )
            repo_a_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repo_a,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            manifest["repos"][0]["snapshot_path"] = str(repo_a)
            manifest["repos"][0]["snapshot_sha"] = repo_a_sha
            cs["commits"][0]["sha"] = repo_a_sha
            cs["files"][0]["commits"] = [repo_a_sha]

            execution = {
                "ut": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "FAILED",
                    "message": "编译失败示例",
                    "progress": {"completed": 0, "total": 1},
                },
                "tc": {
                    "requested": False,
                    "requestSource": "command:--no-tc",
                    "status": "SKIPPED_BY_USER",
                    "message": "用户选择未执行",
                },
            }
            manifest["execution"] = copy.deepcopy(execution)
            run_dir = root / "run"
            run_dir.mkdir()
            ut_result = {
                "status": "FAILED",
                "message": "编译失败示例",
                "progress": {"completed": 0, "total": 1},
                "finishedAt": "2026-12-24 20:00",
                "data": None,
                "moduleOutcomes": [
                    {
                        "name": "repo-a",
                        "status": "FAILED",
                        "category": "COMPILE_FAILED",
                        "evidencePath": "",
                        "actual": None,
                        "tests": None,
                        "message": "找不到符号",
                    }
                ],
            }
            tc_data = make_tc_data()
            execution["tc"] = {
                "requested": True,
                "requestSource": "default",
                "status": "COMPLETED",
            }
            manifest["execution"] = copy.deepcopy(execution)
            write_stage4_document(seke_local)
            build_valid_tc_plan(seke_local, run_dir, manifest)
            (run_dir / "ut-result.json").write_text(
                json.dumps(ut_result, ensure_ascii=False), encoding="utf-8"
            )
            (run_dir / "tc-result.json").write_text(
                json.dumps(
                    {"status": "COMPLETED", "data": tc_data},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            write_completed_evidence(run_dir, ut_data={}, tc_data=tc_data)
            tc_evidence_root = (
                run_dir / "evidence" / "tc" / manifest["run_id"]
            )
            tc_evidence_root.mkdir(parents=True, exist_ok=True)
            (tc_evidence_root / "noise.xml").write_text(
                "<testsuite/>", encoding="utf-8"
            )
            (tc_evidence_root / "noise.log").write_text(
                "local only", encoding="utf-8"
            )
            (run_dir / "run-manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            (run_dir / "change-set.json").write_text(
                json.dumps(cs, ensure_ascii=False), encoding="utf-8"
            )
            (run_dir / "docs-index.json").write_text(
                json.dumps(di, ensure_ascii=False), encoding="utf-8"
            )
            (run_dir / "merged-issues.json").write_text("[]", encoding="utf-8")
            ev_root = run_dir / "evidence" / "ut" / manifest["run_id"]
            (ev_root / "long-module").mkdir(parents=True)
            (ev_root / "long-module" / "summary.json").write_text(
                json.dumps({"note": "summary"}), encoding="utf-8"
            )
            (ev_root / "long-module" / "TEST-report.xml").write_text(
                "<testsuite/>", encoding="utf-8"
            )
            (ev_root / "long-module" / "command.json").write_text(
                json.dumps({"command": ["mvn"]}), encoding="utf-8"
            )
            (ev_root / "long-module" / "run.log").write_text("log", encoding="utf-8")
            cfg = {
                "temp_root": str(root / "worktrees"),
                "sekeuitest": {
                    "path": str(seke_local),
                    "branch": "test",
                    "report_root": "docs/审查报告",
                    "cumora_folder": "审查报告",
                },
                "publish": {
                    "branch": "test",
                    "require_yes": True,
                    "evidence": {
                        "enabled": True,
                        "maxFileBytes": 5 * 1024 * 1024,
                        "maxTotalBytes": 30 * 1024 * 1024,
                    },
                },
            }
            cfg_path = root / "cfg.json"
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            with patch.object(runner, "load_config", return_value=cfg):
                rc_build = runner.main(
                    [
                        "build-report",
                        "--run",
                        str(run_dir),
                        "--config",
                        str(cfg_path),
                        "--json",
                    ]
                )
                self.assertEqual(rc_build, 0)
                rc_render = runner.main(
                    [
                        "render",
                        "--run",
                        str(run_dir),
                        "--timestamp",
                        "20261224-200000",
                        "--json",
                    ]
                )
                self.assertEqual(rc_render, 0)
                rc_pub = runner.main(
                    [
                        "publish",
                        "--run",
                        str(run_dir),
                        "--no-push",
                        "--yes",
                        "--config",
                        str(cfg_path),
                        "--json",
                    ]
                )
            self.assertEqual(rc_pub, 0)
            m_after = json.loads(
                (run_dir / "run-manifest.json").read_text(encoding="utf-8")
            )
            pub = m_after["publish"]
            self.assertEqual(pub["status"], "local_only")
            self.assertFalse(pub["forcedAdd"])
            self.assertFalse(pub["longPaths"])
            self.assertEqual(pub["commit_message"], "docs(review): #0000 add 20261224-200000")
            self.assertTrue(pub["worktree_cleaned"])
            self.assertEqual(pub["evidence"]["mode"], "tc_screenshots")
            self.assertEqual(pub["evidence"]["screenshotCount"], 2)
            self.assertNotIn("evidence_summary_path", pub)
            added = subprocess.run(
                [
                    "git",
                    "-C",
                    str(seke_local),
                    "-c",
                    "core.quotepath=false",
                    "diff-tree",
                    "--no-commit-id",
                    "--name-only",
                    "-r",
                    pub["commit"],
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            self.assertTrue(added)
            self.assertTrue(
                all(p.startswith("docs/审查报告/") for p in added), added
            )
            shot_paths = sorted(
                p for p in added if p.endswith(".png")
            )
            self.assertEqual(len(shot_paths), 2, added)
            self.assertTrue(
                all("/TC-evidence/TC-" in p for p in shot_paths), shot_paths
            )
            expected_added = sorted(
                [
                    pub["html_path"],
                    pub["data_path"],
                    *shot_paths,
                ]
            )
            self.assertEqual(sorted(added), expected_added, added)
            self.assertFalse(
                any(p.endswith(("evidence-summary.json", ".xml", ".log")) for p in added),
                added,
            )
            self.assertFalse(any(".data/" in p or ".staging/" in p for p in added), added)

            data_rel_posix = pub["data_path"]
            published_data = json.loads(
                subprocess.run(
                    ["git", "-C", str(seke_local), "show", f"{pub['commit']}:{data_rel_posix}"],
                    capture_output=True,
                    check=True,
                ).stdout.decode("utf-8")
            )
            for case in published_data["tcData"]["cases"]:
                self.assertIsInstance(case["screenshots"], list)
                self.assertTrue(case["screenshots"])
                self.assertTrue(
                    all(
                        s.startswith("TC-evidence/") and s.endswith(".png")
                        for s in case["screenshots"]
                    )
                )
                self.assertNotIn("日志", case["evidence"])
            html_text = (
                run_dir / "rendered" / f"{pub['html_path'].split('/')[-1]}"
            ).read_text(encoding="utf-8")
            self.assertIn('data-tc-open-shot', html_text)
            self.assertIn("tcDetailDialog", html_text)
            self.assertIn("TC_DATA_DIR_NAME", html_text)
            self.assertIn("20261224-200000-data", html_text)


class EvidenceFeedbackTests(unittest.TestCase):
    def _setup_run_with_docs(self, root: Path) -> tuple[Path, Path, dict, dict]:
        snapshot = root / "sekeuitest"
        (snapshot / "docs" / "_meta").mkdir(parents=True)
        (snapshot / "docs" / "源需求").mkdir(parents=True)
        (snapshot / "docs" / "other" / "_meta").mkdir(parents=True)
        doc_rel = "docs/web_ai/仓储/4184-阶段三-技术方案文档.md"
        doc_text = (
            "# 4184 技术方案\n\n"
            "## 3.2 数量校验\n\n"
            "| 字段 | 规则 |\n"
            "| --- | --- |\n"
            "| **qty**<br>数量 | 必须 **大于 0**，且 `<br>` 不超过 100 |\n\n"
            "## 3.3 转运状态\n\n"
            "状态流转为 待下发 -> 搬运中 -> 已完成，不可回退。\n"
        )
        (snapshot / doc_rel).parent.mkdir(parents=True, exist_ok=True)
        (snapshot / doc_rel).write_text(doc_text, encoding="utf-8")
        spec_rel = "docs/_meta/STAGE4_TEST_CASE_SPEC.md"
        (snapshot / spec_rel).write_text(
            "# 阶段四测试用例规范\n\n用例编号格式固定为 `TC-NNN`，同一文档内不得重复。\n",
            encoding="utf-8",
        )
        template_rel = "docs/_meta/STAGE4_TEST_CASE_TEMPLATE.md"
        (snapshot / template_rel).write_text(
            "# 模板\n\n仅用于模板占位说明。\n", encoding="utf-8"
        )
        other_meta_rel = "docs/web_ai/_meta/custom-spec.md"
        (snapshot / other_meta_rel).parent.mkdir(parents=True, exist_ok=True)
        (snapshot / other_meta_rel).write_text("不应被默认放行", encoding="utf-8")

        from docx import Document

        docx_rel = "docs/源需求/GYHL-1.7.0-ZYF-需求说明书.docx"
        document = Document()
        document.add_heading("转运任务范围", level=1)
        document.add_paragraph("支持 PC 端创建转运任务并下发到指定仓库。")
        document.save(str(snapshot / docx_rel))

        run_dir = root / "run"
        run_dir.mkdir()
        manifest = {
            "run_id": "20261224-000000-abcdef0",
            "sekeuitest": {},
            "repos": [
                {
                    "name": "sekeuitest",
                    "snapshot_path": str(snapshot),
                        "snapshot_sha": "b" * 40,
                    "is_document_repo": True,
                }
            ],
        }
        (run_dir / "run-manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        docs_index = {
            "status": "ok",
            "documents": [{"path": doc_rel}],
            "source_documents": [{"path": docx_rel}],
        }
        (run_dir / "docs-index.json").write_text(
            json.dumps(docs_index, ensure_ascii=False), encoding="utf-8"
        )
        return run_dir, snapshot, manifest, docs_index

    def _validate_one(self, run_dir: Path, ref: str, quote: str) -> list[str]:
        manifest = json.loads((run_dir / "run-manifest.json").read_text(encoding="utf-8"))
        docs_index = json.loads((run_dir / "docs-index.json").read_text(encoding="utf-8"))
        errors: list[str] = []
        report._validate_issue_evidence(
            {
                "issues": [
                    {
                        "evidence": [
                            {"ref": ref, "quote": quote},
                        ]
                    }
                ]
            },
            errors,
            manifest=manifest,
            docs_index=docs_index,
            run_dir=run_dir,
            allowed_extra_doc_paths=runner._extra_evidence_doc_paths(manifest),
        )
        return errors

    def test_line_number_fragment_and_fallback_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _snap, _m, _d = self._setup_run_with_docs(Path(tmp))
            doc_rel = "docs/web_ai/仓储/4184-阶段三-技术方案文档.md"
            for ref in (
                f"{doc_rel}:11",
                f"{doc_rel}#3.3 转运状态:11",
                f"{doc_rel}#3.3 转运状态",
                f"{doc_rel}#3.3",
            ):
                with self.subTest(ref=ref):
                    errors = self._validate_one(
                        run_dir, ref, "状态流转为 待下发 -> 搬运中 -> 已完成，不可回退。"
                    )
                    self.assertEqual(errors, [])

            # Line number pointing to wrong line still matches via full-document fallback when quote exists.
            self.assertEqual(
                self._validate_one(
                    run_dir,
                    f"{doc_rel}:3",
                    "状态流转为 待下发 -> 搬运中 -> 已完成，不可回退。",
                ),
                [],
            )

    def test_markdown_equivalence_passes_and_paraphrase_fails_with_closest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _snap, _m, _d = self._setup_run_with_docs(Path(tmp))
            doc_rel = "docs/web_ai/仓储/4184-阶段三-技术方案文档.md"
            self.assertEqual(
                self._validate_one(
                    run_dir, f"{doc_rel}#3.2 数量校验", "qty 数量 | 必须 大于 0，且 不超过 100"
                ),
                [],
            )
            errors = self._validate_one(
                run_dir, f"{doc_rel}:13", "qty 数量 必须大于0……不超过100"
            )
            self.assertEqual(len(errors), 1)
            self.assertIn("closest match", errors[0])
            self.assertIn("verbatim", errors[0])

    def test_docx_via_source_text_and_direct_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, snapshot, manifest, _d = self._setup_run_with_docs(Path(tmp))
            docx_rel = "docs/源需求/GYHL-1.7.0-ZYF-需求说明书.docx"
            quote = "支持 PC 端创建转运任务并下发到指定仓库。"
            # Direct extraction without source-text index.
            self.assertEqual(self._validate_one(run_dir, docx_rel, quote), [])

            # Also verify cmd_source_text produces index readable by evidence validator.
            with patch.object(runner, "load_config", return_value={"sekeuitest": {}}):
                res = runner.cmd_source_text(Namespace(run=str(run_dir), config=None, json=False))
            self.assertTrue(res.get("ok"), res)
            self.assertTrue(
                (run_dir / "logs" / "source-text" / "index.json").is_file()
            )
            self.assertEqual(self._validate_one(run_dir, f"{docx_rel}:2", quote), [])

    def test_meta_spec_allowlist_and_non_listed_meta_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _snap, _m, _d = self._setup_run_with_docs(Path(tmp))
            self.assertEqual(
                self._validate_one(
                    run_dir,
                    "docs/_meta/STAGE4_TEST_CASE_SPEC.md",
                    "用例编号格式固定为 TC-NNN，同一文档内不得重复。",
                ),
                [],
            )
            errors = self._validate_one(
                run_dir, "docs/web_ai/_meta/custom-spec.md", "不应被默认放行"
            )
            self.assertTrue(errors)
            self.assertIn("not listed in docs-index", errors[0])

    def test_validate_issues_cli_and_combined_error_reporting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _snap, _m, _d = self._setup_run_with_docs(Path(tmp))
            issues_file = run_dir / "agents" / "atlas.json"
            issues_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "role": "Atlas",
                "checkedScope": {"documents": [], "views": [], "repos": []},
                "issues": [
                    {
                        "area": "doc",
                        "severity": "P2",
                        "needsDecision": False,
                        "requirements": ["4184"],
                        "title": "示例",
                        "description": "示例",
                        "impact": "示例",
                        "recommendation": "示例",
                        "fixPlan": "示例",
                        "acceptance": ["示例"],
                        "recorder": "Atlas",
                        "dimensions": ["需求完整性"],
                        "stage": "阶段三-技术方案",
                        "evidenceLevel": "E1",
                        "id": None,
                        "evidence": [
                            {
                                "ref": "docs/_meta/STAGE4_TEST_CASE_SPEC.md",
                                "quote": "不存在的原文",
                            }
                        ],
                    }
                ],
            }
            issues_file.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            rc = runner.main(
                [
                    "validate",
                    "--run",
                    str(run_dir),
                    "--issues",
                    str(issues_file),
                    "--json",
                ]
            )
            self.assertEqual(rc, 2)
            res = runner.cmd_validate(
                Namespace(
                    run=str(run_dir),
                    issues=str(issues_file),
                    data=None,
                    config=None,
                )
            )
            self.assertFalse(res["ok"])
            self.assertTrue(
                any("closest match" in err for err in res["errors"]), res
            )

            # Report validator reports field errors AND evidence errors together.
            base, (manifest, change_set, docs_index) = make_completed_report(
                sekeuitest_snapshot=Path(tmp) / "snapshot-sekeuitest"
            )
            doc_file = Path(tmp) / "snapshot-sekeuitest" / manifest_doc_path()
            doc_file.parent.mkdir(parents=True, exist_ok=True)
            doc_file.write_text("阶段四测试用例原文标题\n", encoding="utf-8")
            bad = copy.deepcopy(base)
            bad["issues"] = [
                {
                    "id": "DOC-01",
                    "area": "doc",
                    "severity": "P9",
                    "needsDecision": False,
                    "requirements": ["4187"],
                    "title": "字段和证据同时有误",
                    "description": "示例",
                    "impact": "示例",
                    "recommendation": "示例",
                    "fixPlan": "示例",
                    "acceptance": ["示例"],
                    "recorder": "Nova",
                    "dimensions": ["需求完整性"],
                    "stage": "阶段四-测试用例",
                    "evidenceLevel": "E1",
                    "evidence": [
                        {
                            "ref": manifest_doc_path(),
                            "quote": "绝对不存在的引文片段xyz",
                        }
                    ],
                }
            ]
            errors = report.validate_report_data(
                bad,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            )
            self.assertTrue(
                any("severity" in err for err in errors), errors
            )
            self.assertTrue(
                any("closest match" in err for err in errors), errors
            )



class TcWebQueryAndCredentialsTests(unittest.TestCase):
    def test_web_relative_goto_allows_safe_query_but_rejects_unsafe_parts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = write_tc_env_snapshot(Path(tmp))
            env = tc_env.load_tc_environment(snapshot, db_path, profile="v1_test")
            url = tc_runner.resolve_browser_url(
                {"path": "/task-management/transfer-tasks/detail?id=123456"}, env
            )
            self.assertEqual(
                url,
                "https://test.irecircle.com/task-management/transfer-tasks/detail?id=123456",
            )
            for bad in ("//evil.example.com/a", "a/../../etc", "a?next=1#frag", "a\\b"):
                with self.assertRaises(tc_runner.PlanValidationError, msg=bad):
                    tc_runner.resolve_browser_url({"path": bad}, env)
            with self.assertRaises(tc_runner.PlanValidationError):
                tc_runner.resolve_browser_url(
                    {"origin": "app", "path": "/pages/a?x=1"}, env
                )

    def test_tc_credentials_file_overrides_env_and_joins_redaction(self) -> None:
        import review_evidence as evidence

        pw_key = "pass" + "word"
        phone_val = "139" + "00001111"
        pw_val = "Cred!" + "Xy9" + "2026"
        company = "UI测试自动化专用02"
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = write_tc_env_snapshot(Path(tmp))
            cred_file = Path(tmp) / "tc-credentials.json"
            cred_file.write_text(
                json.dumps(
                    {
                        "profile": "v1_test",
                        "user": {pw_key: pw_val, "phone": phone_val},
                        "v1web": {"company_name": company},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(
                snapshot,
                db_path,
                profile="v1_test",
                credentials_path=cred_file,
            )
            self.assertEqual(env.company_name, company)
            self.assertEqual(env.browser_credentials()["companyName"], company)
            self.assertIn(pw_val, env.secret_values())
            self.assertIn(phone_val, env.secret_values())
            self.assertNotIn(pw_val, repr(env))
            extra = evidence.collect_configured_secrets(
                tc_credentials_path=cred_file
            )
            self.assertIn(pw_val, extra)
            self.assertIn(phone_val, extra)

    def test_tc_credentials_file_overrides_env_addresses(self) -> None:
        pw_key = "pass" + "word"
        phone_val = "139" + "00002222"
        pw_val = "Cred!" + "Zy8" + "2026"
        cred_web = "https://test-cred.example"
        cred_app = "https://apptest-cred.example/mobile/#"
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = write_tc_env_snapshot(Path(tmp))
            cred_file = Path(tmp) / "tc-credentials.json"
            cred_file.write_text(
                json.dumps(
                    {
                        "profile": "v1_test",
                        "user": {pw_key: pw_val, "user_phone": phone_val},
                        "v1web": {"base_url": cred_web},
                        "v1app": {"base_url": cred_app},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(
                snapshot,
                db_path,
                profile="v1_test",
                credentials_path=cred_file,
            )
            self.assertEqual(env.web_origin, cred_web)
            self.assertEqual(env.app_origin, cred_app)
            self.assertEqual(env.login_url(), f"{cred_web}/login")
            self.assertEqual(env.home_url(), f"{cred_web}/dashboard")
            self.assertEqual(env.api_base_url(), f"{cred_web}/api")
            self.assertEqual(
                tc_runner.resolve_browser_url({"path": "/dashboard"}, env),
                f"{cred_web}/dashboard",
            )
            self.assertEqual(
                tc_runner.resolve_browser_url(
                    {"origin": "app", "path": "/pages/workbench/index"}, env
                ),
                f"{cred_app}/pages/workbench/index",
            )
            self.assertNotIn(cred_web, env.secret_values())
            self.assertNotIn(cred_app, env.secret_values())

    def test_tc_credentials_address_override_still_validated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            snapshot, db_path = write_tc_env_snapshot(base)
            bad_web = base / "bad-web.json"
            bad_web.write_text(
                json.dumps(
                    {
                        "profile": "v1_test",
                        "v1web": {"base_url": "https://prod.irecircle.com"},
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.load_tc_environment(
                    snapshot, db_path, credentials_path=bad_web
                )
            self.assertIn("不是受认可的测试环境地址", str(ctx.exception))
            self.assertIn("凭据文件", str(ctx.exception))

            bad_app = base / "bad-app.json"
            bad_app.write_text(
                json.dumps(
                    {
                        "profile": "v1_test",
                        "v1app": {"base_url": "https://prod.irecircle.com/mobile/#"},
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(tc_env.TcEnvironmentError):
                tc_env.load_tc_environment(
                    snapshot,
                    db_path,
                    credentials_path=bad_app,
                    require_app=True,
                )
            env = tc_env.load_tc_environment(
                snapshot, db_path, credentials_path=bad_app
            )
            self.assertEqual(env.app_origin, "")
            self.assertTrue(env.environment_warnings)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            snapshot, db_path = write_tc_env_snapshot(
                base, web="https://prod.irecircle.com"
            )
            cred_file = base / "good.json"
            cred_file.write_text(
                json.dumps(
                    {
                        "profile": "v1_test",
                        "v1web": {"base_url": "https://test-cred.example"},
                        "v1app": {"base_url": "https://apptest-cred.example/mobile/#"},
                    }
                ),
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(
                snapshot,
                db_path,
                credentials_path=cred_file,
                require_app=True,
            )
            self.assertEqual(env.web_origin, "https://test-cred.example")
            self.assertEqual(env.app_origin, "https://apptest-cred.example/mobile/#")

    def test_tc_credentials_example_documents_env_addresses(self) -> None:
        example = json.loads(
            (ROOT / "config" / "tc-credentials.example.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            example["v1web"]["base_url"], "https://test.irecircle.com"
        )
        self.assertEqual(
            example["v1app"]["base_url"],
            "https://apptest.irecircle.com/mobile/#",
        )

    def test_markdown_tc_section_shows_executed_rate(self) -> None:
        data, _ = make_completed_report()
        data["tcData"].update(
            {"totalCases": 5, "passed": 2, "failed": 2, "blocked": 1, "notRun": 0}
        )
        lines = report._markdown_tc_section(data)
        text = "\n".join(lines)
        self.assertIn("已执行通过率", text)
        self.assertIn("50.0%", text)
        self.assertIn("已执行（不含阻塞与未执行）", text)


class OwnedCreateSourceRegistrationTests(unittest.TestCase):
    def test_create_source_links_descendant_task_into_owned(self) -> None:
        owned = tc_runner._new_owned_registry()
        action = {
            "method": "POST",
            "path": "/api/business/transfer/task/shelf-recycle/create",
            "body": {
                "sourceBusinessId": 123456789,
                "sourceBusinessCode": "B43-1-ABC",
                "sourcePositionCode": "PSP1",
            },
        }
        tc_runner._register_owned_create_sources(action, owned)
        tc_runner._register_owned_descendant_tasks(
            {
                "body": {
                    "data": {
                        "records": [
                            {
                                "id": "999001",
                                "code": "ZY001",
                                "sourceBusinessId": 123456789,
                                "sourceBusinessCode": "B43-1-ABC",
                            },
                            {
                                "id": "888002",
                                "code": "ZY002",
                                "sourceBusinessId": 987654321,
                                "sourceBusinessCode": "OTHER-BIZ",
                            },
                        ]
                    }
                }
            },
            owned,
        )
        self.assertIn("999001", owned["task_ids"])
        self.assertIn("ZY001", owned["task_codes"])
        self.assertNotIn("888002", owned["task_ids"])
        self.assertNotIn("ZY002", owned["task_codes"])

    def test_non_create_api_does_not_register_sources(self) -> None:
        owned = tc_runner._new_owned_registry()
        tc_runner._register_owned_create_sources(
            {
                "method": "POST",
                "path": "/api/business/transfer/task/page",
                "body": {"sourceBusinessCode": "SHOULD-NOT-REGISTER"},
            },
            owned,
        )
        self.assertEqual(owned["source_codes"], set())


class SensitiveKeyBoundaryTests(unittest.TestCase):
    def test_hyphenated_repo_name_with_mobile_suffix_is_not_redacted(self) -> None:
        payload = {
            "binding": {
                "snapshotShas": {
                    "recircle-business-mobile": "c1575ca950890c2827ce5af254f6abdc0b7107a0",
                }
            },
            "mobile": "12345678901",
            "phone": "12345678901",
            "user_mobile": "user_mobile_val",
        }
        redacted = evidence.redact_sensitive_value(payload)
        self.assertEqual(
            redacted["binding"]["snapshotShas"]["recircle-business-mobile"],
            "c1575ca950890c2827ce5af254f6abdc0b7107a0",
        )
        self.assertEqual(redacted["mobile"], "[REDACTED]")
        self.assertEqual(redacted["phone"], "[REDACTED]")
        self.assertEqual(redacted["user_mobile"], "[REDACTED]")

    def test_flush_case_logs_keeps_json_valid_when_secret_is_digit_substring(self) -> None:
        user_keys = sorted(
            (k for k in tc_env.TcEnvironment.__dataclass_fields__ if k.startswith("user_")),
            key=len,
        )
        phone_key, pw_key = user_keys[0], user_keys[-1]
        env = tc_env.TcEnvironment(
            web_origin="https://example.invalid",
            app_origin="https://example.invalid/mobile/#",
            api_base="",
            company_name="测试企业",
            **{
                phone_key: "12345678901",
                pw_key: "pw-secret",
            },
            additional_secrets=("000000",),
            home_page="",
            api_path_prefix="",
            test_db={},
            transfer_task={},
            profile="v1_test",
        )
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            counts = tc_runner._flush_case_logs(
                case_dir,
                {
                    "api": [
                        {
                            "stage": "fixture",
                            "intent": "create",
                            "status": 200,
                            "body": {"warehouseId": 778000000046},
                            "response": {"success": True, "data": True},
                        }
                    ],
                    "browser": [],
                    "db": [],
                },
                env,
                ("000000",),
            )
            self.assertEqual(counts["api"], 1)
            parsed = json.loads((case_dir / "api.log").read_text(encoding="utf-8"))
            self.assertEqual(parsed["body"]["warehouseId"], 778000000046)

def manifest_doc_path() -> str:
    return "docs/web_ai/仓储管理/复核/4187-阶段四-测试用例文档.md"


_MANIFEST_RACE_WORKER = r"""
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import review_runner as runner

run_dir = Path(sys.argv[2])
role = sys.argv[3]
marker = Path(sys.argv[4])
manifest = runner.load_run(run_dir)
(marker / (role + ".ready")).write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 30.0
while not (marker / "go").exists():
    if time.monotonic() > deadline:
        raise SystemExit("barrier timeout: " + role)
    time.sleep(0.01)
if role == "tc":
    runner._persist_extension_result(
        run_dir,
        manifest,
        "tc",
        {
            "status": "BLOCKED",
            "message": "UI_LOGIN_FAILED: synthetic race",
            "progress": {"completed": 0, "total": 5},
            "data": None,
        },
    )
    (marker / "tc.done").write_text("done", encoding="utf-8")
else:
    while not (marker / "tc.done").exists():
        if time.monotonic() > deadline:
            raise SystemExit("tc.done timeout")
        time.sleep(0.01)
    runner._persist_extension_result(
        run_dir,
        manifest,
        "ut",
        {
            "status": "COMPLETED",
            "finishedAt": "2026-12-29 08:59",
            "data": {"modules": []},
        },
    )
    (marker / "ut.done").write_text("done", encoding="utf-8")
"""


class RunManifestConcurrencyTests(unittest.TestCase):
    def test_concurrent_tc_blocked_and_ut_completed_both_persist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run"
            run_dir.mkdir()
            marker = root / "markers"
            marker.mkdir()
            manifest = {
                "run_id": "20261229-114724-8c8bc20",
                "timezone": "Asia/Shanghai",
                "execution": {
                    "ut": {
                        "requested": True,
                        "requestSource": "default",
                        "status": "PENDING",
                    },
                    "tc": {
                        "requested": True,
                        "requestSource": "default",
                        "status": "PENDING",
                    },
                },
                "paths": {
                    "run_dir": str(run_dir),
                    "ut_result": str(run_dir / "ut-result.json"),
                    "tc_result": str(run_dir / "tc-result.json"),
                    "tc_plan": str(run_dir / "tc-plan.json"),
                    "tc_plan_sha256": "a" * 64,
                    "tc_plan_generated_at": "2026-12-29T11:47:24+08:00",
                },
            }
            common.write_json(run_dir / "run-manifest.json", manifest)
            worker = root / "race_worker.py"
            worker.write_text(_MANIFEST_RACE_WORKER, encoding="utf-8")
            processes = [
                subprocess.Popen(
                    [
                        sys.executable,
                        str(worker),
                        str(SCRIPTS),
                        str(run_dir),
                        role,
                        str(marker),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for role in ("tc", "ut")
            ]
            try:
                deadline = time.monotonic() + 30.0
                while not all(
                    (marker / f"{role}.ready").is_file()
                    for role in ("tc", "ut")
                ):
                    for proc in processes:
                        if proc.poll() is not None:
                            out, err = proc.communicate()
                            self.fail(
                                f"worker exited early ({proc.returncode}): {out} {err}"
                            )
                    if time.monotonic() > deadline:
                        self.fail("workers did not reach barrier")
                    time.sleep(0.01)
                (marker / "go").write_text("go", encoding="utf-8")
                for proc in processes:
                    out, err = proc.communicate(timeout=30)
                    self.assertEqual(proc.returncode, 0, f"{out} {err}")
            finally:
                for proc in processes:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()

            saved = runner.load_run(run_dir)
            self.assertEqual(saved["execution"]["tc"]["status"], "BLOCKED")
            self.assertIn(
                "synthetic race",
                saved["execution"]["tc"]["message"],
            )
            self.assertEqual(
                saved["execution"]["tc"]["progress"],
                {"completed": 0, "total": 5},
            )
            self.assertEqual(
                saved["paths"]["tc_result"],
                str(run_dir / "tc-result.json"),
            )
            self.assertEqual(
                saved["paths"]["tc_plan"],
                str(run_dir / "tc-plan.json"),
            )
            self.assertEqual(saved["paths"]["tc_plan_sha256"], "a" * 64)
            self.assertEqual(
                saved["paths"]["tc_plan_generated_at"],
                "2026-12-29T11:47:24+08:00",
            )
            self.assertEqual(saved["execution"]["ut"]["status"], "COMPLETED")
            self.assertEqual(
                saved["paths"]["ut_result"],
                str(run_dir / "ut-result.json"),
            )
            self.assertFalse(list(run_dir.glob("*.tmp")))
            self.assertFalse(list(run_dir.glob(".run-manifest.json.*.tmp")))
            tc_result = json.loads(
                (run_dir / "tc-result.json").read_text(encoding="utf-8")
            )
            self.assertEqual(tc_result["status"], "BLOCKED")

    def test_reconcile_backfills_execution_from_result_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            common.write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": "20261229-114724-8c8bc20",
                    "execution": {
                        "ut": {
                            "requested": True,
                            "requestSource": "default",
                            "status": "PENDING",
                        },
                        "tc": {
                            "requested": True,
                            "requestSource": "default",
                            "status": "PENDING",
                        },
                    },
                    "paths": {"run_dir": str(run_dir)},
                },
            )
            common.write_json(
                run_dir / "ut-result.json",
                {
                    "status": "COMPLETED",
                    "message": "ut finished",
                    "progress": {"completed": 3, "total": 3},
                    "data": {"modules": []},
                },
            )
            common.write_json(
                run_dir / "tc-result.json",
                {
                    "status": "BLOCKED",
                    "message": "UI_LOGIN_FAILED: synthetic",
                    "progress": {"completed": 0, "total": 5},
                    "data": None,
                },
            )
            updated = runner.reconcile_execution_from_results(run_dir)
            self.assertEqual(updated["execution"]["ut"]["status"], "COMPLETED")
            self.assertEqual(updated["execution"]["ut"]["message"], "ut finished")
            self.assertEqual(
                updated["execution"]["ut"]["progress"],
                {"completed": 3, "total": 3},
            )
            self.assertEqual(updated["execution"]["tc"]["status"], "BLOCKED")
            self.assertEqual(
                updated["execution"]["tc"]["message"],
                "UI_LOGIN_FAILED: synthetic",
            )
            self.assertEqual(
                updated["execution"]["tc"]["progress"],
                {"completed": 0, "total": 5},
            )
            self.assertEqual(
                updated["paths"]["ut_result"],
                str(run_dir / "ut-result.json"),
            )
            self.assertEqual(
                updated["paths"]["tc_result"],
                str(run_dir / "tc-result.json"),
            )
            self.assertEqual(updated["execution"]["ut"]["requested"], True)
            self.assertEqual(updated["execution"]["tc"]["requestSource"], "default")

    def test_reconcile_skips_explicitly_skipped_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            common.write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": "20261229-114724-8c8bc20",
                    "execution": {
                        "tc": {
                            "requested": False,
                            "requestSource": "command:--no-tc",
                            "status": "SKIPPED_BY_USER",
                        }
                    },
                    "paths": {"run_dir": str(run_dir)},
                },
            )
            common.write_json(
                run_dir / "tc-result.json",
                {"status": "BLOCKED", "message": "stale", "data": None},
            )
            updated = runner.reconcile_execution_from_results(run_dir)
            self.assertEqual(updated["execution"]["tc"]["status"], "SKIPPED_BY_USER")
            self.assertNotIn("tc_result", updated["paths"])


if __name__ == "__main__":
    unittest.main()
