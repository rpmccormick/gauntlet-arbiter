"""Stage 1 Deterministic Static & Secret Gate + Git Diff Collector (0 LLM Tokens)."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

SECRET_PATTERNS = [
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private SSH/PEM Key", re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----")),
    ("Stripe Live Secret", re.compile(r"\bsk_live_[0-9a-zA-Z]{24,}\b")),
    ("GitHub Personal Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{30,}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
]


def load_repo_profile(repo_dir: pathlib.Path) -> Dict[str, Any]:
    cfg_file = repo_dir / "gauntlet.json"
    if cfg_file.is_file():
        return json.loads(cfg_file.read_text(encoding="utf-8"))

    default_base = "origin/main"
    branches = subprocess.run(
        ["git", "-C", str(repo_dir), "branch", "-r"], capture_output=True, text=True
    ).stdout
    if "origin/master" in branches and "origin/main" not in branches:
        default_base = "origin/master"

    return {
        "name": repo_dir.name,
        "default_base_ref": default_base,
        "guardrails": [
            "Reject speculative sci-fi scenarios without a concrete reproduction trigger.",
            "Never expose live API keys, PII, or credentials in committed files.",
        ],
        "stage1_cmd": None,
        "stage4_cmd": None,
        "domain_focus": {
            "logic": "State transitions, race conditions, error/rollback handling, and numeric/business math.",
            "security": "Auth/permission checks, tenant boundaries, injection vectors, and secret handling.",
            "contract": "API request/response schemas, null/empty edge inputs, and frontend/backend drift.",
        },
    }


def collect_git_diff(
    repo_dir: pathlib.Path,
    base_ref: Optional[str] = None,
    staged: bool = False,
    commit: Optional[str] = None,
    pr_number: Optional[int] = None,
    max_chars: int = 90000,
) -> Tuple[str, str, List[str], str]:
    """Returns `(head_label, diff_target_label, changed_files, unified_diff_text)`."""
    head_sha = (
        subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
        .stdout.strip()
        or "working-tree"
    )

    if pr_number is not None:
        gh_bin = shutil.which("gh") or "gh"
        diff_txt = subprocess.run(
            [gh_bin, "pr", "diff", str(pr_number)], cwd=str(repo_dir), capture_output=True, text=True, errors="replace"
        ).stdout
        names = re.findall(r"^diff --git a/(.+?) b/(.+?)$", diff_txt, flags=re.M)
        changed = sorted({b for _, b in names})
        if len(diff_txt) > max_chars:
            diff_txt = diff_txt[:max_chars] + f"\n\n... [TRUNCATED AT {max_chars} CHARS] ..."
        return head_sha, f"PR#{pr_number}", changed, diff_txt

    if staged:
        names_out = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--cached", "--name-only"], capture_output=True, text=True
        ).stdout.strip()
        diff_txt = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--cached", "--unified=5"],
            capture_output=True,
            text=True,
            errors="replace",
        ).stdout
        label = "--staged"
    elif commit:
        names_out = subprocess.run(
            ["git", "-C", str(repo_dir), "show", "--pretty=format:", "--name-only", commit],
            capture_output=True,
            text=True,
        ).stdout.strip()
        diff_txt = subprocess.run(
            ["git", "-C", str(repo_dir), "show", "--pretty=format:", "--unified=5", commit],
            capture_output=True,
            text=True,
            errors="replace",
        ).stdout
        label = f"commit:{commit}"
    else:
        eff_base = base_ref or "HEAD~1"
        chk = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--verify", eff_base], capture_output=True, text=True
        )
        if chk.returncode != 0:
            eff_base = "HEAD"
        else:
            base_sha = subprocess.run(
                ["git", "-C", str(repo_dir), "rev-parse", "--short", eff_base], capture_output=True, text=True
            ).stdout.strip()
            if base_sha == head_sha:
                # Check if working tree has uncommitted edits; otherwise diff HEAD~1..HEAD
                wt = subprocess.run(
                    ["git", "-C", str(repo_dir), "status", "--porcelain"], capture_output=True, text=True
                ).stdout.strip()
                if not wt:
                    prev_chk = subprocess.run(
                        ["git", "-C", str(repo_dir), "rev-parse", "--verify", "HEAD~1"], capture_output=True, text=True
                    )
                    if prev_chk.returncode == 0:
                        eff_base = "HEAD~1"

        names_out = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--name-only", eff_base], capture_output=True, text=True
        ).stdout.strip()
        diff_txt = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--unified=5", eff_base],
            capture_output=True,
            text=True,
            errors="replace",
        ).stdout
        label = eff_base

    changed_files = [f.strip() for f in names_out.splitlines() if f.strip()]
    if len(diff_txt) > max_chars:
        diff_txt = diff_txt[:max_chars] + f"\n\n... [TRUNCATED AT {max_chars} CHARS Across {len(changed_files)} files] ..."
    return head_sha, label, changed_files, diff_txt


def run_static_gate(repo_dir: pathlib.Path, changed_files: List[str], profile: Dict[str, Any]) -> Dict[str, Any]:
    """Runs deterministic syntax & secret checks in <5s with 0 LLM tokens."""
    t0 = time.time()
    errors: List[Dict[str, Any]] = []
    php_bin = shutil.which("php")
    node_bin = shutil.which("node")
    bash_bin = shutil.which("bash")
    py_bin = sys.executable or "python3"

    for rel in changed_files:
        fp = repo_dir / rel
        if not fp.is_file():
            continue
        txt = fp.read_text(encoding="utf-8", errors="replace")

        if "example" not in rel.lower() and not rel.startswith("tests/"):
            for label, pat in SECRET_PATTERNS:
                if pat.search(txt):
                    errors.append({"type": "SECRET_SCAN", "file": rel, "detail": f"Matched {label} pattern"})

        if rel.endswith(".py"):
            r = subprocess.run([py_bin, "-m", "py_compile", str(fp)], capture_output=True, text=True)
            if r.returncode != 0:
                errors.append({"type": "PY_SYNTAX", "file": rel, "detail": r.stderr.strip()})
        elif rel.endswith((".js", ".mjs", ".cjs")) and node_bin and "node_modules" not in rel:
            r = subprocess.run([node_bin, "--check", str(fp)], capture_output=True, text=True)
            if r.returncode != 0:
                errors.append({"type": "JS_SYNTAX", "file": rel, "detail": r.stderr.strip()})
        elif rel.endswith(".php") and php_bin:
            r = subprocess.run([php_bin, "-l", str(fp)], capture_output=True, text=True)
            if r.returncode != 0:
                errors.append({"type": "PHP_SYNTAX", "file": rel, "detail": (r.stdout + r.stderr).strip()})
        elif rel.endswith(".sh") and bash_bin:
            r = subprocess.run([bash_bin, "-n", str(fp)], capture_output=True, text=True)
            if r.returncode != 0:
                errors.append({"type": "SHELL_SYNTAX", "file": rel, "detail": r.stderr.strip()})
        elif rel.endswith(".json"):
            try:
                json.loads(txt)
            except Exception as exc:
                errors.append({"type": "JSON_SYNTAX", "file": rel, "detail": str(exc)})

    custom_gate = None
    if profile.get("stage1_cmd"):
        cmd = list(profile["stage1_cmd"])
        if cmd[0] in ("python", "python3"):
            cmd[0] = py_bin
        r = subprocess.run(cmd, cwd=str(repo_dir), capture_output=True, text=True, timeout=180)
        custom_gate = {"rc": r.returncode, "stdout": r.stdout[-1500:], "stderr": r.stderr[-1500:]}
        if r.returncode != 0:
            errors.append({"type": "CUSTOM_STAGE1_GATE", "detail": custom_gate})

    return {
        "passed": len(errors) == 0,
        "duration_sec": round(time.time() - t0, 2),
        "files_checked": len(changed_files),
        "errors": errors,
        "custom_gate": custom_gate,
    }


def run_stage4_suite(repo_dir: pathlib.Path, profile: Dict[str, Any]) -> Dict[str, Any]:
    cmd = profile.get("stage4_cmd")
    if not cmd:
        return {"passed": True, "skipped": True, "detail": "No stage4_cmd configured"}
    cmd_list = list(cmd)
    if cmd_list[0] in ("python", "python3"):
        cmd_list[0] = sys.executable or "python3"
    t0 = time.time()
    r = subprocess.run(cmd_list, cwd=str(repo_dir), capture_output=True, text=True, timeout=300)
    return {
        "passed": r.returncode == 0,
        "skipped": False,
        "rc": r.returncode,
        "duration_sec": round(time.time() - t0, 2),
        "stdout": r.stdout[-2000:],
        "stderr": r.stderr[-1500:],
    }
