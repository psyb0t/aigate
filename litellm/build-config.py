#!/usr/bin/env python3
"""
Build litellm/config.yaml dynamically from fragment files based on .env settings.

Uses only Python stdlib — no external dependencies required.

Usage: python3 litellm/build-config.py
       (run from the workspace root, or via Docker — see Makefile)
"""

import ipaddress
import json
import os
import re
import sys
from typing import NoReturn
from urllib.parse import urlsplit

# ── Paths ─────────────────────────────────────────────────────────────────────

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_ROOT = os.path.dirname(SCRIPT_DIR)
CONFIG_DIR = os.path.join(SCRIPT_DIR, "config")
PROVIDERS_DIR = os.path.join(CONFIG_DIR, "providers")
MCP_DIR = os.path.join(CONFIG_DIR, "mcp")
CALLBACKS_DIR = os.path.join(CONFIG_DIR, "callbacks")
OUTPUT_PATH = os.path.join(SCRIPT_DIR, "config.yaml")
ENV_PATH = os.path.join(WORKSPACE_ROOT, ".env")
BASE_PATH = os.path.join(CONFIG_DIR, "base.yaml")
FALLBACKS_PATH = os.path.join(CONFIG_DIR, "fallbacks.json")

PREFIX = "[build-config]"
MEDIA_PROVIDERS = {
    "talkies": ("TALKIES", 8000),
    "talkies-cuda": ("TALKIES_CUDA", 8000),
    "imagies": ("IMAGIES", 7234),
    "imagies-cuda": ("IMAGIES_CUDA", 7234),
}
MEDIA_MCP_FLAGS = {
    "audiolla": "AUDIOLLA",
    "audiolla-cuda": "AUDIOLLA_CUDA",
    "flickies": "FLICKIES",
    "flickies-cuda": "FLICKIES_CUDA",
}
MEDIA_FLAGS = (*[flag for flag, _ in MEDIA_PROVIDERS.values()], *MEDIA_MCP_FLAGS.values())
HTTP_ORIGIN = re.compile(
    r"https?://(?:[a-zA-Z0-9_.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?"
)
PROXY_SUBNET_DEFAULTS = {
    "AIGATE_PROXY_SUBNET": "172.30.255.240/29",
    "AIGATE_INGRESS_SUBNET": "172.30.255.232/29",
}


def proxy_settings(env: dict[str, str]) -> dict[str, object]:
    networks: dict[str, ipaddress.IPv4Network] = {}
    for key, default in PROXY_SUBNET_DEFAULTS.items():
        value = os.environ.get(key, env.get(key, default))
        network = ipaddress.IPv4Network(value)
        private_ranges = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        if (
            not 24 <= network.prefixlen <= 29
            or not any(
                network.subnet_of(ipaddress.IPv4Network(cidr)) for cidr in private_ranges
            )
        ):
            raise ValueError(f"{key} must be a private IPv4 subnet between /24 and /29")
        networks[key] = network
    if networks["AIGATE_PROXY_SUBNET"].overlaps(networks["AIGATE_INGRESS_SUBNET"]):
        raise ValueError(
            "AIGATE_PROXY_SUBNET and AIGATE_INGRESS_SUBNET must not overlap"
        )
    return {
        "use_x_forwarded_for": True,
        "mcp_trusted_proxy_ranges": [str(networks["AIGATE_PROXY_SUBNET"])],
        "mcp_xff_num_trusted_hops": 1,
        "mcp_internal_ip_ranges": [
            "127.0.0.0/8",
            "::1/128",
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "fc00::/7",
            "100.64.0.0/10",
        ],
    }


def log(msg):
    print(f"{PREFIX} {msg}")


def warn(msg):
    print(f"{PREFIX} WARNING: {msg}", file=sys.stderr)


def die(msg: str) -> NoReturn:
    print(f"{PREFIX} ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


# ── .env loading ──────────────────────────────────────────────────────────────

def load_env(path):
    env = {}
    if not os.path.exists(path):
        warn(f".env not found at {path} — using empty env")
        return env
    with open(path, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, rest = line.partition("=")
            key = key.strip()
            value = rest.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            else:
                comment_pos = value.find("#")
                if comment_pos > 0:
                    value = value[:comment_pos].rstrip()
            env[key] = value
    return env


# ── Activation logic ──────────────────────────────────────────────────────────

def is_set(env, key):
    return bool(env.get(key, "").strip())


def is_flag(env, key):
    return env.get(key, "").strip() == "1"


def decidealot_clm_enabled(env):
    has_decidealot = any(is_flag(env, key) for key in ("DECIDEALOT", "DECIDEALOT_CUDA"))
    return has_decidealot and env.get("DECIDEALOT_CLM_ENABLED", "").strip() != "false"


def media_enabled(env, flag):
    return is_flag(env, flag) or is_set(env, f"{flag}_URL")


def media_origins(env: dict[str, str]) -> dict[str, str]:
    origins = {}
    flags = {name: flag for name, (flag, _) in MEDIA_PROVIDERS.items()}
    for provider, flag in (flags | MEDIA_MCP_FLAGS).items():
        key = f"{flag}_URL"
        origin = env.get(key, "")
        if not origin:
            continue
        try:
            valid = HTTP_ORIGIN.fullmatch(origin) and urlsplit(origin).port != 0
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"{key} must be an HTTP(S) origin without a trailing slash")
        origins[provider] = origin
    return origins


def active_providers(env):
    checks = [
        ("openai",        lambda e: is_flag(e, "OPENAI")),
        ("anthropic",     lambda e: is_flag(e, "ANTHROPIC")),
        ("claudebox",     lambda e: is_flag(e, "CLAUDEBOX")),
        ("pibox-zai",     lambda e: is_flag(e, "PIBOX_ZAI")),
        ("cerebras",      lambda e: is_flag(e, "CEREBRAS")),
        ("openrouter",    lambda e: is_flag(e, "OPENROUTER")),
        ("huggingface",   lambda e: is_flag(e, "HUGGINGFACE")),
        ("mistral",       lambda e: is_flag(e, "MISTRAL")),
        ("cohere",        lambda e: is_flag(e, "COHERE")),
        ("groq",          lambda e: is_flag(e, "GROQ")),
        ("ollama",        lambda e: is_flag(e, "OLLAMA")),
        ("ollama-cuda",     lambda e: is_flag(e, "OLLAMA_CUDA")),
        ("talkies",        lambda e: media_enabled(e, "TALKIES")),
        ("talkies-cuda",   lambda e: media_enabled(e, "TALKIES_CUDA")),
        ("imagies",          lambda e: media_enabled(e, "IMAGIES")),
        ("imagies-cuda",     lambda e: media_enabled(e, "IMAGIES_CUDA")),
        ("vllm",           lambda e: is_flag(e, "VLLM")),
        ("vllm-cuda",      lambda e: is_flag(e, "VLLM_CUDA")),
        ("llamacpp",       lambda e: is_flag(e, "LLAMACPP")),
        ("llamacpp-cuda",  lambda e: is_flag(e, "LLAMACPP_CUDA") or decidealot_clm_enabled(e)),
    ]
    return [name for name, check in checks if check(env)]


def active_callbacks(env):
    checks = []
    return [name for name, check in checks if check(env)]


def active_mcp_servers(env):
    checks = [
        ("hybrids3",      lambda e: is_flag(e, "HYBRIDS3")),
        ("browser",       lambda e: is_flag(e, "BROWSER")),
        ("claudebox",     lambda e: is_flag(e, "CLAUDEBOX")),
        ("pibox-zai",     lambda e: is_flag(e, "PIBOX_ZAI")),
        ("telethon",      lambda e: is_flag(e, "TELETHON")),
        ("mailbox",       lambda e: is_flag(e, "MAILBOX")),
        ("predictalot",      lambda e: is_flag(e, "PREDICTALOT")),
        ("predictalot-cuda", lambda e: is_flag(e, "PREDICTALOT_CUDA")),
        ("decidealot",       lambda e: is_flag(e, "DECIDEALOT")),
        ("decidealot-cuda",  lambda e: is_flag(e, "DECIDEALOT_CUDA")),
        ("audiolla",      lambda e: media_enabled(e, "AUDIOLLA")),
        ("audiolla-cuda", lambda e: media_enabled(e, "AUDIOLLA_CUDA")),
        ("flickies",      lambda e: media_enabled(e, "FLICKIES")),
        ("flickies-cuda", lambda e: media_enabled(e, "FLICKIES_CUDA")),
        ("mcp",           lambda e: any(
            is_flag(e, f) for f in ("HUGGINGFACE", "OPENAI", "SEARXNG")
        ) or any(media_enabled(e, flag) for flag, _ in MEDIA_PROVIDERS.values())
          or any(is_set(e, f"{flag}_URL") for flag in MEDIA_MCP_FLAGS.values())),
    ]
    return [name for name, check in checks if check(env)]


# ── Fragment readers ──────────────────────────────────────────────────────────

def read_file(path):
    if not os.path.exists(path):
        die(f"Fragment missing: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def indent_block(text, spaces=2):
    """Indent every non-empty line of a text block."""
    pad = " " * spaces
    lines = []
    for line in text.splitlines():
        lines.append(pad + line if line.strip() else line)
    return "\n".join(lines)


# ── Fallback filtering ────────────────────────────────────────────────────────

def load_fallbacks():
    if not os.path.exists(FALLBACKS_PATH):
        die(f"fallbacks.json missing: {FALLBACKS_PATH}")
    with open(FALLBACKS_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def filter_fallbacks(fallbacks_raw, active_models):
    result = []
    for entry in fallbacks_raw:
        primary = next(iter(entry))
        fb_list = entry[primary]
        if primary not in active_models:
            continue
        filtered = [m for m in fb_list if m in active_models]
        if not filtered:
            continue
        result.append({primary: filtered})
    return result


def serialize_fallbacks_yaml(fallbacks):
    """
    Serialize filtered fallbacks to YAML text at 2-space indent,
    suitable for appending directly after the router_settings block in base.yaml.
    """
    if not fallbacks:
        return ""
    lines = ["  fallbacks:"]
    for entry in fallbacks:
        primary = next(iter(entry))
        lines.append(f"  - {primary}:")
        for fb in entry[primary]:
            lines.append(f"    - {fb}")
    return "\n".join(lines) + "\n"


# ── Model name extraction ─────────────────────────────────────────────────────

def extract_model_names(provider_text):
    """Extract model_name values from a provider YAML fragment (text only, no parser)."""
    names = set()
    for line in provider_text.splitlines():
        stripped = line.strip()
        # Matches both "model_name: foo" and "- model_name: foo"
        if "model_name:" not in stripped:
            continue
        _, _, rest = stripped.partition("model_name:")
        name = rest.strip()
        if name:
            names.add(name)
    return names


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    env = load_env(ENV_PATH)
    for flag in MEDIA_FLAGS:
        for key in (flag, f"{flag}_URL", f"{flag}_AUTH_TOKEN"):
            if key in os.environ:
                env[key] = os.environ[key]
    try:
        proxy_config = proxy_settings(env)
        origins = media_origins(env)
    except ValueError as error:
        die(str(error))

    providers = active_providers(env)
    mcp_names = active_mcp_servers(env)
    callback_names = active_callbacks(env)

    log(f"Active providers: {', '.join(providers) if providers else '(none)'}")
    log(f"Active MCP servers: {', '.join(mcp_names) if mcp_names else '(none)'}")
    log(f"Active callbacks: {', '.join(callback_names) if callback_names else '(none)'}")

    # ── model_list ────────────────────────────────────────────────────────────
    model_list_parts = []
    active_model_names = set()
    model_count = 0

    for provider in providers:
        path = os.path.join(PROVIDERS_DIR, f"{provider}.yaml")
        text = read_file(path)
        if provider in origins:
            flag, port = MEDIA_PROVIDERS[provider]
            local_api = f"http://{provider}:{port}/v1"
            external_api = json.dumps(f"{origins[provider]}/v1")
            text = text.replace(f"api_base: {local_api}\n", f"api_base: {external_api}\n")
            if flag.startswith("IMAGIES") and is_set(env, f"{flag}_AUTH_TOKEN"):
                text = text.replace("api_key: unused\n", f"api_key: os.environ/{flag}_AUTH_TOKEN\n")
        model_list_parts.append(text.rstrip("\n"))
        names = extract_model_names(text)
        active_model_names.update(names)
        model_count += len(names)

    model_list_block = "model_list:\n"
    if model_list_parts:
        model_list_block += "\n".join(model_list_parts) + "\n"

    # ── mcp_servers ───────────────────────────────────────────────────────────
    mcp_block = ""
    if mcp_names:
        mcp_parts = []
        for server_name in mcp_names:
            path = os.path.join(MCP_DIR, f"{server_name}.yaml")
            text = read_file(path)
            if server_name in origins:
                upstream = json.dumps(f"{origins[server_name]}/v1/mcp/")
                text = text.replace(f'url: "http://{server_name}:8000/v1/mcp/"', f"url: {upstream}")
            mcp_parts.append(indent_block(text.rstrip("\n")))
        mcp_block = "\nmcp_servers:\n" + "\n".join(mcp_parts) + "\n"

    # ── base settings (general_settings, litellm_settings, router_settings) ──
    base_block = "\n" + read_file(BASE_PATH).rstrip("\n") + "\n"
    proxy_lines = "".join(
        f"  {key}: {json.dumps(value)}\n" for key, value in proxy_config.items()
    )
    base_block = base_block.replace(
        "general_settings:\n", "general_settings:\n" + proxy_lines, 1
    )

    # ── litellm_settings callbacks (injected from callbacks/*.yaml) ──────────
    for cb_name in callback_names:
        path = os.path.join(CALLBACKS_DIR, f"{cb_name}.yaml")
        cb_text = read_file(path)
        base_block = base_block.replace(
            '\nrouter_settings:',
            '\n' + indent_block(cb_text.rstrip("\n")) + '\n\nrouter_settings:',
        )

    # ── fallbacks ─────────────────────────────────────────────────────────────
    fallbacks_raw = load_fallbacks()
    filtered_fallbacks = filter_fallbacks(fallbacks_raw, active_model_names)
    fallbacks_block = serialize_fallbacks_yaml(filtered_fallbacks)

    # ── write output ──────────────────────────────────────────────────────────
    output = model_list_block + mcp_block + base_block
    if fallbacks_block:
        output = output.rstrip("\n") + "\n" + fallbacks_block

    with open(OUTPUT_PATH, "w", encoding="utf-8") as fh:
        fh.write(output)

    log(f"Wrote {os.path.relpath(OUTPUT_PATH, WORKSPACE_ROOT)} ({model_count} models)")


if __name__ == "__main__":
    main()
