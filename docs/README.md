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

The [service index](services/README.md) groups endpoints, settings, and examples by service.

| Service | What it does |
| --- | --- |
| [llama.cpp](services/llamacpp.md) | Run GGUF models for chat, embeddings, and OCR. |
| [vLLM](services/vllm.md) | Serve text models and embeddings with `vllm serve`. |
| [Talkies](services/talkies.md) | Transcribe audio with Whisper, Canary, Parakeet, or Nemotron. Generate speech with Kokoro or Qwen3-TTS. |
| [Audiolla](services/audiolla.md) | Separate stems, master audio, analyze tracks, and generate music or MIDI through REST and MCP. |
| [Flickies](services/flickies.md) | Edit video with FFmpeg, sync lips with LatentSync or Wav2Lip, and restore faces with GFPGAN. |
| [Imagies](services/imagies.md) | Generate and upscale images locally. |
| [LiteLLM](services/litellm.md) | Route requests through an OpenAI-compatible API. |
| [Piston](services/piston.md) | Run code in an nsjail sandbox through REST or MCP. |

## By topic

- [MCP OAuth and proxy setup](mcp-oauth.md) covers public origins, callbacks, trusted networks, and upgrades.
- [Operations](operations.md) covers commands, logs, and troubleshooting.
- [Providers and model aliases](providers.md) lists models registered with LiteLLM and their provider names.
- [Testing](testing.md) explains how to run the test suites and what they cover.
- [Resource management](resource-management.md) explains Redis locks and which services unload models to free memory.
