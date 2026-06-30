"""Tests for shared HF router helpers and the fairness boundary."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _shared  # noqa: F401
import _vendor  # noqa: F401
from external_harness_contract import prepare_external_run
from harness.run import load_task
from hf_router.config import billing_headers, parse_model_provider
from hf_router.providers import provider_order
from hf_router.proxy import summarize_usage
from hf_router.retry import backoff_seconds, is_transient_log


class HFRouterSharedTest(unittest.TestCase):
    """Focused tests for shared HF router plumbing."""

    def test_parse_model_provider(self) -> None:
        self.assertEqual(parse_model_provider("org/model"), ("org/model", None))
        self.assertEqual(parse_model_provider("org/model:together"), ("org/model", "together"))

    def test_billing_headers(self) -> None:
        self.assertEqual(billing_headers("my-org"), {"X-HF-Bill-To": "my-org"})
        with patch.dict(os.environ, {"HF_BILL_TO": "env-org"}, clear=False):
            self.assertEqual(billing_headers(), {"X-HF-Bill-To": "env-org"})

    def test_provider_order_priorities(self) -> None:
        with patch.dict(os.environ, {"HF_PROVIDERS": "env-a,env-b"}, clear=False):
            self.assertEqual(provider_order("org/model:pin", "token")[1], ["env-a", "env-b"])
        self.assertEqual(
            provider_order("org/model:pin", "token", providers=["explicit"])[1],
            ["explicit"],
        )
        with patch.dict(os.environ, {"HF_PROVIDERS": ""}, clear=False):
            with patch("hf_router.providers.router_providers", return_value=("pin", "other")):
                self.assertEqual(provider_order("org/model:pin", "token")[1], ["pin", "other"])

    def test_retry_helpers(self) -> None:
        self.assertEqual(backoff_seconds(0), 2.0)
        self.assertEqual(backoff_seconds(4), 15.0)
        self.assertTrue(is_transient_log("RemoteProtocolError during streamed response"))
        self.assertFalse(is_transient_log("invalid tool call arguments got invalid JSON"))
        self.assertFalse(is_transient_log("RepeatedFormatError"))
        self.assertFalse(is_transient_log("-rw-r--r-- 1507 soffice.py"))

    def test_shared_does_not_contain_optimized_lab_mechanisms(self) -> None:
        shared_root = Path(__file__).resolve().parents[2] / "shared"
        forbidden = [
            "toolcall_json_repair",
            "repair_tool_args",
            "deliverable_landing",
            "matter_audit",
            "loop_breaker",
            "METHODOLOGY",
            "DRAFT_METHODOLOGY",
        ]
        for path in shared_root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for term in forbidden:
                self.assertNotIn(term, text, f"{term!r} leaked into {path}")

    def test_external_contract_prepares_vanilla_workspace(self) -> None:
        task = load_task("real-estate/extract-psa-key-terms/scenario-01")
        with tempfile.TemporaryDirectory() as tmp:
            run = prepare_external_run(
                task=task,
                run_dir=Path(tmp),
                harness_name="smoke",
            )
            self.assertTrue((run.run_dir / "documents").exists())
            self.assertTrue((run.run_dir / "output").exists())
            self.assertTrue((run.run_dir / "skills").exists())
            self.assertTrue(run.contract_path.exists())
            self.assertIn("output/", run.prompt)
            self.assertGreater(len(run.deliverables), 0)

    def test_summarize_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.jsonl"
            path.write_text(
                "\n".join(
                    [
                        json.dumps({"usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}}),
                        json.dumps({"usage": {"prompt_tokens": 7, "completion_tokens": 3}}),
                        json.dumps({"error": "ignored"}),
                    ]
                )
            )
            self.assertEqual(
                summarize_usage(path),
                {
                    "input_tokens": 17,
                    "output_tokens": 7,
                    "total_tokens": 24,
                    "usage_records": 2,
                },
            )


if __name__ == "__main__":
    unittest.main()
