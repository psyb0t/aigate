"""
CUDA/CPU resource manager for LiteLLM proxy.

Enforces two things:
1. Mutual exclusion. Only one CUDA job (and one CPU job) at a time across
   every LiteLLM worker, via a Redis lock (see hardware_lock.py). A chat
   completion on ollama-cuda blocks until an in-flight imagies-cuda image
   generation finishes, and vice-versa.
2. Competing-group unload — before the request proceeds, all other groups
   on the same hardware are told to free VRAM/RAM.

Groups (CUDA):
  cuda-llm          : local-ollama-cuda-* models
  cuda-img          : local-imagies-cuda-* (Imagies image generation)
  cuda-stt-talkies  : local-talkies-cuda-*  (ASR + Kokoro TTS + Qwen3-TTS)
  cuda-vllm         : local-vllm-cuda-*  (text LLMs + embeddings via vllm serve)
  cuda-llamacpp     : local-llamacpp-cuda-*  (vision-VLM serving via llama-server + mmproj)

Groups (CPU):
  cpu-llm           : local-ollama-cpu-* models   (unload frees RAM)
  cpu-img           : local-imagies-cpu-* (Imagies image generation)
  cpu-stt-talkies   : local-talkies-*
  cpu-vllm          : local-vllm-*  (text LLMs + embeddings via vllm serve)
  cpu-llamacpp      : local-llamacpp-*  (vision-VLM serving via llama-server + mmproj)

Competing-only groups (CUDA and CPU), for direct-HTTP services that never
route through LiteLLM but still hold memory: audiolla, flickies,
predictalot, decidealot. They are evicted before any group above runs.

Each group is unloaded before a request lands on a competing group (so
qwen3-tts frees VRAM before talkies-cuda needs it, etc.). Within a service,
the wrapper handles its own intra-service eviction (only one model resident
at a time).

Kokoro (CPU + CUDA TTS) is intentionally NOT in any group — Kokoro-FastAPI
has no unload endpoint and the model is tiny (~80MB VRAM), so it coexists
without needing cross-service eviction.

Media services use POST /v1/unload to stop resident model workers. Older
images use their original unload routes. The next request can reload the
weights from disk.
"""

import asyncio
import logging
import os
from typing import Optional

import httpx

from litellm.integrations.custom_logger import CustomLogger

logger = logging.getLogger("litellm.proxy")

# ---------------------------------------------------------------------------
# Model → group mapping
# ---------------------------------------------------------------------------

_CUDA_LLM_PREFIX = "local-ollama-cuda-"
_CPU_LLM_PREFIX = "local-ollama-cpu-"

_CUDA_IMG_PREFIX = "local-imagies-cuda-"
_CPU_IMG_PREFIX = "local-imagies-cpu-"

# talkies — unified ASR (whisper + parakeet + canary). Both CPU and CUDA
# variants share `local-talkies-` prefix; CUDA adds `cuda-` infix.
_TALKIES_CUDA_PREFIX = "local-talkies-cuda-"
_TALKIES_CPU_PREFIX = "local-talkies-"

# vllm — supervised single-model vllm serve (text LLM + embeddings).
# CUDA prefix must be checked before CPU (longer prefix wins).
_VLLM_CUDA_PREFIX = "local-vllm-cuda-"
_VLLM_CPU_PREFIX = "local-vllm-"

# llamacpp — supervised single-model llama-server (vision-VLM serving via
# mmproj). Same prefix-checking caveat as vllm.
_LLAMACPP_CUDA_PREFIX = "local-llamacpp-cuda-"
_LLAMACPP_CPU_PREFIX = "local-llamacpp-"

_ALL_CUDA_GROUPS = {
    "cuda-llm",
    "cuda-img",
    "cuda-stt-talkies",
    "cuda-vllm",
    "cuda-llamacpp",
    # Direct-HTTP CUDA services (not routed via LiteLLM completions):
    # audiolla, flickies, predictalot, and decidealot expose their own
    # HTTP APIs through nginx. No `local-<service>-*` model_name is defined
    # so `_get_group()` never returns these — they only appear here as
    # COMPETING groups so LiteLLM-routed calls (talkies / ollama / vllm /
    # llamacpp / imagies) evict them before allocating VRAM. Without this
    # a LatentSync or Wav2Lip session hoarding 7+ GiB of VRAM OOM-kills
    # talkies-cuda the moment it tries to load a Whisper model.
    "cuda-audiolla",
    "cuda-flickies",
    "cuda-predictalot",
    "cuda-decidealot",
}
_ALL_CPU_GROUPS = {
    "cpu-llm",
    "cpu-img",
    "cpu-stt-talkies",
    "cpu-vllm",
    "cpu-llamacpp",
    "cpu-audiolla",
    "cpu-flickies",
    "cpu-predictalot",
    "cpu-decidealot",
}


def _get_group(model: str) -> Optional[str]:
    if model.startswith(_CUDA_LLM_PREFIX):
        return "cuda-llm"
    if model.startswith(_CPU_LLM_PREFIX):
        return "cpu-llm"
    if model.startswith(_CUDA_IMG_PREFIX):
        return "cuda-img"
    if model.startswith(_CPU_IMG_PREFIX):
        return "cpu-img"
    # talkies CUDA must be checked before CPU (longer prefix wins)
    if model.startswith(_TALKIES_CUDA_PREFIX):
        return "cuda-stt-talkies"
    if model.startswith(_TALKIES_CPU_PREFIX):
        return "cpu-stt-talkies"
    if model.startswith(_VLLM_CUDA_PREFIX):
        return "cuda-vllm"
    if model.startswith(_VLLM_CPU_PREFIX):
        return "cpu-vllm"
    # llamacpp CUDA must be checked before CPU (longer prefix wins)
    if model.startswith(_LLAMACPP_CUDA_PREFIX):
        return "cuda-llamacpp"
    if model.startswith(_LLAMACPP_CPU_PREFIX):
        return "cpu-llamacpp"
    return None


# ---------------------------------------------------------------------------
# Unload actions per group
# ---------------------------------------------------------------------------


async def _unload_cuda_ollama(base_url: str, group: str):
    """Unload every resident model from one CUDA Ollama instance."""
    logger.warning("[resource_manager] unloading %s models", group)
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.get(f"{base_url}/api/ps")
            r.raise_for_status()
            models = r.json().get("models", [])
            if not models:
                logger.warning("[resource_manager] %s: no models loaded", group)
                return
            for m in models:
                name = m["name"]
                logger.warning("[resource_manager] %s: unloading %s", group, name)
                response = await client.post(
                    f"{base_url}/api/generate",
                    json={"model": name, "keep_alive": 0, "stream": False},
                )
                response.raise_for_status()
                logger.warning("[resource_manager] %s: unloaded %s", group, name)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            logger.warning("[resource_manager] %s unload error: %s", group, e)
            raise


async def _unload_cuda_llm():
    await _unload_cuda_ollama("http://ollama-cuda:11434", "cuda-llm")


async def _unload_cpu_llm():
    """Tell ollama CPU to unload all currently loaded models."""
    logger.warning("[resource_manager] unloading cpu-llm models")
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.get("http://ollama:11434/api/ps")
            models = r.json().get("models", [])
            if not models:
                logger.warning("[resource_manager] cpu-llm: no models loaded")
                return
            for m in models:
                name = m["name"]
                logger.warning("[resource_manager] cpu-llm: unloading %s", name)
                await client.post(
                    "http://ollama:11434/api/generate",
                    json={"model": name, "keep_alive": 0, "stream": False},
                )
                logger.warning("[resource_manager] cpu-llm: unloaded %s", name)
        except Exception as e:
            logger.warning("[resource_manager] cpu-llm unload error: %s", e)


_IMAGIES_CUDA_URL = os.environ.get("IMAGIES_CUDA_URL") or "http://imagies-cuda:7234"
_IMAGIES_CPU_URL = os.environ.get("IMAGIES_URL") or "http://imagies:7234"
_IMAGIES_MODEL_PATH = "/v1/generation/engines/sdcpp/model"
_MEDIA_UNLOAD_PATH = "/v1/unload"
_UNLOAD_UNSUPPORTED = frozenset({404, 405})


async def _unload_imagies_model(
    client: httpx.AsyncClient, base_url: str, token_env: str = "",
) -> httpx.Response:
    headers = _service_bearer_headers(token_env)
    response = await client.post(f"{base_url}{_MEDIA_UNLOAD_PATH}", headers=headers)
    if response.status_code not in _UNLOAD_UNSUPPORTED:
        return response
    return await client.delete(f"{base_url}{_IMAGIES_MODEL_PATH}", headers=headers)


async def _unload_cuda_img():
    """Unload the CUDA image generation model and free VRAM."""
    logger.warning("[resource_manager] unloading cuda-img (imagies-cuda)")
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            r = await _unload_imagies_model(client, _IMAGIES_CUDA_URL, "IMAGIES_CUDA_AUTH_TOKEN")
            if r.status_code == 409:
                logger.warning("[resource_manager] cuda-img: busy, skipped unload")
                return
            r.raise_for_status()
            logger.warning("[resource_manager] cuda-img unloaded, status=%s", r.status_code)
        except Exception as e:
            logger.warning("[resource_manager] cuda-img unload error: %s", e)


async def _unload_cpu_img():
    """Unload the CPU image generation model and free RAM."""
    logger.warning("[resource_manager] unloading cpu-img (imagies)")
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            r = await _unload_imagies_model(client, _IMAGIES_CPU_URL, "IMAGIES_AUTH_TOKEN")
            if r.status_code == 409:
                logger.warning("[resource_manager] cpu-img: busy, skipped unload")
                return
            r.raise_for_status()
            logger.warning("[resource_manager] cpu-img unloaded, status=%s", r.status_code)
        except Exception as e:
            logger.warning("[resource_manager] cpu-img unload error: %s", e)


async def _preload_imagies(base_url: str, model_id: str) -> None:
    """Warm the model while holding the hardware lock so generation starts ready."""
    async with httpx.AsyncClient(timeout=180.0) as client:
        try:
            token_env = "IMAGIES_CUDA_AUTH_TOKEN" if model_id.startswith(_CUDA_IMG_PREFIX) else "IMAGIES_AUTH_TOKEN"
            r = await client.put(
                f"{base_url}{_IMAGIES_MODEL_PATH}",
                json={"model": model_id},
                headers=_service_bearer_headers(token_env),
            )
            if r.is_success:
                logger.warning(
                    "[resource_manager] imagies preloaded model=%s body=%s",
                    model_id, r.text[:200],
                )
            else:
                logger.warning(
                    "[resource_manager] imagies preload non-200 model=%s status=%s body=%s",
                    model_id, r.status_code, r.text[:200],
                )
        except Exception as e:
            logger.warning(
                "[resource_manager] imagies preload error model=%s base=%s: %s",
                model_id, base_url, e,
            )


def _imagies_url_for(model: str, group: str) -> str | None:
    if group == "cuda-img" and model.startswith(_CUDA_IMG_PREFIX):
        return _IMAGIES_CUDA_URL
    if group == "cpu-img" and model.startswith(_CPU_IMG_PREFIX):
        return _IMAGIES_CPU_URL
    return None


# talkies — unified ASR + TTS; DELETE /api/ps/{model_id} per model. Lists
# must stay in sync with the model_name set in
# litellm/config/providers/talkies{,-cuda}.yaml (which mirrors the
# talkies image's enabled ENABLE_<MODEL> flag set). When adding a model
# upstream, also add it here so the resource_manager actually evicts it.
_TALKIES_CUDA_URL = os.environ.get("TALKIES_CUDA_URL") or "http://talkies-cuda:8000"
_TALKIES_CPU_URL = os.environ.get("TALKIES_URL") or "http://talkies:8000"
_TALKIES_AUTH_TOKEN = os.environ.get("TALKIES_AUTH_TOKEN", "")
_TALKIES_CUDA_AUTH_TOKEN = os.environ.get("TALKIES_CUDA_AUTH_TOKEN", "")
_TALKIES_CUDA_MODELS = [
    "whisper-large-v3",
    "whisper-large-v3-turbo",
    "parakeet-tdt-0.6b-v3",
    "canary-180m-flash",
    "canary-1b-flash",
    "canary-qwen-2.5b",
    "nemotron-3.5-asr-0.6b",
    "kokoro-82m",
    "kokoro-82m-nvidia",
    "qwen3-tts-0.6b",
    "qwen3-tts-1.7b",
    "qwen3-tts-0.6b-custom",
    "qwen3-tts-1.7b-custom",
    "qwen3-tts-1.7b-design",
]
_TALKIES_CPU_MODELS = [
    "whisper-large-v3",
    "whisper-large-v3-turbo",
    "canary-180m-flash",
    "nemotron-3.5-asr-0.6b",
    "kokoro-82m",
    "kokoro-82m-nvidia",
]


async def _unload_via_api_ps(
    base_url: str,
    group: str,
    model_ids: list,
    auth_token: str = "",
) -> None:
    """Unload models from a service exposing DELETE /api/ps/{model_id}
    (talkies). Parallel — one slow upstream shouldn't block the other
    unloads.
    """
    async with httpx.AsyncClient(timeout=10.0) as client:
        headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else None

        async def _one(model_id: str) -> None:
            encoded = model_id.replace("/", "%2F")
            try:
                r = await client.delete(
                    f"{base_url}/api/ps/{encoded}",
                    headers=headers,
                )
                if r.status_code == 200:
                    logger.warning(
                        "[resource_manager] %s: unloaded %s", group, model_id
                    )
                elif r.status_code == 404:
                    logger.warning(
                        "[resource_manager] %s: %s not loaded, skipping",
                        group,
                        model_id,
                    )
                else:
                    logger.warning(
                        "[resource_manager] %s: unload %s status=%s",
                        group,
                        model_id,
                        r.status_code,
                    )
            except Exception as e:
                logger.warning(
                    "[resource_manager] %s: unload error for %s: %s", group, model_id, e
                )

        await asyncio.gather(*(_one(mid) for mid in model_ids), return_exceptions=True)


async def _unload_cuda_stt_talkies():
    """Unload CUDA STT models from talkies-cuda to free VRAM."""
    logger.warning("[resource_manager] unloading cuda-stt-talkies models")
    if await _unload_via_bulk(
        _TALKIES_CUDA_URL, "cuda-stt-talkies", _TALKIES_CUDA_AUTH_TOKEN, legacy_path="/unload",
    ):
        return
    await _unload_via_api_ps(
        _TALKIES_CUDA_URL,
        "cuda-stt-talkies",
        _TALKIES_CUDA_MODELS,
        _TALKIES_CUDA_AUTH_TOKEN,
    )


async def _unload_cpu_stt_talkies():
    """Unload CPU STT models from talkies to free RAM."""
    logger.warning("[resource_manager] unloading cpu-stt-talkies models")
    if await _unload_via_bulk(
        _TALKIES_CPU_URL, "cpu-stt-talkies", _TALKIES_AUTH_TOKEN, legacy_path="/unload",
    ):
        return
    await _unload_via_api_ps(
        _TALKIES_CPU_URL,
        "cpu-stt-talkies",
        _TALKIES_CPU_MODELS,
        _TALKIES_AUTH_TOKEN,
    )


# vllm-cuda — supervised single-model wrapper. Same /api/ps surface as
# talkies, so reuse _unload_via_api_ps. The wrapper enforces only-one-model
# resident internally; this just nudges it to free VRAM when something else
# needs CUDA. Model IDs must match the wrapper's models.json slugs.
_VLLM_CUDA_URL = "http://vllm-cuda:8000"
_VLLM_CPU_URL = "http://vllm:8000"
_VLLM_MODELS = [
    "bge-m3",
    "nomic-embed-v1.5",
    "nomic-embed-v2",
    "qwen3-0.6b",
]


async def _unload_cuda_vllm():
    """Unload CUDA vllm models to free VRAM."""
    logger.warning("[resource_manager] unloading cuda-vllm models")
    await _unload_via_api_ps(
        _VLLM_CUDA_URL, "cuda-vllm", _VLLM_MODELS
    )


async def _unload_cpu_vllm():
    """Unload CPU vllm models to free RAM."""
    logger.warning("[resource_manager] unloading cpu-vllm models")
    await _unload_via_api_ps(
        _VLLM_CPU_URL, "cpu-vllm", _VLLM_MODELS
    )


# llamacpp — same /api/ps surface as vllm + talkies. Wrapper enforces only-one
# -model resident internally; this just nudges it to free RAM/VRAM when
# something else needs the hardware. Model IDs must match the wrapper's
# models.{cpu,cuda}.json slugs.
_LLAMACPP_CUDA_URL = "http://llamacpp-cuda:8000"
_LLAMACPP_CPU_URL = "http://llamacpp:8000"
_LLAMACPP_CUDA_MODELS = [
    "surya-ocr-2",
    "qwen3-8b",
]
_LLAMACPP_CPU_MODELS = [
    "surya-ocr-2",
]


async def _unload_cuda_llamacpp():
    """Unload CUDA llamacpp models to free VRAM."""
    logger.warning("[resource_manager] unloading cuda-llamacpp models")
    await _unload_via_api_ps(
        _LLAMACPP_CUDA_URL, "cuda-llamacpp", _LLAMACPP_CUDA_MODELS
    )


async def _unload_cpu_llamacpp():
    """Unload CPU llamacpp models to free RAM."""
    logger.warning("[resource_manager] unloading cpu-llamacpp models")
    await _unload_via_api_ps(
        _LLAMACPP_CPU_URL, "cpu-llamacpp", _LLAMACPP_CPU_MODELS
    )


# audiolla — POST /v1/unload evicts every loaded engine at once. Same
# contract on CPU and CUDA image. No enumeration needed — audiolla
# handles the walk internally and returns {"unloaded": [<slugs>]}.
_AUDIOLLA_CUDA_URL = os.environ.get("AUDIOLLA_CUDA_URL") or "http://audiolla-cuda:8000"
_AUDIOLLA_CPU_URL = os.environ.get("AUDIOLLA_URL") or "http://audiolla:8000"


_AUDIOLLA_TOKEN = os.environ.get("AUDIOLLA_AUTH_TOKEN") or os.environ.get("AIGATE_TOKEN", "")
_FLICKIES_TOKEN = os.environ.get("FLICKIES_AUTH_TOKEN") or os.environ.get("AIGATE_TOKEN", "")


def _aigate_bearer_headers() -> dict:
    """Bearer token for services that gate their APIs behind AIGATE_TOKEN
    (audiolla, flickies). Absent env → no header, upstream returns 401
    which we log and move on."""
    tok = os.environ.get("AIGATE_TOKEN", "")
    return {"Authorization": f"Bearer {tok}"} if tok else {}


async def _unload_via_bulk(
    base_url: str, group: str, auth_token: str | None = None,
    *, legacy_path: str | None = None,
) -> bool:
    """Return False only when the service needs its old unload API."""
    headers = _aigate_bearer_headers() if auth_token is None else {}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.post(f"{base_url}{_MEDIA_UNLOAD_PATH}", headers=headers)
            if response.status_code in _UNLOAD_UNSUPPORTED and legacy_path is not None:
                response = await client.post(f"{base_url}{legacy_path}", headers=headers)
            if response.status_code in _UNLOAD_UNSUPPORTED:
                return False
            if response.status_code == 409:
                logger.warning("[resource_manager] %s: busy, skipped unload", group)
                return True
            response.raise_for_status()
            logger.warning(
                "[resource_manager] %s: unloaded %s", group, response.json()["unloaded"]
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("[resource_manager] %s unload error: %s", group, exc)
    return True


async def _unload_cuda_audiolla():
    """Evict every engine loaded on audiolla-cuda to free VRAM."""
    logger.warning("[resource_manager] unloading cuda-audiolla engines")
    await _unload_via_bulk(_AUDIOLLA_CUDA_URL, "cuda-audiolla", _AUDIOLLA_TOKEN)


async def _unload_cpu_audiolla():
    """Evict every engine loaded on audiolla to free RAM."""
    logger.warning("[resource_manager] unloading cpu-audiolla engines")
    await _unload_via_bulk(_AUDIOLLA_CPU_URL, "cpu-audiolla", _AUDIOLLA_TOKEN)


# Legacy Flickies images require per-engine eviction.
_FLICKIES_CUDA_URL = os.environ.get("FLICKIES_CUDA_URL") or "http://flickies-cuda:8000"
_FLICKIES_CPU_URL = os.environ.get("FLICKIES_URL") or "http://flickies:8000"


async def _unload_via_engines_delete(base_url: str, group: str, auth_token: str) -> None:
    """Enumerate GET /v1/engines, DELETE the ones marked loaded."""
    headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            r = await client.get(f"{base_url}/v1/engines", headers=headers)
            if r.status_code != 200:
                logger.warning(
                    "[resource_manager] %s: list engines status=%s",
                    group,
                    r.status_code,
                )
                return
            engines = r.json().get("engines", [])
            loaded = [e["slug"] for e in engines if e.get("loaded")]
            if not loaded:
                logger.warning(
                    "[resource_manager] %s: no engines were loaded", group
                )
                return

            async def _one(slug: str) -> None:
                try:
                    dr = await client.delete(
                        f"{base_url}/v1/engines/{slug}", headers=headers
                    )
                    if dr.is_success:
                        logger.warning(
                            "[resource_manager] %s: unloaded %s", group, slug
                        )
                    else:
                        logger.warning(
                            "[resource_manager] %s: unload %s status=%s",
                            group,
                            slug,
                            dr.status_code,
                        )
                except Exception as inner:
                    logger.warning(
                        "[resource_manager] %s: unload error for %s: %s",
                        group,
                        slug,
                        inner,
                    )

            await asyncio.gather(
                *(_one(slug) for slug in loaded), return_exceptions=True
            )
        except Exception as e:
            logger.warning("[resource_manager] %s unload error: %s", group, e)


async def _unload_cuda_flickies():
    """Evict every engine loaded on flickies-cuda to free VRAM."""
    logger.warning("[resource_manager] unloading cuda-flickies engines")
    if not await _unload_via_bulk(_FLICKIES_CUDA_URL, "cuda-flickies", _FLICKIES_TOKEN):
        await _unload_via_engines_delete(_FLICKIES_CUDA_URL, "cuda-flickies", _FLICKIES_TOKEN)


async def _unload_cpu_flickies():
    """Evict every engine loaded on flickies to free RAM."""
    logger.warning("[resource_manager] unloading cpu-flickies engines")
    if not await _unload_via_bulk(_FLICKIES_CPU_URL, "cpu-flickies", _FLICKIES_TOKEN):
        await _unload_via_engines_delete(_FLICKIES_CPU_URL, "cpu-flickies", _FLICKIES_TOKEN)


# predictalot + decidealot: POST /v1/models/unload releases every resident
# model plus its Torch and CUDA memory. Each checks its own bearer token.
# Both answer 409 while a request is running. That is a skip, not a
# failure: the busy service keeps its model and frees it on its own idle
# timer. The responses list per-model `wasLoaded` flags under a different
# key per service.
_PREDICTALOT_CUDA_URL = "http://predictalot-cuda:8080"
_PREDICTALOT_CPU_URL = "http://predictalot:8080"
_DECIDEALOT_CUDA_URL = "http://decidealot-cuda:8080"
_DECIDEALOT_CPU_URL = "http://decidealot:8080"
_MODELS_UNLOAD_PATH = "/v1/models/unload"
_MODELS_UNLOAD_TIMEOUT_SECONDS = 30.0
_PREDICTALOT_TOKEN_ENV = "PREDICTALOT_AUTH_TOKEN"
_DECIDEALOT_TOKEN_ENV = "DECIDEALOT_AUTH_TOKEN"


def _service_bearer_headers(token_env: str) -> dict:
    """Bearer header from a per-service token env var. Absent env → no
    header, upstream returns 401 which we log and move on."""
    tok = os.environ.get(token_env, "")
    return {"Authorization": f"Bearer {tok}"} if tok else {}


async def _unload_via_models_endpoint(
    base_url: str,
    group: str,
    token_env: str,
    items_key: str,
    name_key: str,
) -> None:
    """POST /v1/models/unload and log which models were resident."""
    async with httpx.AsyncClient(timeout=_MODELS_UNLOAD_TIMEOUT_SECONDS) as client:
        try:
            r = await client.post(
                f"{base_url}{_MODELS_UNLOAD_PATH}",
                headers=_service_bearer_headers(token_env),
            )
        except httpx.HTTPError as e:
            logger.warning("[resource_manager] %s unload error: %s", group, e)
            return

    if r.status_code == httpx.codes.CONFLICT:
        logger.warning(
            "[resource_manager] %s: request in flight, unload skipped", group
        )
        return
    if r.status_code != httpx.codes.OK:
        logger.warning(
            "[resource_manager] %s: unload status=%s", group, r.status_code
        )
        return

    try:
        items = r.json().get(items_key, [])
    except ValueError as e:
        logger.warning(
            "[resource_manager] %s: unreadable unload response: %s", group, e
        )
        return
    unloaded = [item.get(name_key) for item in items if item.get("wasLoaded")]
    if not unloaded:
        logger.warning("[resource_manager] %s: no models were loaded", group)
        return
    logger.warning("[resource_manager] %s: unloaded %s", group, unloaded)


async def _unload_cuda_predictalot():
    """Evict every foundation model loaded on predictalot-cuda to free VRAM."""
    logger.warning("[resource_manager] unloading cuda-predictalot models")
    await _unload_via_models_endpoint(
        _PREDICTALOT_CUDA_URL,
        "cuda-predictalot",
        _PREDICTALOT_TOKEN_ENV,
        "models",
        "slug",
    )


async def _unload_cpu_predictalot():
    """Evict every foundation model loaded on predictalot to free RAM."""
    logger.warning("[resource_manager] unloading cpu-predictalot models")
    await _unload_via_models_endpoint(
        _PREDICTALOT_CPU_URL,
        "cpu-predictalot",
        _PREDICTALOT_TOKEN_ENV,
        "models",
        "slug",
    )


async def _unload_cuda_decidealot():
    """Evict the resident Laya or Von model on decidealot-cuda to free VRAM."""
    logger.warning("[resource_manager] unloading cuda-decidealot models")
    await _unload_via_models_endpoint(
        _DECIDEALOT_CUDA_URL,
        "cuda-decidealot",
        _DECIDEALOT_TOKEN_ENV,
        "providers",
        "name",
    )


async def _unload_cpu_decidealot():
    """Evict the resident Laya or Von model on decidealot to free RAM."""
    logger.warning("[resource_manager] unloading cpu-decidealot models")
    await _unload_via_models_endpoint(
        _DECIDEALOT_CPU_URL,
        "cpu-decidealot",
        _DECIDEALOT_TOKEN_ENV,
        "providers",
        "name",
    )


_UNLOAD_FNS = {
    "cuda-llm": _unload_cuda_llm,
    "cuda-img": _unload_cuda_img,
    "cuda-stt-talkies": _unload_cuda_stt_talkies,
    "cuda-vllm": _unload_cuda_vllm,
    "cuda-llamacpp": _unload_cuda_llamacpp,
    "cuda-audiolla": _unload_cuda_audiolla,
    "cuda-flickies": _unload_cuda_flickies,
    "cuda-predictalot": _unload_cuda_predictalot,
    "cuda-decidealot": _unload_cuda_decidealot,
    "cpu-llm": _unload_cpu_llm,
    "cpu-img": _unload_cpu_img,
    "cpu-stt-talkies": _unload_cpu_stt_talkies,
    "cpu-vllm": _unload_cpu_vllm,
    "cpu-llamacpp": _unload_cpu_llamacpp,
    "cpu-audiolla": _unload_cpu_audiolla,
    "cpu-flickies": _unload_cpu_flickies,
    "cpu-predictalot": _unload_cpu_predictalot,
    "cpu-decidealot": _unload_cpu_decidealot,
}

# ---------------------------------------------------------------------------
# Hardware locks: one CUDA job and one CPU job at a time across every LiteLLM
# worker process. See hardware_lock.py.
# ---------------------------------------------------------------------------

_HW_CUDA = "CUDA"
_HW_CPU = "CPU"

_METADATA_KEY = "_resource_manager_holds_lock"
_METADATA_SEPARATOR = ":"

# Contextvar tracks the held lock (hardware, token) for the current request
# task. Survives the trip from pre_call_hook → handler → log_success_event,
# including paths where LiteLLM's standard-logging chain dies mid-flight (e.g.
# trying to pydantic-serialize a Response subclass) and never invokes the
# release hook. Every release path clears it before releasing, so a lock is
# never released twice.
import contextvars  # noqa: E402

from hardware_lock import HardwareLockUnavailable, get_locks  # noqa: E402

_held_lock: contextvars.ContextVar[Optional[tuple[str, str]]] = contextvars.ContextVar(
    "resource_manager_held_lock", default=None
)


def _get_hw(group: str) -> Optional[str]:
    if group in _ALL_CUDA_GROUPS:
        return _HW_CUDA
    if group in _ALL_CPU_GROUPS:
        return _HW_CPU
    return None


async def _acquire_hw(hw: str, data: dict) -> None:
    token = await get_locks().acquire(hw)
    _held_lock.set((hw, token))
    data.setdefault("metadata", {})[_METADATA_KEY] = f"{hw}{_METADATA_SEPARATOR}{token}"


async def _release_held_lock(kwargs: dict) -> None:
    """Release the lock this request holds, if any.

    Prefers the contextvar (set in pre_call_hook on the same async task) over
    kwargs.litellm_params.metadata, which LiteLLM does not always propagate.
    """
    held = _held_lock.get()
    if held is None:
        marker = (kwargs.get("litellm_params") or {}).get("metadata", {}).get(_METADATA_KEY)
        if marker:
            hw, _, token = marker.partition(_METADATA_SEPARATOR)
            held = (hw, token)
    if held is None:
        return
    # Clear before releasing so a concurrent release path sees nothing held.
    _held_lock.set(None)
    hw, token = held
    if await get_locks().release(hw, token):
        logger.warning("[resource_manager] released %s lock", hw)


# ---------------------------------------------------------------------------
# MCP tool calls. predictalot and decidealot are reached through LiteLLM's
# aggregated MCP server. Predictalot's inference tools take the hardware lock.
# Decidealot's Aigate launcher owns admission per provider acquisition, so CLM
# can call LiteLLM embeddings without recursively taking the same lock.
# LiteLLM's MCP pre-call
# hook data drops the server name, so a wrapper around MCPServerManager.call_tool
# records it in a contextvar and releases the lock when the call ends.
# ---------------------------------------------------------------------------

_MCP_CALL_TYPE = "call_mcp_tool"
_MCP_TOOL_NAME_KEY = "mcp_tool_name"

_MCP_SERVER_GROUPS = {
    "predictalot_cuda": "cuda-predictalot",
    "predictalot": "cpu-predictalot",
}

# Single tools on a shared MCP server. The aigate MCP upscale tools call
# Imagies directly, so they take the Imagies hardware group's lock. Its other
# tools route through LiteLLM, which locks them there.
_MCP_TOOL_GROUPS = {
    ("mcp_tools", "upscale_image_cuda"): "cuda-img",
    ("mcp_tools", "upscale_image"): "cpu-img",
}

# Tools that list or free models. They never load one, so they skip the lock.
_MCP_ADMIN_TOOL_PREFIXES = ("list_", "get_")
_MCP_ADMIN_TOOLS = frozenset({"unload_models"})

_mcp_server_name: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "resource_manager_mcp_server", default=None
)


def _mcp_group(server_name: Optional[str], tool_name: str) -> Optional[str]:
    if not server_name:
        return None
    server = server_name.lower().replace("-", "_")
    tool_group = _MCP_TOOL_GROUPS.get((server, tool_name))
    if tool_group is not None:
        return tool_group
    group = _MCP_SERVER_GROUPS.get(server)
    if group is None:
        return None
    if tool_name in _MCP_ADMIN_TOOLS or tool_name.startswith(_MCP_ADMIN_TOOL_PREFIXES):
        return None
    return group


# ---------------------------------------------------------------------------
# LiteLLM CustomLogger
# ---------------------------------------------------------------------------


class ResourceManager(CustomLogger):
    """
    Enforces single-job-per-hardware via a Redis lock shared by every worker,
    then unloads competing resource groups before routing. Unload failures are
    logged and never block. A lock that cannot be taken fails the request.
    """

    async def async_pre_call_hook(
        self, user_api_key_dict, cache, data, call_type
    ):  # noqa: ARG002
        model: str = data.get("model", "")
        if call_type == _MCP_CALL_TYPE:
            group = _mcp_group(_mcp_server_name.get(), data.get(_MCP_TOOL_NAME_KEY, ""))
        else:
            group = _get_group(model)

        logger.warning(
            "[resource_manager] pre_call: model=%s call_type=%s group=%s",
            model,
            call_type,
            group,
        )

        # Inference paths have no business being killed by some 10-minute
        # default. CPU transcriptions can take hours; long-context LLM
        # completions can take many minutes. Override LiteLLM's hardcoded
        # 600s default whenever the client didn't explicitly pass one.
        if data.get("timeout") in (None, 600, 600.0):
            data["timeout"] = 86400

        if group is None:
            return data

        hw = _get_hw(group)
        if hw is not None:
            logger.warning("[resource_manager] acquiring %s lock for group=%s", hw, group)
            try:
                await _acquire_hw(hw, data)
            except HardwareLockUnavailable:
                logger.error(
                    "[resource_manager] hardware lock unavailable, rejecting request",
                    extra={"group": group, "hardware": hw, "reason": "lock_unavailable"},
                )
                raise
            logger.warning("[resource_manager] acquired %s lock for group=%s", hw, group)

        # From here on the lock is HELD. Any exception (including
        # CancelledError on a client disconnect) must release it. LiteLLM's
        # async_log_failure_event is not guaranteed to fire on every cancel
        # path. The contextvar is already set, so _release_held_lock() finds it.
        try:
            if group in _ALL_CUDA_GROUPS:
                competing = _ALL_CUDA_GROUPS - {group}
            else:
                competing = _ALL_CPU_GROUPS - {group}

            logger.warning(
                "[resource_manager] group=%s unloading competing: %s", group, competing
            )

            # NOTE: asyncio.gather(..., return_exceptions=True) suppresses
            # exceptions raised INSIDE the child coroutines but NOT a
            # CancelledError delivered to the gather itself (i.e. the outer
            # task is cancelled). That path is covered by the surrounding
            # try/except below.
            results = await asyncio.gather(
                *[_UNLOAD_FNS[g]() for g in competing],
                return_exceptions=True,
            )

            for g, result in zip(competing, results):
                if isinstance(result, Exception):
                    logger.warning(
                        "[resource_manager] unload error group=%s: %s", g, result
                    )

            # For imagies (cuda-img / cpu-img), block here until the backend
            # has the requested model loaded. See _preload_imagies() docstring
            # for why — without this, LiteLLM's image-gen retry+fallback
            # chain races the model-swap window and the caller gets HTTP 200
            # + empty data instead of a real image. This is the only group
            # where we pre-warm — other groups (talkies/vllm/llamacpp) own
            # their own load lifecycles via lazy spawn + idle TTL and don't
            # need an explicit ack-wait here.
            imagies_url = _imagies_url_for(model, group)
            if imagies_url is not None:
                await _preload_imagies(imagies_url, model)

            logger.warning("[resource_manager] done for model=%s", model)
            return data
        except BaseException:
            # BaseException covers asyncio.CancelledError, which is not an
            # Exception subclass. Release the lock so a request cancelled
            # mid-pre-call does not hold the hardware until the lock expires.
            await _release_held_lock({})
            raise

    async def async_log_success_event(
        self, kwargs, response_obj, start_time, end_time
    ):  # noqa: ARG002
        await _release_held_lock(kwargs)

    async def async_log_failure_event(
        self, kwargs, response_obj, start_time, end_time
    ):  # noqa: ARG002
        await _release_held_lock(kwargs)

    async def async_post_call_failure_hook(
        self, request_data, original_exception, user_api_key_dict, traceback_str=None
    ):  # noqa: ARG002
        await _release_held_lock({"litellm_params": {"metadata": request_data.get("metadata") or {}}})
        return None


# ---------------------------------------------------------------------------
# LiteLLM transcription patches — make all internal STT services return
# proper OpenAI-shaped responses regardless of requested format.
#
# By default LiteLLM:
#   1. Rewrites response_format=text|json → verbose_json on the REQUEST side
#      ("ensures 'duration' is received - used for cost calculation"). This
#      clobbers the client's choice of `text` vs `json` and can confuse
#      backends that handle each format natively.
#   2. Wraps raw-text RESPONSES (srt/vtt/text) into a JSON envelope
#      `{"text": "<raw body>", "usage": null}` instead of passing them
#      through as the correct Content-Type body the OpenAI HTTP API
#      specifies (text/plain, application/x-subrip, text/vtt).
#
# Both behaviours are wrong for talkies — it implements the full OpenAI
# shape natively. The patches below:
#   - skip request rewrite for `local-talkies-*` so client format passes
#     through to the backend
#   - intercept the response and, when format is text/srt/vtt, return a
#     FastAPI PlainTextResponse with the proper media_type so the client
#     sees raw body bytes instead of a JSON envelope
# ---------------------------------------------------------------------------

# Substring match against the *backend* model name (i.e. after the
# `openai/` prefix is stripped — e.g. `whisper-large-v3`, `canary-180m-flash`,
# `parakeet-tdt-0.6b-v3`). All talkies ASR models match.
_NATIVE_FORMAT_SUBSTRINGS = (
    "parakeet",
    "whisper",
    "canary",
)

_RAW_TEXT_FORMATS = {
    "text": "text/plain; charset=utf-8",
    "srt": "application/x-subrip; charset=utf-8",
    "vtt": "text/vtt; charset=utf-8",
}


def _is_native_format_model(model: str | None) -> bool:
    model_lc = (model or "").lower()
    return any(s in model_lc for s in _NATIVE_FORMAT_SUBSTRINGS)


def _patch_whisper_transformation_request() -> None:
    try:
        from litellm.llms.openai.transcriptions.whisper_transformation import (
            OpenAIWhisperAudioTranscriptionConfig,
        )
        from litellm.llms.base_llm.audio_transcription.transformation import (
            AudioTranscriptionRequestData,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "[resource_manager] whisper_transformation request-patch skipped (import failed): %s",
            e,
        )
        return

    _orig = OpenAIWhisperAudioTranscriptionConfig.transform_audio_transcription_request

    def _patched(self, model, audio_file, optional_params, litellm_params):
        if _is_native_format_model(model):
            data = {"model": model, "file": audio_file, **optional_params}
            return AudioTranscriptionRequestData(data=data)
        return _orig(self, model, audio_file, optional_params, litellm_params)

    OpenAIWhisperAudioTranscriptionConfig.transform_audio_transcription_request = _patched
    logger.warning(
        "[resource_manager] patched OpenAIWhisperAudioTranscriptionConfig: skip "
        "verbose_json rewrite for models matching %s",
        _NATIVE_FORMAT_SUBSTRINGS,
    )


class _RawTextTranscription:
    """Sentinel that satisfies both LiteLLM's `isinstance(_, TranscriptionResponse)`
    type check and FastAPI's `isinstance(_, Response)` short-circuit.

    LiteLLM's `litellm.main.atranscription` hard-asserts the upstream call
    returns a TranscriptionResponse. FastAPI returns Response subclasses as
    raw HTTP bodies (bypassing JSON serialization). A class that is BOTH
    lets us pass through raw SRT/VTT/text bodies end-to-end without
    rewriting LiteLLM's router or proxy layer.

    Built lazily at first use so the imports happen inside the proxy process.
    """

    _cls = None

    @classmethod
    def make(cls, raw_text: str, media_type: str):
        if cls._cls is None:
            from litellm.types.utils import TranscriptionResponse
            from starlette.responses import PlainTextResponse

            class _Hybrid(PlainTextResponse, TranscriptionResponse):
                def __init__(self, raw_text: str, media_type: str):  # noqa: D401
                    PlainTextResponse.__init__(
                        self, content=raw_text, media_type=media_type
                    )
                    # LiteLLM's success logger pokes at pydantic internals
                    # (__pydantic_extra__, __pydantic_fields_set__, etc.)
                    # when constructing the standard_logging_payload. Without
                    # these, the success-call hook chain blows up with an
                    # AttributeError and never releases the hardware lock.
                    object.__setattr__(self, "text", raw_text)
                    object.__setattr__(self, "usage", None)
                    object.__setattr__(self, "_hidden_params", {})
                    object.__setattr__(self, "__pydantic_extra__", {})
                    object.__setattr__(self, "__pydantic_fields_set__", set())
                    object.__setattr__(self, "__pydantic_private__", None)

                def __setattr__(self, name, value):
                    # Bypass pydantic validation (LiteLLM mutates ._hidden_params)
                    object.__setattr__(self, name, value)

            cls._cls = _Hybrid
        return cls._cls(raw_text, media_type)


def _patch_handler_for_raw_text_response() -> None:
    """Make async_audio_transcriptions return a hybrid PlainTextResponse /
    TranscriptionResponse for raw-text formats (text/srt/vtt). The hybrid
    passes LiteLLM's internal isinstance check AND, because it is also a
    starlette Response, gets returned as a raw HTTP body by FastAPI with
    the proper media_type — no JSON wrapping.
    """
    try:
        from litellm.llms.openai.transcriptions.handler import OpenAIAudioTranscription
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "[resource_manager] handler raw-text patch skipped (import failed): %s",
            e,
        )
        return

    _orig_async = OpenAIAudioTranscription.async_audio_transcriptions

    async def _patched_async(self, audio_file, data, model_response, timeout, *args, **kwargs):
        result = await _orig_async(
            self, audio_file, data, model_response, timeout, *args, **kwargs
        )

        fmt = (data.get("response_format") or "").lower()
        media_type = _RAW_TEXT_FORMATS.get(fmt)
        if media_type is None:
            return result

        if not _is_native_format_model(data.get("model")):
            return result

        raw = getattr(result, "text", None)
        if not isinstance(raw, str):
            return result

        # FastAPI returns Response subclasses straight through without
        # invoking LiteLLM's post-call logging hooks reliably (the standard
        # logging payload chokes on non-pydantic responses anyway). Release
        # the lock here; the contextvar is cleared first, so the standard hook
        # finds nothing to release if it does fire.
        await _release_held_lock({})
        meta = data.get("metadata") or {}
        meta.pop(_METADATA_KEY, None)

        return _RawTextTranscription.make(raw, media_type)

    OpenAIAudioTranscription.async_audio_transcriptions = _patched_async
    logger.warning(
        "[resource_manager] patched OpenAIAudioTranscription.async_audio_transcriptions: "
        "return hybrid Response/TranscriptionResponse for text/srt/vtt on native-format models"
    )


def _patch_mcp_call_tool() -> None:
    """Expose the MCP server name to the pre-call hook and release on exit.

    LiteLLM runs the pre-call hook inside MCPServerManager.call_tool, on the
    same task, so a lock taken there is visible here and released in the
    finally block on success, error, and cancellation. The standard success
    and failure hooks do not cover every MCP exit path.
    """
    try:
        from litellm.proxy._experimental.mcp_server.mcp_server_manager import (
            MCPServerManager,
        )
    except ImportError as e:
        logger.error(
            "[resource_manager] MCP call_tool patch skipped, MCP calls run unlocked",
            extra={"error": str(e), "reason": "import_failed"},
        )
        return

    _orig_call_tool = MCPServerManager.call_tool

    async def _patched_call_tool(self, server_name, name, *args, **kwargs):
        server_token = _mcp_server_name.set(server_name)
        try:
            return await _orig_call_tool(self, server_name, name, *args, **kwargs)
        finally:
            _mcp_server_name.reset(server_token)
            await _release_held_lock({})

    MCPServerManager.call_tool = _patched_call_tool
    logger.warning(
        "[resource_manager] patched MCPServerManager.call_tool: "
        "predictalot inference tools take the hardware lock; Decidealot owns admission"
    )


_patch_whisper_transformation_request()
_patch_handler_for_raw_text_response()
_patch_mcp_call_tool()


# LiteLLM proxy loads this when config references the module
proxy_handler_instance = ResourceManager()
