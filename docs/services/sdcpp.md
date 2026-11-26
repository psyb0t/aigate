# Imagies image generation

Aigate uses [Imagies](https://github.com/psyb0t/docker-imagies) for local image generation through stable-diffusion.cpp. Set `SDCPP=1` for CPU or `SDCPP_CUDA=1` for NVIDIA. Both profiles keep their existing LiteLLM model IDs and the OpenAI-compatible generation API.

The CPU service and its download job use `IMAGIES_GENERATION_CPU_IMAGE`, which defaults to `psyb0t/imagies:latest`. The CUDA pair use `IMAGIES_GENERATION_CUDA_IMAGE`, which defaults to `psyb0t/imagies:latest-cuda`. Supply a published tag or build and load those images from the Imagies checkout before starting the profiles. The weights directory is `${DATA_DIR}/imagies` (`.data/imagies` by default). Set `DATA_DIR_IMAGIES` to use a different host directory. An existing `DATA_DIR_SDCPP` value applies when `DATA_DIR_IMAGIES` is unset. Compose mounts that directory at `/data/models/generation`. The downloader runs as UID 0 and needs write access to this directory. The generation services mount the same files read-only and need read access as UID 10001.

### Reuse weights when upgrading

Set `DATA_DIR_IMAGIES` to your existing weights directory to keep it in place. To use the new default, copy your old weights there before starting either profile. For the default data paths, run this when `.data/imagies` does not yet exist.

```sh
cp -a .data/sdcpp .data/imagies
```

Then remove any explicit `DATA_DIR_SDCPP` setting or set `DATA_DIR_IMAGIES=.data/imagies` to take precedence.

### Backend endpoints

| Endpoint | URL | Description |
| -------- | --- | ----------- |
| Image generation | `POST /v1/images/generations` | OpenAI-compatible, proxied through LiteLLM |
| Load model | `PUT /v1/generation/engines/sdcpp/model` | Preload a model with its full ID in the JSON `model` field |
| Unload model | `DELETE /v1/generation/engines/sdcpp/model` | Free VRAM/RAM |
| Cancel generation | `DELETE /v1/generation/engines/sdcpp/active` | Kill in-progress generation |
| Status | `GET /v1/generation/engines/sdcpp` | Resident model, available models, loading and generation state |
| Models list | `GET /v1/models` | Available models |
| Health | `GET /healthz` | Generation worker health |

### Models

**CPU** (`SDCPP=1`): sd-turbo, sdxl-turbo

**CUDA** (`SDCPP_CUDA=1`): sd-turbo, sdxl-turbo, sdxl-lightning, flux-schnell, juggernaut-xi

### Behavior

- **Auto-load**: sending a generation request loads the model automatically if not loaded
- **Model hot-swap**: requesting a different model stops the current sd-server, starts a new one
- **Idle timeout**: unloads model after 5 minutes of inactivity (configurable)
- **Non-blocking**: concurrent requests get 503 immediately instead of queuing. The LiteLLM resource manager's hardware lock handles scheduling.
- **CUDA resource manager**: only one CUDA job (LLM, image gen, TTS, STT) runs at a time. Competing services are unloaded before the request proceeds.

### Environment variables

CUDA runtime needs a compatible NVIDIA GPU, driver and NVIDIA Container Toolkit. For a custom build, set `CUDA_ARCHITECTURES` when running `make build-cuda` in Imagies and set `IMAGIES_GENERATION_CUDA_IMAGE` to that image tag. Missing gated FLUX or Juggernaut weights require `HF_TOKEN` and access to their repositories.

| Variable | Default | Description |
| -------- | ------- | ----------- |
| `SDCPP_IDLE_TIMEOUT` | `5m` | CPU idle timeout before auto-unload |
| `SDCPP_CUDA_IDLE_TIMEOUT` | `5m` | CUDA idle timeout before auto-unload |
| `SDCPP_MEM_LIMIT` | `12g` | CPU container memory limit |
| `SDCPP_MEMSWAP_LIMIT` | `24g` | CPU container memory + swap limit |
| `SDCPP_CPUS` | `4.0` | CPU container CPU limit |
| `SDCPP_CUDA_MEM_LIMIT` | `12g` | CUDA container memory limit |
| `SDCPP_CUDA_MEMSWAP_LIMIT` | `24g` | CUDA container memory + swap limit |
| `SDCPP_CUDA_CPUS` | `4.0` | CUDA container CPU limit |
| `SDCPP_LOAD_TIMEOUT` / `SDCPP_CUDA_LOAD_TIMEOUT` | `10m` | Max time to wait for model load |
| `SDCPP_VERBOSE` / `SDCPP_CUDA_VERBOSE` | `false` | Debug logging |
| `SDCPP_LOG_LEVEL` / `SDCPP_CUDA_LOG_LEVEL` | `info` | Log level |

---
