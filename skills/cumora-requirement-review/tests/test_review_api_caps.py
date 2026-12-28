from __future__ import annotations

import copy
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
            write_text(
                repo / "src" / "app.js",
                'export const createWarehouseUrl = "/api/warehouse/create";\n',
            )
            manifest = {
                "repos": [
                    {
                        "name": "recircle-platform",
                        "snapshot_path": str(repo),
                        "snapshot_sha": "a" * 40,
                        "is_document_repo": False,
                    },
                    {
                        "name": "sekeuitest",
                        "snapshot_path": str(root / "sekeuitest"),
                        "snapshot_sha": "b" * 40,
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
            self.assertEqual(
                discovered["binding"]["snapshotShas"],
                {
                    "recircle-platform": "a" * 40,
                    "sekeuitest": "b" * 40,
                },
            )
            self.assertEqual(discovered["policy"], "test-env-business-open-nonbusiness-hardline")

    def test_corroboration_and_java_literal_expression_handling(self) -> None:
        self.assertEqual(
            api_caps._extract_mapping_paths('"/api/" + "warehouse"'),
            (["/api/warehouse"], False),
        )
        self.assertEqual(
            api_caps._extract_mapping_paths(
                'path = {"/api/alpha", "/api/" + "beta"}'
            ),
            (["/api/alpha", "/api/beta"], False),
        )
        unresolved_paths, unresolved = api_caps._extract_mapping_paths(
            'value = ROUTE_CONSTANT + "/create"'
        )
        self.assertTrue(unresolved)
        self.assertEqual(unresolved_paths, ["*/create"])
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
@RequestMapping(value = "/api/" + "warehouse")
public class WarehouseController {
    @PostMapping(path = "/" + "create")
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
            write_text(
                repo / "src" / "app.js",
                'export const createUrl = "/api/warehouse/create";\n',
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
            self.assertEqual(
                discovered["allowed"][0]["path"],
                "/api/warehouse/create",
            )

            (repo / "src" / "app.js").unlink()
            without_corroboration = api_caps.discover_api_capabilities(
                manifest,
                root / "sekeuitest",
                environment,
            )
            self.assertEqual(without_corroboration["allowedCount"], 1)
            self.assertFalse(without_corroboration["allowed"][0]["corroborated"])
            self.assertEqual(without_corroboration["blocked"], [])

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
@RequestMapping(value = ROUTE_CONSTANT)
public class WarehouseController {
    @PostMapping("/create")
    public Result<?> createWarehouse(@RequestBody WarehouseCreateRequest request) {
        return null;
    }
}
""",
            )
            unresolved_discovery = api_caps.discover_api_capabilities(
                manifest,
                root / "sekeuitest",
                environment,
            )
            self.assertEqual(unresolved_discovery["allowedCount"], 0)
            reasons = {
                reason
                for item in unresolved_discovery["blocked"]
                for reason in item.get("reasons") or []
            }
            self.assertIn("UNRESOLVED_ROUTE_PATH", reasons)

    def test_verify_capability_manifest_detects_binding_and_allowed_tampering(
        self,
    ) -> None:
        fresh = {
            "binding": {
                "snapshotShas": {
                    "recircle-platform": "a" * 40,
                    "sekeuitest": "b" * 40,
                },
                "profile": "v1_test",
                "webOrigin": "https://test.recircle.example",
                "appOrigin": "",
                "companyName": "测试公司",
            },
            "allowedCount": 1,
            "allowed": [
                {
                    "id": "POST /api/warehouse/create",
                    "method": "POST",
                    "path": "/api/warehouse/create",
                    "intent": "create",
                    "allowed": True,
                    "reasons": [],
                    "bodyType": "WarehouseCreateRequest",
                    "fields": [
                        {"name": "name", "type": "String"},
                        {"name": "capacity", "type": "Integer"},
                    ],
                    "corroborated": True,
                    "source": {"repo": "recircle-platform"},
                }
            ],
        }
        self.assertEqual(
            api_caps.verify_capability_manifest(copy.deepcopy(fresh), fresh),
            [],
        )
        mutations = [
            (
                "snapshot_binding",
                lambda item: item["binding"]["snapshotShas"].update(
                    {"recircle-platform": "c" * 40}
                ),
                "绑定的快照或测试环境已变化",
            ),
            (
                "allowed_fields",
                lambda item: item["allowed"][0]["fields"].append(
                    {"name": "secret", "type": "String"}
                ),
                "允许能力清单与重新计算结果不一致",
            ),
            (
                "allowed_count",
                lambda item: item.update({"allowedCount": 2}),
                "允许能力清单与重新计算结果不一致",
            ),
            (
                "allowed_count_bool",
                lambda item: item.update({"allowedCount": True}),
                "允许能力清单与重新计算结果不一致",
            ),
            (
                "allowed_missing",
                lambda item: item.update({"allowed": []}),
                "允许能力清单与重新计算结果不一致",
            ),
        ]
        for label, mutate, fragment in mutations:
            with self.subTest(label=label):
                stored = copy.deepcopy(fresh)
                mutate(stored)
                errors = api_caps.verify_capability_manifest(stored, fresh)
                self.assertTrue(errors)
                self.assertIn("TC_API_CAPABILITIES_STALE", errors[0])
                self.assertIn(fragment, errors[0])
        self.assertEqual(
            api_caps.verify_capability_manifest([], fresh),
            ["TC_API_CAPABILITIES_INVALID：能力清单必须是对象。"],
        )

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

        # Business endpoints (delete/cancel/query/unknown body schema/uncorroborated) are now allowed on test env.
        for candidate, fields in (
            ({**base, "path": "/api/warehouse/delete", "methodName": "deleteWarehouse"}, valid_fields),
            ({**base, "path": "/api/internal/create"}, valid_fields),
            ({**base, "path": "/api/warehouse/list", "methodName": "listWarehouse"}, valid_fields),
            ({**base, "bodyType": "Object"}, []),
            ({**base, "path": "/api/business/rcs/callback", "methodName": "callback"}, valid_fields),
        ):
            with self.subTest(allowed_path=candidate["path"]):
                _intent, found = api_caps._classification(candidate, fields, set())
                self.assertEqual(found, [])

        # Only non-business hardlines and unresolved route templates remain blocked.
        blocked_cases = [
            ({**base, "path": "/api/user/create", "className": "UserController"}, valid_fields, "HARDCORE_CONTROLLER_ENDPOINT"),
            ({**base, "path": "/api/role/grant", "methodName": "grant"}, valid_fields, "ACCOUNT_ROLE_PERMISSION_TENANT_WRITE_ENDPOINT"),
            ({**base, "path": "/api/login"}, valid_fields, "CREDENTIAL_OR_SESSION_ENDPOINT"),
            ({**base, "path": "/api/auth/logout"}, valid_fields, "CREDENTIAL_OR_SESSION_ENDPOINT"),
            ({**base, "path": "/api/user/" + "password" + "/reset"}, valid_fields, "CREDENTIAL_OR_SESSION_ENDPOINT"),
            ({**base, "path": "/api/system/sql/execute"}, valid_fields, "SYSTEM_SQL_SCRIPT_ENDPOINT"),
            ({**base, "_pathUnresolved": True}, valid_fields, "UNRESOLVED_ROUTE_PATH"),
        ]
        for candidate, fields, expected_reason in blocked_cases:
            with self.subTest(reason=expected_reason, path=candidate["path"]):
                _intent, found = api_caps._classification(candidate, fields, {candidate["path"]})
                self.assertIn(expected_reason, found)

        # Non-empty tenantId override is a hardline even on business endpoints.
        self.assertEqual(
            api_caps.hardline_block_reason("POST", "/api/warehouse/add", body={"tenantId": "123"}),
            "TENANT_ID_OVERRIDE_FORBIDDEN",
        )
        self.assertIsNone(
            api_caps.hardline_block_reason("POST", "/api/warehouse/add", body={"tenantId": None, "name": "x"})
        )
        self.assertIsNone(
            api_caps.hardline_block_reason("GET", "/api/role/list", query={"pageNum": 1})
        )


if __name__ == "__main__":
    unittest.main()
