"""Stage 2 Blind 3-Model Adversarial Battle + Stage 3 Anti-Paranoia Arbiter."""

from __future__ import annotations

import concurrent.futures
import json
from typing import Any, Dict, List, Optional, Tuple

from .providers import ModelSpec, TransportFn, invoke_model_json, resolve_slot_spec

FIGHTER_CODENAMES = {
    "logic": "Fighter Alpha (Logic, State & Concurrency)",
    "sec": "Fighter Beta (Security, Auth & Injection)",
    "contract": "Fighter Gamma (API Contracts & Edge Inputs)",
}


def build_fighter_prompts(
    repo_name: str,
    codename: str,
    specialty: str,
    guardrails: List[str],
    base_label: str,
    changed_files: List[str],
    diff_txt: str,
) -> Tuple[str, str]:
    guardrails_str = "\n".join(f"- {g}" for g in guardrails) or "- Require concrete reproducible bug triggers."
    sys_prompt = f"""You are `{codename}` in a 1-round blind adversarial code review for `{repo_name}`.
Your Specialty Lens: {specialty}

Repository Guardrails & Invariants:
{guardrails_str}

STRICT ANTI-PARANOIA RULES:
1. ONLY report defects that have a CONCRETE, REALISTIC reproduction trigger (crash, schema/type mismatch, wrong math, race condition, auth/tenant bypass, XSS/SQL/command injection, or broken API contract).
2. Do NOT invent speculative sci-fi scenarios, style nitpicks, or over-engineered architectural rewrites.
3. Respond ONLY with a single valid JSON object matching this exact schema:
{{
  "summary": "1-sentence technical assessment",
  "findings": [
    {{
      "severity": "P0" | "P1" | "P2",
      "file": "path/to/file",
      "line": 123,
      "title": "Short defect title",
      "repro_trigger": "Exact input, request, or code path that triggers the defect",
      "minimal_fix": "Concise 1-5 line fix without architectural bloat"
    }}
  ]
}}"""

    user_prompt = f"""Changed Files ({base_label}): {', '.join(changed_files) or '(none)'}

Unified Git Diff:
```diff
{diff_txt}
```"""
    return sys_prompt, user_prompt


def build_arbiter_prompts(
    repo_name: str,
    base_label: str,
    guardrails: List[str],
    anonymized_claims: List[Dict[str, Any]],
) -> Tuple[str, str]:
    guardrails_str = "\n".join(f"- {g}" for g in guardrails) or "- Reject speculative false positives."
    sys_prompt = f"""You are the Gauntlet Anti-Paranoia Arbiter for `{repo_name}`.
Three independent rival models (`Fighter Alpha`, `Fighter Beta`, `Fighter Gamma`) reviewed `{base_label}` in blind parallel without seeing each other's output or brand names.

Repository Guardrails:
{guardrails_str}

Grade every candidate claim ruthlessly using the Anti-Theater Rule:
- `blockers`: Real reproducible defects (`P0` or `P1` crashes, data corruption, wrong math, broken contracts, or security vulnerabilities) that MUST be fixed before merge/release. Deduplicate overlapping claims across fighters and credit all fighters that caught the same bug in `caught_by`.
- `deferred`: Legitimate low-risk `P2` improvements or cleanup worth noting without blocking release.
- `rejected_theater`: Speculative paranoia, impossible states, hallucinated APIs, or stylistic nitpicks -> REJECT with a crisp 1-line `why_rejected`.

Respond ONLY with a single valid JSON object matching this exact schema:
{{
  "release_ready": true | false,
  "summary": "1-2 sentence executive verdict",
  "blockers": [
    {{
      "severity": "P0" | "P1",
      "title": "...",
      "file": "...",
      "line": 0,
      "repro_trigger": "...",
      "minimal_fix": "...",
      "caught_by": ["Fighter Alpha"]
    }}
  ],
  "deferred": [
    {{
      "title": "...",
      "file": "...",
      "reason": "..."
    }}
  ],
  "rejected_theater": [
    {{
      "title": "...",
      "caught_by": "Fighter Beta",
      "why_rejected": "..."
    }}
  ]
}}"""

    user_prompt = f"Anonymized Candidate Claims JSON ({len(anonymized_claims)} total):\n{json.dumps(anonymized_claims, indent=2)}"
    return sys_prompt, user_prompt


def run_blind_battle_and_arbiter(
    profile: Dict[str, Any],
    base_label: str,
    changed_files: List[str],
    diff_txt: str,
    specs: Optional[Dict[str, ModelSpec]] = None,
    transport: Optional[TransportFn] = None,
    timeout_sec: int = 180,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    eff_specs = specs or {
        "logic": resolve_slot_spec("LOGIC", "anthropic", "claude-sonnet-4-5"),
        "sec": resolve_slot_spec("SEC", "gemini", "gemini-2.5-pro"),
        "contract": resolve_slot_spec("CONTRACT", "openai", "gpt-4.1"),
        "arbiter": resolve_slot_spec("ARBITER", "gemini", "gemini-2.5-pro"),
    }

    focus = profile.get("domain_focus") or {}
    guardrails = profile.get("guardrails") or []
    repo_name = str(profile.get("name") or "repository")

    fighter_jobs = [
        ("logic", eff_specs["logic"], focus.get("logic", "State transitions, race conditions, and math.")),
        ("sec", eff_specs["sec"], focus.get("security", "Auth boundaries, injection, and secret exposure.")),
        ("contract", eff_specs["contract"], focus.get("contract", "API schemas, null edge inputs, and UI/API parity.")),
    ]

    def _run_fighter(slot_key: str, spec: ModelSpec, lens: str) -> Dict[str, Any]:
        codename = FIGHTER_CODENAMES[slot_key]
        sys_p, usr_p = build_fighter_prompts(repo_name, codename, lens, guardrails, base_label, changed_files, diff_txt)
        res = invoke_model_json(spec, sys_p, usr_p, timeout_sec=timeout_sec, transport=transport)
        findings = res.get("parsed", {}).get("findings") or []
        return {
            "slot": slot_key,
            "codename": codename,
            "provider": spec.provider,
            "model": spec.model,
            "ok": res["ok"],
            "duration_sec": res["duration_sec"],
            "error": res.get("error"),
            "summary": res.get("parsed", {}).get("summary", ""),
            "findings": findings if isinstance(findings, list) else [],
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(_run_fighter, sk, sp, ln) for sk, sp, ln in fighter_jobs]
        red_results = [f.result() for f in futs]

    successful_fighters = [r for r in red_results if r["ok"]]
    if not successful_fighters:
        return red_results, {
            "provider": eff_specs["arbiter"].provider,
            "model": eff_specs["arbiter"].model,
            "ok": False,
            "release_ready": False,
            "summary": "All 3 fighter slots failed (check API keys in .env or run `gauntlet providers`).",
            "blockers": [],
            "deferred": [],
            "rejected_theater": [],
        }

    # Blind Anonymization: strip real provider/model identities before passing claims to the Arbiter!
    anonymized_claims: List[Dict[str, Any]] = []
    for rr in red_results:
        for f in rr["findings"]:
            if isinstance(f, dict):
                anonymized_claims.append(
                    {
                        "fighter": rr["codename"],
                        "severity": f.get("severity", "P1"),
                        "file": f.get("file", ""),
                        "line": f.get("line", 0),
                        "title": f.get("title", ""),
                        "repro_trigger": f.get("repro_trigger", ""),
                        "minimal_fix": f.get("minimal_fix", ""),
                    }
                )

    if not anonymized_claims:
        return red_results, {
            "provider": eff_specs["arbiter"].provider,
            "model": eff_specs["arbiter"].model,
            "ok": True,
            "duration_sec": 0.0,
            "release_ready": True,
            "summary": f"All {len(successful_fighters)} independent fighter models reported 0 defects.",
            "blockers": [],
            "deferred": [],
            "rejected_theater": [],
        }

    arb_spec = eff_specs["arbiter"]
    arb_sys, arb_usr = build_arbiter_prompts(repo_name, base_label, guardrails, anonymized_claims)
    arb_raw = invoke_model_json(arb_spec, arb_sys, arb_usr, timeout_sec=timeout_sec, transport=transport)
    arb_obj = arb_raw.get("parsed") or {}
    blockers = arb_obj.get("blockers") if isinstance(arb_obj.get("blockers"), list) else []

    arbiter_verdict = {
        "provider": arb_spec.provider,
        "model": arb_spec.model,
        "ok": arb_raw["ok"],
        "duration_sec": arb_raw["duration_sec"],
        "error": arb_raw.get("error"),
        "release_ready": bool(arb_raw["ok"] and len(blockers) == 0),
        "summary": arb_obj.get("summary", ""),
        "blockers": blockers,
        "deferred": arb_obj.get("deferred") if isinstance(arb_obj.get("deferred"), list) else [],
        "rejected_theater": arb_obj.get("rejected_theater") if isinstance(arb_obj.get("rejected_theater"), list) else [],
    }
    return red_results, arbiter_verdict


def format_markdown_scorecard(report: Dict[str, Any]) -> str:
    lines = [
        f"# Gauntlet Adversarial Review Scorecard — `{report.get('repo')}`",
        "",
        f"- **Verdict:** `{report.get('verdict')}`",
        f"- **Target:** `{report.get('diff_target')}` @ `{report.get('head_sha')}` ({len(report.get('changed_files') or [])} file(s))",
    ]
    s1 = report.get("stage1_static") or {}
    lines.append(
        f"- **Stage 1 Static Gate:** `{'PASS' if s1.get('passed') else 'FAIL'}` "
        f"({s1.get('files_checked', 0)} files, {len(s1.get('errors') or [])} errors, {s1.get('duration_sec', 0)}s)"
    )

    red = report.get("stage2_fighters") or []
    if red:
        lines.append("")
        lines.append("## Stage 2 — Blind 3-Model Red Team")
        for r in red:
            st = "OK" if r.get("ok") else f"ERR ({r.get('error')})"
            lines.append(
                f"- **{r['codename']}** (`{r['provider']}:{r['model']}`, {r['duration_sec']}s): "
                f"`{len(r.get('findings') or [])}` claim(s) — {st}"
            )

    arb = report.get("stage3_arbiter")
    if arb:
        lines.append("")
        lines.append(f"## Stage 3 — Anti-Paranoia Arbiter (`{arb.get('provider')}:{arb.get('model')}`)")
        if arb.get("summary"):
            lines.append(f"> {arb['summary']}")
        blockers = arb.get("blockers") or []
        deferred = arb.get("deferred") or []
        rejected = arb.get("rejected_theater") or []
        lines.append("")
        lines.append(
            f"- **Accepted Blockers:** `{len(blockers)}` | **Deferred:** `{len(deferred)}` | "
            f"**Rejected Bot-Theater:** `{len(rejected)}`"
        )
        for idx, b in enumerate(blockers, start=1):
            lines.append(
                f"  {idx}. **[{b.get('severity', 'P1')}] {b.get('title')}** (`{b.get('file')}:{b.get('line', 0)}`) "
                f"— *Trigger:* {b.get('repro_trigger')} | *Fix:* {b.get('minimal_fix')}"
            )
        for rj in rejected:
            lines.append(
                f"  - *Rejected ({rj.get('caught_by', 'Fighter')}):* `{rj.get('title')}` — {rj.get('why_rejected')}"
            )

    s4 = report.get("stage4_suite")
    if s4 and not s4.get("skipped"):
        lines.append("")
        lines.append(f"## Stage 4 — Test Suite (`{'PASS' if s4.get('passed') else 'FAIL'}`, {s4.get('duration_sec')}s)")

    return "\n".join(lines) + "\n"
