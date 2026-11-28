# `gauntlet-arbiter` — Blind 3-Model Adversarial Code Battle + Anti-Paranoia Arbiter

**Zero-dependency Python CLI** (`Python 3.10+` stdlib only) that gates commits, branches, and Pull Requests through a **1-round Blind 3-Model Adversarial Code Battle** followed by an **Anti-Paranoia Arbiter**.

---

## Why `gauntlet-arbiter` Exists

Traditional AI code review tools fail in one of two opposite ways:
1. **Single-LLM PR Bots Have Blind Spots & Hallucinate Nitpicks:** A single model misses subtle cross-layer bugs (e.g., stored tooltip XSS or SQL parameter count mismatches) while flooding developers with paranoid theoretical edge cases.
2. **Multi-Round "Agent Debates" Spiral into Sycophancy & Bot-Theater:** Letting multiple LLMs argue in a chat room causes them to herd around whoever sounds most anxious—inventing 500-line abstractions for impossible race conditions.

**`gauntlet-arbiter` fixes both** with a strict **4-Stage Pipeline**:

```mermaid
flowchart LR
    DIFF["Git Diff / Staged / PR"] --> S1["Stage 1: Static & Secret Gate\n(0 LLM Tokens, <3s)\npy_compile • node --check • php -l • Secrets"]
    S1 -->|"Pass"| FA["Fighter Alpha (Logic & Math)\ne.g. Claude Sonnet / Opus"]
    S1 -->|"Pass"| FB["Fighter Beta (Security & Auth)\ne.g. Gemini 2.5 Pro"]
    S1 -->|"Pass"| FC["Fighter Gamma (Contracts & Nulls)\ne.g. GPT-4.1 / Ollama / OpenRouter"]
    FA & FB & FC -->|"1 Isolated Round\nBrand Names Stripped"| ARB["Stage 3: Anti-Paranoia Arbiter\nDeduplicates Real P0/P1 Blockers\nRejects Speculative Bot-Theater"]
    ARB -->|"0 Blockers"| S4["Stage 4: Optional Test Suite\nREADY_FOR_RELEASE"]
```

1. **Stage 1 — Fast Deterministic Gate (`0` LLM tokens):** Runs syntax compilers (`python -m py_compile`, `node --check`, `php -l`, `bash -n`, JSON parser) and live secret regex scans on changed files. Mechanical failures stop immediately before spending a single token.
2. **Stage 2 — Blind Parallel 3-Model Red Team (`1` round ONLY):** Three independent model families inspect the diff simultaneously through distinct lenses (`Logic/Concurrency`, `Security/Auth`, `API Contracts/Edge Inputs`). They never see each other's output.
3. **Stage 3 — Blind Anonymization + Anti-Paranoia Arbiter:** Provider and model names are stripped (`Fighter Alpha`, `Fighter Beta`, `Fighter Gamma`) so the Arbiter cannot play favorites. Every claim is graded into:
   - **`blockers` (`P0`/`P1`):** Concrete, reproducible defects with an exact trigger and minimal 1–5 line fix.
   - **`deferred` (`P2`):** Valid non-blocking cleanup noted for later without risking release churn.
   - **`rejected_theater`:** Speculative paranoia, impossible states, or over-engineered rewrites—explicitly discarded with a 1-line reason.
4. **Stage 4 — Optional Repo Test Suite (`stage4_cmd`):** Runs your unit/integration command once the Arbiter clears the diff.

---

## Quick Start

```bash
git clone https://github.com/rpmccormick/gauntlet-arbiter.git
cd gauntlet-arbiter
pip install -e .

cp .env.example .env
# Add API keys for any mix of OpenAI, Anthropic, Gemini, OpenRouter, or local Ollama
```

### Everyday CLI Usage

```bash
# Inspect which providers & models are active for each Fighter + Arbiter slot:
gauntlet providers

# Review uncommitted / branch changes against origin/main:
gauntlet review --base origin/main

# Review staged changes as a pre-commit / pre-push gate:
gauntlet review --staged --fail-on P1

# Review a GitHub Pull Request directly (uses `gh pr diff`):
gauntlet review --pr 42 --markdown-out gauntlet-scorecard.md

# Run ONLY the 0-token deterministic Stage 1 Static + Secret Gate:
gauntlet review --mode static

# Emit machine-readable JSON for CI pipelines:
gauntlet review --base origin/main --json
```

---

## Mixing Cloud & Local Providers (`.env`)

Every slot (`LOGIC`, `SEC`, `CONTRACT`, `ARBITER`) independently supports **`openai`**, **`anthropic`**, **`gemini`**, **`openrouter`**, or local **`ollama`** (plus any custom OpenAI-compatible `vLLM` / `LiteLLM` endpoint):

```ini
# Example 1: Direct Multi-Vendor Frontier Setup
ANTHROPIC_API_KEY=sk-ant-...
GEMINI_API_KEY=AIza...
OPENAI_API_KEY=sk-proj-...

GAUNTLET_LOGIC_PROVIDER=anthropic
GAUNTLET_LOGIC_MODEL=claude-sonnet-4-5
GAUNTLET_SEC_PROVIDER=gemini
GAUNTLET_SEC_MODEL=gemini-2.5-pro
GAUNTLET_CONTRACT_PROVIDER=openai
GAUNTLET_CONTRACT_MODEL=gpt-4.1
GAUNTLET_ARBITER_PROVIDER=gemini
GAUNTLET_ARBITER_MODEL=gemini-2.5-pro
```

```ini
# Example 2: Single OpenRouter Key Driving 3 Distinct Model Families
OPENROUTER_API_KEY=sk-or-v1-...
GAUNTLET_LOGIC_PROVIDER=openrouter
GAUNTLET_LOGIC_MODEL=anthropic/claude-sonnet-4.5
GAUNTLET_SEC_PROVIDER=openrouter
GAUNTLET_SEC_MODEL=google/gemini-2.5-pro
GAUNTLET_CONTRACT_PROVIDER=openrouter
GAUNTLET_CONTRACT_MODEL=openai/gpt-4.1
GAUNTLET_ARBITER_PROVIDER=openrouter
GAUNTLET_ARBITER_MODEL=google/gemini-2.5-pro
```

```ini
# Example 3: 100% Local Air-Gapped Ollama Setup
OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
GAUNTLET_LOGIC_PROVIDER=ollama
GAUNTLET_LOGIC_MODEL=qwen2.5-coder:32b
GAUNTLET_SEC_PROVIDER=ollama
GAUNTLET_SEC_MODEL=llama3.3:70b
GAUNTLET_CONTRACT_PROVIDER=ollama
GAUNTLET_CONTRACT_MODEL=deepseek-r1:32b
GAUNTLET_ARBITER_PROVIDER=ollama
GAUNTLET_ARBITER_MODEL=qwen2.5-coder:32b
```

---

## Per-Repository Guardrails (`gauntlet init`)

Run `gauntlet init` in any repository to create an optional `gauntlet.json` encoding project-specific invariants and test commands:

```json
{
  "name": "payments-api",
  "default_base_ref": "origin/main",
  "guardrails": [
    "All monetary amounts must use integer cents or Decimal, never IEEE-754 float.",
    "Every tenant query must scope by organization_id."
  ],
  "stage1_cmd": ["ruff", "check", "."],
  "stage4_cmd": ["pytest", "-q"]
}
```

---

## GitHub Actions Example

```yaml
name: Gauntlet Adversarial Gate
on: [pull_request]

jobs:
  gauntlet:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install git+https://github.com/rpmccormick/gauntlet-arbiter.git
      - run: gauntlet review --base origin/${{ github.base_ref }} --markdown-out scorecard.md
        env:
          OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
      - if: always()
        run: cat scorecard.md >> $GITHUB_STEP_SUMMARY
```

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT © [Ryan McCormick](https://github.com/rpmccormick)
