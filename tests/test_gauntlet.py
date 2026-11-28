"""Unit tests for gauntlet-arbiter."""

from __future__ import annotations

import json
import pathlib
import subprocess
import tempfile
import unittest
from typing import Any, Dict

from gauntlet_arbiter.battle import format_markdown_scorecard, run_blind_battle_and_arbiter
from gauntlet_arbiter.providers import ModelSpec, build_provider_request, extract_json_object
from gauntlet_arbiter.static_gate import collect_git_diff, load_repo_profile, run_static_gate


class TestGauntletArbiter(unittest.TestCase):
    def test_extract_json_object_handles_fenced_and_raw(self) -> None:
        fenced = 'Here is my review:\n```json\n{"summary": "ok", "findings": []}\n```'
        self.assertEqual(extract_json_object(fenced)["summary"], "ok")
        raw = 'Noise before {"summary": "raw", "findings": [{"title": "x"}]} trailing'
        self.assertEqual(len(extract_json_object(raw)["findings"]), 1)

    def test_provider_request_builders(self) -> None:
        oai = build_provider_request(
            ModelSpec("contract", "openai", "gpt-4.1", "sk-test", "https://api.openai.com/v1"),
            "sys",
            "usr",
        )
        self.assertEqual(oai["url"], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(oai["headers"]["Authorization"], "Bearer sk-test")

        ant = build_provider_request(
            ModelSpec("logic", "anthropic", "claude-sonnet-4-5", "ant-key", "https://api.anthropic.com/v1"),
            "sys",
            "usr",
        )
        self.assertEqual(ant["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(ant["headers"]["x-api-key"], "ant-key")

        gem = build_provider_request(
            ModelSpec("sec", "gemini", "gemini-2.5-pro", "gem-key", "https://generativelanguage.googleapis.com/v1beta"),
            "sys",
            "usr",
        )
        self.assertIn("models/gemini-2.5-pro:generateContent?key=gem-key", gem["url"])

    def test_static_gate_catches_syntax_and_secrets_on_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=tmp, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.name", "Dev"], cwd=tmp, check=True)

            (repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=tmp, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=tmp, check=True, capture_output=True)

            # Introduce a clean change and verify Stage 1 passes
            (repo / "app.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
            profile = load_repo_profile(repo)
            _, _, changed, diff_txt = collect_git_diff(repo, base_ref="HEAD")
            self.assertEqual(changed, ["app.py"])
            self.assertIn("+    return int(a) + int(b)", diff_txt)
            s1_ok = run_static_gate(repo, changed, profile)
            self.assertTrue(s1_ok["passed"])

            # Introduce broken Python syntax and verify Stage 1 fails deterministically
            (repo / "app.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            s1_bad = run_static_gate(repo, ["app.py"], profile)
            self.assertFalse(s1_bad["passed"])
            self.assertEqual(s1_bad["errors"][0]["type"], "PY_SYNTAX")

    def test_blind_battle_anonymizes_fighters_and_grades_arbiter(self) -> None:
        captured_arbiter_body: Dict[str, Any] = {}

        def fake_transport(req_spec: Dict[str, Any], _timeout: int) -> Dict[str, Any]:
            url = req_spec["url"]
            if "anthropic" in url:
                payload = {
                    "summary": "Found SQL injection",
                    "findings": [
                        {
                            "severity": "P0",
                            "file": "db.py",
                            "line": 42,
                            "title": "Unparameterized SQL query",
                            "repro_trigger": "POST /search with q=\"' OR 1=1--\"",
                            "minimal_fix": "Use parameterized cursor.execute(sql, (q,))",
                        }
                    ],
                }
                return {"content": [{"type": "text", "text": json.dumps(payload)}]}
            if "chat/completions" in url:
                payload = {
                    "summary": "Speculative cosmic ray concern",
                    "findings": [
                        {
                            "severity": "P2",
                            "file": "ui.js",
                            "line": 9,
                            "title": "100ms sub-frame CSS repaint shimmer",
                            "repro_trigger": "Rapidly resizing browser 500 times/sec",
                            "minimal_fix": "Rewrite UI in WebGPU",
                        }
                    ],
                }
                return {"choices": [{"message": {"content": json.dumps(payload)}}]}

            # Gemini handles both Fighter Beta (sec) and Arbiter in this test
            usr_txt = json.dumps(req_spec["body"])
            if "Anonymized Candidate Claims JSON" in usr_txt:
                captured_arbiter_body.update(req_spec["body"])
                arb_out = {
                    "release_ready": False,
                    "summary": "1 real P0 SQLi blocker; 1 UI nitpick rejected as bot-theater.",
                    "blockers": [
                        {
                            "severity": "P0",
                            "title": "Unparameterized SQL query",
                            "file": "db.py",
                            "line": 42,
                            "repro_trigger": "POST /search with quote payload",
                            "minimal_fix": "Parameterize SQL query",
                            "caught_by": ["Fighter Alpha (Logic, State & Concurrency)"],
                        }
                    ],
                    "deferred": [],
                    "rejected_theater": [
                        {
                            "title": "100ms sub-frame CSS repaint shimmer",
                            "caught_by": "Fighter Gamma (API Contracts & Edge Inputs)",
                            "why_rejected": "No realistic user reproduction; over-engineered rewrite.",
                        }
                    ],
                }
                return {"candidates": [{"content": {"parts": [{"text": json.dumps(arb_out)}]}}]}
            return {"candidates": [{"content": {"parts": [{"text": '{"summary":"Clean","findings":[]}'}]}}]}

        specs = {
            "logic": ModelSpec("logic", "anthropic", "claude-sonnet-4-5", "k1", "https://api.anthropic.com/v1"),
            "sec": ModelSpec("sec", "gemini", "gemini-2.5-pro", "k2", "https://generativelanguage.googleapis.com/v1beta"),
            "contract": ModelSpec("contract", "openai", "gpt-4.1", "k3", "https://api.openai.com/v1"),
            "arbiter": ModelSpec("arbiter", "gemini", "gemini-2.5-pro", "k2", "https://generativelanguage.googleapis.com/v1beta"),
        }
        red, arb = run_blind_battle_and_arbiter(
            profile={"name": "demo-repo", "guardrails": []},
            base_label="origin/main",
            changed_files=["db.py", "ui.js"],
            diff_txt="+ cursor.execute(f'SELECT * FROM items WHERE name = {q}')",
            specs=specs,
            transport=fake_transport,
        )
        self.assertEqual(len(red), 3)
        # Verify real model brand names were stripped from the Arbiter prompt!
        arb_prompt_dump = json.dumps(captured_arbiter_body)
        self.assertNotIn("claude-sonnet", arb_prompt_dump)
        self.assertNotIn("gpt-4.1", arb_prompt_dump)
        self.assertIn("Fighter Alpha", arb_prompt_dump)

        self.assertFalse(arb["release_ready"])
        self.assertEqual(len(arb["blockers"]), 1)
        self.assertEqual(len(arb["rejected_theater"]), 1)

        md = format_markdown_scorecard(
            {
                "repo": "demo-repo",
                "verdict": "BLOCKED_BY_ARBITER",
                "diff_target": "origin/main",
                "head_sha": "abc1234",
                "changed_files": ["db.py", "ui.js"],
                "stage1_static": {"passed": True, "files_checked": 2, "errors": [], "duration_sec": 0.01},
                "stage2_fighters": red,
                "stage3_arbiter": arb,
            }
        )
        self.assertIn("BLOCKED_BY_ARBITER", md)
        self.assertIn("Rejected Bot-Theater:** `1`", md)


if __name__ == "__main__":
    unittest.main()
