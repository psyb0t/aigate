# Imagies image generation and upscaling

Aigate uses [Imagies](https://github.com/psyb0t/docker-imagies) for local image generation through stable-diffusion.cpp and for AI upscaling. Set `IMAGIES=1` for CPU or `IMAGIES_CUDA=1` for NVIDIA. Use model IDs such as `local-imagies-cpu-sd-turbo` and `local-imagies-cuda-sd-turbo` with the gateway's OpenAI-compatible image API.

The CPU service and its download job use `IMAGIES_GENERATION_CPU_IMAGE`, which defaults to `psyb0t/imagies:v0.4.0`. The CUDA pair use `IMAGIES_GENERATION_CUDA_IMAGE`, which defaults to `psyb0t/imagies:v0.4.0-cuda`. Supply a published tag or build and load those images from the Imagies checkout before starting the profiles. The weights directory is `${DATA_DIR}/imagies` (`.data/imagies` by default). Set `DATA_DIR_IMAGIES` to use a different host directory. Compose mounts that directory at `/data/models/generation`. The downloader runs as UID 0 and needs write access to this directory. The generation services mount the same files read-only and need read access as UID 10001.

### Run Imagies in a separate stack

Set `IMAGIES_URL` (CPU) or `IMAGIES_CUDA_URL` (CUDA) in Aigate's `.env`. For example, `IMAGIES_CUDA_URL=http://imagies-cuda-pool:7234`.
Set an HTTP(S) origin reachable from Aigate's containers, with no path, trailing slash, or credentials. An HTTPS origin needs a trusted certificate. A URL enables that variant and Aigate's Make targets skip its bundled container, even if its local enable flag is still set. Stop the old bundled container before moving the workload if both stacks share hardware.

The OpenAI image routes, upscaling tools, model preload, and unload calls all use those origins. Set `IMAGIES_AUTH_TOKEN` or `IMAGIES_CUDA_AUTH_TOKEN` if the external backend requires a bearer token. The external service needs the models and upscalers that Aigate advertises.

### Reuse weights when upgrading

The CPU and CUDA services share a single weights directory. If your weights already live under `.data/imagies`, keep using that directory. Otherwise set `DATA_DIR_IMAGIES` to your existing weights directory before starting the profile. See the [upgrading guide](../setup.md#upgrade-the-imagies-integration) for the setting and model ID changes.

### Backend endpoints

`sdcpp` in a backend URL is the Imagies engine ID for stable-diffusion.cpp. Call image generation through Aigate on port 4000. The engine-control routes below live on the internal Imagies services.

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

**CPU** (`IMAGIES=1`): sd-turbo, sdxl-turbo

**CUDA** (`IMAGIES_CUDA=1`): sd-turbo, sdxl-turbo, sdxl-lightning, flux-schnell, juggernaut-xi

### Behavior

- **Auto-load**: sending a generation request loads the model automatically if not loaded
- **Model hot-swap**: requesting a different model stops the current the generation worker, starts a new one
- **Idle timeout**: unloads model after 5 minutes of inactivity (configurable)
- **Non-blocking**: concurrent requests get 503 immediately instead of queuing. The LiteLLM resource manager's hardware lock handles scheduling.
- **CUDA resource manager**: only one CUDA job (LLM, image gen, TTS, STT) runs at a time. Competing services are unloaded before the request proceeds.

### Environment variables

CUDA runtime needs a compatible NVIDIA GPU, driver and NVIDIA Container Toolkit. For a custom build, set `CUDA_ARCHITECTURES` when running `make build-cuda` in Imagies and set `IMAGIES_GENERATION_CUDA_IMAGE` to that image tag. Missing gated FLUX or Juggernaut weights require `HF_TOKEN` and access to their repositories.

| Variable | Default | Description |
| -------- | ------- | ----------- |
| `IMAGIES_IDLE_TIMEOUT` | `5m` | CPU generation idle timeout |
| `IMAGIES_CUDA_IDLE_TIMEOUT` | `5m` | CUDA generation idle timeout |
| `IMAGIES_VISION_IDLE_TIMEOUT_SECONDS` | `300` | CPU analysis and upscale idle timeout in seconds |
| `IMAGIES_CUDA_VISION_IDLE_TIMEOUT_SECONDS` | `300` | CUDA analysis and upscale idle timeout in seconds |
| `IMAGIES_MEM_LIMIT` | `12g` | CPU container memory limit |
| `IMAGIES_MEMSWAP_LIMIT` | `24g` | CPU container memory + swap limit |
| `IMAGIES_CPUS` | `4.0` | CPU container CPU limit |
| `IMAGIES_CUDA_MEM_LIMIT` | `12g` | CUDA container memory limit |
| `IMAGIES_CUDA_MEMSWAP_LIMIT` | `24g` | CUDA container memory + swap limit |
| `IMAGIES_CUDA_CPUS` | `4.0` | CUDA container CPU limit |
| `IMAGIES_LOAD_TIMEOUT` / `IMAGIES_CUDA_LOAD_TIMEOUT` | `10m` | Max time to wait for model load |
| `IMAGIES_VERBOSE` / `IMAGIES_CUDA_VERBOSE` | `false` | Debug logging |
| `IMAGIES_LOG_LEVEL` / `IMAGIES_CUDA_LOG_LEVEL` | `info` | Log level |
| `IMAGIES_UPSCALERS` / `IMAGIES_CUDA_UPSCALERS` | `realesrgan-x4plus` | Upscaler IDs each profile offers, or `none` to turn upscaling off |
| `IMAGIES_MAX_PIXELS` / `IMAGIES_CUDA_MAX_PIXELS` | `64000000` | Largest image, in pixels, each profile accepts or produces, upscale results included. Needs Imagies 0.3.1 or newer |
| `DATA_DIR_IMAGIES_UPSCALE` | `${DATA_DIR}/imagies-upscale` | Upscaler weights directory, shared by CPU and CUDA |

### Upscaling

Imagies 0.3.0 and newer enlarge images with AI upscalers. Aigate offers this through two MCP tools on the aggregated `/mcp/` endpoint: `upscale_image` runs on the CPU profile and `upscale_image_cuda` on the CUDA profile. Each takes an image URL and returns a storage URL for the result, the same way `generate_image` does. See the [tool parameters](../mcp-tools.md#upscale_image-parameters).

Every bundled upscaler enlarges 4x. Pass `scale` for 2x or 3x. On CPU, Real-ESRGAN takes from half a minute to over a minute per 256-pixel tile, depending on the cores Imagies gets, so a 512x512 image takes several minutes. A call may run for up to 30 minutes. Use the CUDA tool for larger images.

`IMAGIES_UPSCALERS` (CPU) and `IMAGIES_CUDA_UPSCALERS` (CUDA) list the upscaler IDs each profile offers, comma-separated. Both default to `realesrgan-x4plus`. The first ID is the default for calls that name no model. Set a variable to `none` to remove that profile's tool and skip its download. To offer more models, list them, for example `IMAGIES_CUDA_UPSCALERS=realesrgan-x4plus,nomos2-hq-dat2-4x`.

| ID | Architecture | Weights license | Good for |
| --- | --- | --- | --- |
| `realesrgan-x4plus` | ESRGAN | BSD-3-Clause | Photos and renders with noise, blur or JPEG artifacts. The default. |
| `realesrgan-x4plus-anime` | ESRGAN | BSD-3-Clause | Anime, cartoons and flat illustration. |
| `nmkd-siax-4x` | ESRGAN | WTFPL | Clean sources where fine texture matters. |
| `nomos8k-dat-4x` | DAT | CC-BY-4.0 | The most detail on photos. |
| `nomos2-hq-dat2-4x` | DAT | CC-BY-4.0 | The most detail on clean, undamaged photos. A newer DAT model. |
| `nomos8k-hat-l-4x` | HAT | CC-BY-4.0 | Photos with JPEG damage. The slowest model. |
| `ultrasharp-4x` | ESRGAN | CC-BY-NC-SA-4.0 | Sharp results on renders and compressed images. Non-commercial use only. |
| `remacri-4x` | ESRGAN | CC-BY-NC-SA-4.0 | Natural texture on photos and renders. Non-commercial use only. |
| `fooocus-4x` | ESRGAN | None published | The upscaler Fooocus ships for its SDXL renders. Personal use only. |

DAT and HAT keep more detail than ESRGAN but take two to three times longer, so run them on CUDA. The CC-BY licenses require credit to the model author when you publish results. The [Imagies upscaling guide](https://psyb0t.github.io/docker-imagies/deployment/#upscaling) shows how to install weights by hand.

Before the services start, the `imagies-upscale-pull` and `imagies-cuda-upscale-pull` jobs download the enabled weights into `${DATA_DIR}/imagies-upscale`. Set `DATA_DIR_IMAGIES_UPSCALE` to use another host directory. Both profiles mount it read-only.

The tool downloads the source image itself. It accepts `http` and `https` URLs that resolve to public addresses, up to 20 MiB, and refuses loopback, private and other internal addresses. Images in this gateway's own storage are read over the internal network. The result may have at most `IMAGIES_MAX_PIXELS` pixels (`IMAGIES_CUDA_MAX_PIXELS` on CUDA), 64 million by default, so a 4x upscale fits sources up to about 2000x2000. Imagies 0.3.0 ignores the setting and keeps a fixed limit of 16 million. Imagies keeps the source and result in a 1 GiB in-memory directory, and the tool deletes both after each call.

Each call takes the CPU or CUDA hardware lock and unloads competing models first, like image generation. It also unloads the Imagies generation model before upscaling. The next generation request loads it again. The upscaler releases its own model after five idle minutes by default. On the internal Imagies API, `DELETE /v1/upscalers/model` releases just the upscaler, or returns HTTP 409 during an upscale request.

---
