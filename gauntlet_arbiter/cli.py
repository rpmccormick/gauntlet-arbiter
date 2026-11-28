"""CLI Entrypoint for `gauntlet-arbiter` (`gauntlet review | init | providers`)."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
from typing import Any, Dict

from .battle import format_markdown_scorecard, run_blind_battle_and_arbiter
from .providers import load_dotenv, resolve_slot_spec
from .static_gate import collect_git_diff, load_repo_profile, run_stage4_suite, run_static_gate


def cmd_providers(args: argparse.Namespace) -> int:
    load_dotenv(args.env_file)
    slots = [
        ("logic", resolve_slot_spec("LOGIC", "anthropic", "claude-sonnet-4-5")),
        ("sec", resolve_slot_spec("SEC", "gemini", "gemini-2.5-pro")),
        ("contract", resolve_slot_spec("CONTRACT", "openai", "gpt-4.1")),
        ("arbiter", resolve_slot_spec("ARBITER", "gemini", "gemini-2.5-pro")),
    ]
    rows = []
    for name, spec in slots:
        rows.append(
            {
                "slot": name,
                "provider": spec.provider,
                "model": spec.model,
                "base_url": spec.base_url,
                "key_configured": bool(spec.api_key or spec.provider == "ollama"),
            }
        )
    print(json.dumps({"slots": rows}, indent=2))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    repo_dir = pathlib.Path(args.repo).resolve()
    target = repo_dir / "gauntlet.json"
    if target.exists() and not args.force:
        print(f"gauntlet.json already exists at {target} (use --force to overwrite).", file=sys.stderr)
        return 1
    sample = {
        "name": repo_dir.name,
        "default_base_ref": "origin/main",
        "guardrails": [
            "Reject speculative scenarios without a concrete reproduction input or trigger.",
            "Never expose live API keys, PII, or credentials in committed files.",
        ],
        "domain_focus": {
            "logic": "State transitions, race conditions, rollback paths, and business math.",
            "security": "Auth/permission boundaries, tenant isolation, injection vectors, and secret handling.",
            "contract": "API request/response schemas, null/empty edge inputs, and UI/backend parity.",
        },
        "stage1_cmd": None,
        "stage4_cmd": None,
    }
    target.write_text(json.dumps(sample, indent=2) + "\n", encoding="utf-8")
    print(f"Initialized {target}")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    load_dotenv(args.env_file)
    t0 = time.time()
    repo_dir = pathlib.Path(args.repo).resolve()
    if not (repo_dir / ".git").exists() and args.pr is None:
        print(f"Error: {repo_dir} is not a git repository.", file=sys.stderr)
        return 2

    profile = load_repo_profile(repo_dir)
    head_sha, diff_label, changed_files, diff_txt = collect_git_diff(
        repo_dir=repo_dir,
        base_ref=args.base or profile.get("default_base_ref"),
        staged=args.staged,
        commit=args.commit,
        pr_number=args.pr,
        max_chars=args.max_chars,
    )

    report: Dict[str, Any] = {
        "repo": profile.get("name", repo_dir.name),
        "head_sha": head_sha,
        "diff_target": diff_label,
        "changed_files": changed_files,
        "mode": args.mode,
    }

    s1 = run_static_gate(repo_dir, changed_files, profile)
    report["stage1_static"] = s1
    if not s1["passed"]:
        report["verdict"] = "BLOCKED_STATIC"
        report["total_duration_sec"] = round(time.time() - t0, 2)
        _emit_output(report, args)
        return 1

    if args.mode == "static":
        report["verdict"] = "PASS_STATIC"
        report["total_duration_sec"] = round(time.time() - t0, 2)
        _emit_output(report, args)
        return 0

    if not diff_txt.strip():
        report["verdict"] = "PASS_EMPTY_DIFF"
        report["total_duration_sec"] = round(time.time() - t0, 2)
        _emit_output(report, args)
        return 0

    red_results, arbiter = run_blind_battle_and_arbiter(
        profile=profile,
        base_label=diff_label,
        changed_files=changed_files,
        diff_txt=diff_txt,
        timeout_sec=args.timeout,
    )
    report["stage2_fighters"] = red_results
    report["stage3_arbiter"] = arbiter

    blockers = arbiter.get("blockers") or []
    if args.fail_on == "P0":
        blocking_hits = [b for b in blockers if str(b.get("severity", "P1")).upper() == "P0"]
    else:
        blocking_hits = blockers

    if not arbiter.get("ok") or len(blocking_hits) > 0:
        report["verdict"] = "BLOCKED_BY_ARBITER"
        report["total_duration_sec"] = round(time.time() - t0, 2)
        _emit_output(report, args)
        return 1

    if args.mode == "full":
        s4 = run_stage4_suite(repo_dir, profile)
        report["stage4_suite"] = s4
        if not s4["passed"]:
            report["verdict"] = "BLOCKED_STAGE4_SUITE"
            report["total_duration_sec"] = round(time.time() - t0, 2)
            _emit_output(report, args)
            return 1

    report["verdict"] = "READY_FOR_RELEASE"
    report["total_duration_sec"] = round(time.time() - t0, 2)
    _emit_output(report, args)
    return 0


def _emit_output(report: Dict[str, Any], args: argparse.Namespace) -> None:
    md = format_markdown_scorecard(report)
    if args.markdown_out:
        out_p = pathlib.Path(args.markdown_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md, encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(md)


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="gauntlet",
        description="Blind 3-Model Adversarial Code Battle + Anti-Paranoia Arbiter CLI",
    )
    ap.add_argument("--env-file", default=os.environ.get("GAUNTLET_ENV_FILE", ".env"), help="Path to .env file")
    sub = ap.add_subparsers(dest="command", required=True)

    p_rev = sub.add_parser("review", help="Run Gauntlet static gate + 3-model battle + arbiter on a git repo")
    p_rev.add_argument("--repo", default=".", help="Path to git repository (default: current directory)")
    p_rev.add_argument("--base", default=None, help="Base git ref to diff against (e.g. origin/main)")
    p_rev.add_argument("--staged", action="store_true", help="Review staged git index (--cached)")
    p_rev.add_argument("--commit", default=None, help="Review a specific commit SHA")
    p_rev.add_argument("--pr", type=int, default=None, help="Review a GitHub PR number via `gh pr diff`")
    p_rev.add_argument("--mode", choices=["static", "battle", "full"], default="full", help="Pipeline depth")
    p_rev.add_argument("--fail-on", choices=["P0", "P1"], default="P1", help="Minimum blocker severity that fails exit code")
    p_rev.add_argument("--max-chars", type=int, default=90000, help="Max git diff characters sent to fighters")
    p_rev.add_argument("--timeout", type=int, default=180, help="Per-model HTTP timeout in seconds")
    p_rev.add_argument("--json", action="store_true", help="Emit machine-readable JSON instead of Markdown")
    p_rev.add_argument("--markdown-out", default="", help="Optional path to write Markdown scorecard")
    p_rev.set_defaults(func=cmd_review)

    p_init = sub.add_parser("init", help="Create a starter gauntlet.json in a repository")
    p_init.add_argument("--repo", default=".", help="Path to repository")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing gauntlet.json")
    p_init.set_defaults(func=cmd_init)

    p_prov = sub.add_parser("providers", help="Inspect resolved Fighter & Arbiter model slots and API key status")
    p_prov.set_defaults(func=cmd_providers)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
