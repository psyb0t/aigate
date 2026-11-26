---
slug: /
title: aigate
sidebar_label: Overview
description: Deploy and configure aigate, a self-hosted gateway for AI models and tools.
---

# aigate

Aigate connects cloud and local models, services, and MCP tools through one Docker Compose stack.

## Start here

- [Setup](setup.md)
- [Using the gateway](usage.md)
- [Architecture](architecture.md)

## By service

Every service has its own page under [Services](services/README.md) — deep reference (endpoints, models, config, internals) **and** curl recipes / usage examples for that service, all in one file. See [`services/README.md`](services/README.md) for the full index, organised by purpose (local inference / cloud gateway / storage / UIs / etc).

The big ones at a glance:

- [llamacpp / llamacpp-cuda](services/llamacpp.md): Surya OCR 2 plus Qwen3-8B embeddings for Decidealot CLM
- [vllm / vllm-cuda](services/vllm.md) — text LLMs + embeddings via `vllm serve`
- [talkies / talkies-cuda](services/talkies.md) — Whisper / Canary / Parakeet / Nemotron + Kokoro + Qwen3-TTS
- [audiolla / audiolla-cuda](services/audiolla.md) — audio production REST + MCP (stem sep / mastering / MIR / MIDI / text-to-audio)
- [flickies / flickies-cuda](services/flickies.md) — video toolkit REST + MCP (lipsync via LatentSync 1.5 + Wav2Lip, GFPGAN face restore, ffmpeg ops)
- [Imagies](services/imagies.md) — local image generation
- [LiteLLM](services/litellm.md) — OpenAI-compatible gateway
- [piston](services/piston.md) — sandboxed multi-language code execution (50+ langs), nsjail isolation, REST + MCP tool any function-calling LLM can call

## By topic

- [MCP OAuth and proxy setup](mcp-oauth.md): browser-facing origin, callbacks, dedicated trusted networks and upgrade steps.

- [Operations](operations.md) for commands, logs, and troubleshooting.
- [Providers + model aliases](providers.md) — every LLM / embedding / ASR / TTS model registered through LiteLLM, with its slug and provider.
- [Testing](testing.md) — what the test suite covers per service + how to run it.
- [Resource management](resource-management.md): cross-cutting LiteLLM resource_manager, single-job-per-hardware Redis locks, competing-group eviction, who unloads whom.
