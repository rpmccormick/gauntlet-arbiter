"""Zero-dependency HTTP LLM adapters for OpenAI, Anthropic, Gemini, OpenRouter, and Ollama."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional


def load_dotenv(path: str = ".env") -> None:
    if not path or not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("'\"")
            if key and key not in os.environ:
                os.environ[key] = val


def extract_json_object(raw: str) -> Dict[str, Any]:
    """Extracts the outermost JSON object from fenced or raw LLM output."""
    if not raw:
        return {"parse_warning": "Empty model output", "findings": []}
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except Exception:
            pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(raw[start : end + 1])
        except Exception:
            pass
    return {"parse_warning": "Non-JSON model output", "raw_excerpt": raw[-1200:], "findings": []}


@dataclass
class ModelSpec:
    slot: str
    provider: str
    model: str
    api_key: str = ""
    base_url: str = ""


def resolve_slot_spec(slot_prefix: str, default_provider: str, default_model: str) -> ModelSpec:
    provider = os.environ.get(f"GAUNTLET_{slot_prefix}_PROVIDER", "").strip().lower()
    model = os.environ.get(f"GAUNTLET_{slot_prefix}_MODEL", "").strip()

    # Auto-select available provider if default lacks an API key
    if not provider:
        if default_provider == "anthropic" and os.environ.get("ANTHROPIC_API_KEY"):
            provider = "anthropic"
        elif default_provider == "gemini" and os.environ.get("GEMINI_API_KEY"):
            provider = "gemini"
        elif default_provider == "openai" and os.environ.get("OPENAI_API_KEY"):
            provider = "openai"
        elif os.environ.get("OPENROUTER_API_KEY"):
            provider = "openrouter"
        elif os.environ.get("OPENAI_API_KEY"):
            provider = "openai"
        elif os.environ.get("GEMINI_API_KEY"):
            provider = "gemini"
        elif os.environ.get("ANTHROPIC_API_KEY"):
            provider = "anthropic"
        else:
            provider = default_provider

    default_models_by_provider = {
        "openai": "gpt-4.1",
        "anthropic": "claude-sonnet-4-5",
        "gemini": "gemini-2.5-pro",
        "openrouter": {
            "LOGIC": "anthropic/claude-sonnet-4.5",
            "SEC": "google/gemini-2.5-pro",
            "CONTRACT": "openai/gpt-4.1",
            "ARBITER": "google/gemini-2.5-pro",
        }.get(slot_prefix, "openai/gpt-4.1"),
        "ollama": "qwen2.5-coder:32b",
    }
    if not model:
        model = default_model if provider == default_provider else default_models_by_provider.get(provider, default_model)

    key_map = {
        "openai": os.environ.get("OPENAI_API_KEY", ""),
        "anthropic": os.environ.get("ANTHROPIC_API_KEY", ""),
        "gemini": os.environ.get("GEMINI_API_KEY", ""),
        "openrouter": os.environ.get("OPENROUTER_API_KEY", ""),
        "ollama": os.environ.get("OLLAMA_API_KEY", "ollama"),
    }
    base_map = {
        "openai": os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        "anthropic": os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1"),
        "gemini": os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"),
        "openrouter": os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
        "ollama": os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
    }
    custom_base = os.environ.get(f"GAUNTLET_{slot_prefix}_BASE_URL", "").strip()
    custom_key = os.environ.get(f"GAUNTLET_{slot_prefix}_API_KEY", "").strip()

    return ModelSpec(
        slot=slot_prefix.lower(),
        provider=provider,
        model=model,
        api_key=(custom_key or key_map.get(provider, "")).strip(),
        base_url=(custom_base or base_map.get(provider, "https://api.openai.com/v1")).rstrip("/"),
    )


def build_provider_request(spec: ModelSpec, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
    """Builds `{url, headers, body}` for the configured provider (pure function, easy to test)."""
    prov = spec.provider.lower()
    if prov in ("openai", "openrouter", "ollama", "openai-compatible"):
        url = f"{spec.base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "gauntlet-arbiter/0.1",
        }
        if spec.api_key:
            headers["Authorization"] = f"Bearer {spec.api_key}"
        body: Dict[str, Any] = {
            "model": spec.model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if prov in ("openai", "ollama"):
            body["response_format"] = {"type": "json_object"}
        return {"url": url, "headers": headers, "body": body}

    if prov == "anthropic":
        url = f"{spec.base_url}/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": spec.api_key,
            "anthropic-version": "2023-06-01",
            "User-Agent": "gauntlet-arbiter/0.1",
        }
        body = {
            "model": spec.model,
            "max_tokens": 4096,
            "temperature": 0.1,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        return {"url": url, "headers": headers, "body": body}

    if prov == "gemini":
        enc_key = urllib.parse.quote(spec.api_key)
        url = f"{spec.base_url}/models/{spec.model}:generateContent?key={enc_key}"
        headers = {"Content-Type": "application/json", "User-Agent": "gauntlet-arbiter/0.1"}
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        return {"url": url, "headers": headers, "body": body}

    raise ValueError(f"Unsupported provider '{spec.provider}'. Use openai, anthropic, gemini, openrouter, or ollama.")


def extract_provider_text(provider: str, response_json: Dict[str, Any]) -> str:
    prov = provider.lower()
    if prov in ("openai", "openrouter", "ollama", "openai-compatible"):
        choices = response_json.get("choices") or []
        if choices:
            return str((choices[0].get("message") or {}).get("content") or "")
        return ""
    if prov == "anthropic":
        blocks = response_json.get("content") or []
        parts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(parts)
    if prov == "gemini":
        cands = response_json.get("candidates") or []
        if cands:
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            return "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
        return ""
    return ""


TransportFn = Callable[[Dict[str, Any], int], Dict[str, Any]]


def default_http_transport(req_spec: Dict[str, Any], timeout_sec: int = 180) -> Dict[str, Any]:
    raw_body = json.dumps(req_spec["body"]).encode("utf-8")
    req = urllib.request.Request(req_spec["url"], data=raw_body, headers=req_spec["headers"], method="POST")
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def invoke_model_json(
    spec: ModelSpec,
    system_prompt: str,
    user_prompt: str,
    timeout_sec: int = 180,
    transport: Optional[TransportFn] = None,
) -> Dict[str, Any]:
    t0 = time.time()
    if spec.provider != "ollama" and not spec.api_key and transport is None:
        return {
            "slot": spec.slot,
            "provider": spec.provider,
            "model": spec.model,
            "ok": False,
            "duration_sec": 0.0,
            "error": f"Missing API key for provider '{spec.provider}'",
            "parsed": {"findings": []},
        }

    req_spec = build_provider_request(spec, system_prompt, user_prompt)
    send_fn = transport or default_http_transport
    try:
        resp_json = send_fn(req_spec, timeout_sec)
        txt = extract_provider_text(spec.provider, resp_json)
        parsed = extract_json_object(txt)
        return {
            "slot": spec.slot,
            "provider": spec.provider,
            "model": spec.model,
            "ok": True,
            "duration_sec": round(time.time() - t0, 2),
            "parsed": parsed,
        }
    except urllib.error.HTTPError as http_err:
        err_body = ""
        try:
            err_body = http_err.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        return {
            "slot": spec.slot,
            "provider": spec.provider,
            "model": spec.model,
            "ok": False,
            "duration_sec": round(time.time() - t0, 2),
            "error": f"HTTP {http_err.code}: {err_body}",
            "parsed": {"findings": []},
        }
    except Exception as exc:
        return {
            "slot": spec.slot,
            "provider": spec.provider,
            "model": spec.model,
            "ok": False,
            "duration_sec": round(time.time() - t0, 2),
            "error": str(exc),
            "parsed": {"findings": []},
        }
