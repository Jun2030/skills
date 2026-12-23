from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_api_caps as api_caps  # noqa: E402
import review_tc_env as tc_env  # noqa: E402


def write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_environment(root: Path) -> tc_env.TcEnvironment:
    snapshot = root / "sekeuitest"
    write_text(
        snapshot / "config" / "v1_test.yml",
        "\n".join(
            [
                "v1web:",
                '  base_url: "https://test.recircle.example"',
                '  company_name: "测试公司"',
                "user:",
                '  user_phone: "13800000000"',
                '  password: "synthetic-secret-value"',
                "",
            ]
        ),
    )
    db_path = root / "test-db.json"
    db_path.write_text(
        json.dumps(
            {
                "environment": "test",
                "driver": "mysql",
                "readOnlyByDefault": True,
                "host": "127.0.0.1",
                "port": 3306,
                "user": "readonly",
                "password": "synthetic-db-secret",
                "database": "recircle_test",
            }
        ),
        encoding="utf-8",
    )
    return tc_env.load_tc_environment(snapshot, db_path)


class ApiCapabilityDiscoveryTests(unittest.TestCase):
    def test_end_to_end_discovery_admits_only_resolved_create_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            environment = make_environment(root)
            repo = root / "recircle-platform"
            write_text(
                repo
                / "src"
                / "main"
                / "java"
                / "example"
                / "WarehouseController.java",
                """
package example;

@RestController
@RequestMapping("/api/warehouse")
public class WarehouseController {
    @PostMapping("/create")
    public Result<?> createWarehouse(@RequestBody WarehouseCreateRequest request) {
        return null;
    }
}
""",
            )
            write_text(
                repo
                / "src"
                / "main"
                / "java"
                / "example"
                / "WarehouseCreateRequest.java",
                """
package example;

public class WarehouseCreateRequest {
    private String name;
    private Integer capacity;
}
""",
            )
            manifest = {
                "repos": [
                    {
                        "name": "recircle-platform",
                        "snapshot_path": str(repo),
                        "is_document_repo": False,
                    },
                    {
                        "name": "sekeuitest",
                        "snapshot_path": str(root / "sekeuitest"),
                        "is_document_repo": True,
                    },
                ]
            }
            discovered = api_caps.discover_api_capabilities(
                manifest,
                root / "sekeuitest",
                environment,
            )
            self.assertEqual(discovered["allowedCount"], 1)
            capability = discovered["allowed"][0]
            self.assertEqual(capability["method"], "POST")
            self.assertEqual(capability["path"], "/api/warehouse/create")
            self.assertTrue(capability["allowed"])
            self.assertEqual(capability["reasons"], [])
            self.assertEqual(
                {field["name"] for field in capability["fields"]},
                {"name", "capacity"},
            )
            self.assertEqual(
                discovered["environment"]["webOrigin"],
                "https://test.recircle.example",
            )
            self.assertEqual(discovered["policy"], "auto-discovery+deterministic-rules+fail-closed")

    def test_deterministic_rules_cover_destructive_auth_read_and_unknown_schemas(self) -> None:
        valid_fields = [
            {"name": "name", "type": "String"},
            {"name": "capacity", "type": "Integer"},
        ]
        base = {
            "path": "/api/warehouse/create",
            "methodName": "createWarehouse",
            "className": "WarehouseController",
            "bodyType": "WarehouseCreateRequest",
            "_pathUnresolved": False,
            "_bodyUnsupported": False,
        }
        intent, reasons = api_caps._classification(
            base,
            valid_fields,
            {base["path"]},
        )
        self.assertEqual(intent, "create")
        self.assertEqual(reasons, [])

        cases = [
            (
                {**base, "path": "/api/warehouse/delete", "methodName": "deleteWarehouse"},
                valid_fields,
                "DESTRUCTIVE_OR_ACCOUNT_ACTION",
            ),
            (
                {**base, "path": "/api/internal/create"},
                valid_fields,
                "BLOCKED_PATH_SEGMENT",
            ),
            (
                {**base, "path": "/api/user/create", "className": "UserController"},
                valid_fields,
                "AUTH_OR_ACCOUNT_ENDPOINT",
            ),
            (
                {**base, "path": "/api/warehouse/list", "methodName": "listWarehouse"},
                valid_fields,
                "READ_OR_QUERY_ACTION",
            ),
            (
                {**base, "bodyType": "Object"},
                [],
                "REQUEST_BODY_SCHEMA_UNRESOLVED",
            ),
            (
                {**base, "_pathUnresolved": True},
                valid_fields,
                "UNRESOLVED_ROUTE_PATH",
            ),
        ]
        for candidate, fields, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                _intent, found = api_caps._classification(
                    candidate,
                    fields,
                    {candidate["path"]},
                )
                self.assertIn(expected_reason, found)


if __name__ == "__main__":
    unittest.main()
