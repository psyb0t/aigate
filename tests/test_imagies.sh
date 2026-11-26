#!/bin/bash

# Skip when neither image generation profile is enabled.
if [ "${IMAGIES:-}" != "1" ] && [ "${IMAGIES_CUDA:-}" != "1" ]; then
    return 0 2>/dev/null || true
fi

# ── helpers ────────────────────────────────────────────────────────────────────

readonly IMAGIES_ENGINE_PATH=/v1/generation/engines/sdcpp

_imagies_get() {
    local url="$1"
    local timeout="${2:-120}"
    docker compose -f "$WORKDIR/docker-compose.yml" exec -T litellm \
        python3 -c "
import urllib.request, os
r = urllib.request.urlopen('${url}', timeout=${timeout})
d = r.read()
os.write(1, d)
" 2>/dev/null
}

_imagies_control() {
    local url="$1" method="$2" timeout="$3" model="${4:-}"
    docker compose -f "$WORKDIR/docker-compose.yml" exec -T litellm \
        python3 -c '
import json
import sys
import urllib.request

url, method, timeout, model = sys.argv[1:]
body = json.dumps({"model": model}).encode() if model else None
request = urllib.request.Request(
    url, data=body, method=method, headers={"Content-Type": "application/json"}
)
with urllib.request.urlopen(request, timeout=int(timeout)) as response:
    print(response.status)
' "$url" "$method" "$timeout" "$model"
}

_imagies_generate_direct() {
    local base_url="$1" model_key="$2" timeout="${3:-600}"
    docker compose -f "$WORKDIR/docker-compose.yml" exec -T litellm \
        python3 -c "
import urllib.request, urllib.error, json, os, sys
body = json.dumps({
    'model': '${model_key}',
    'prompt': 'a solid blue circle',
    'size': '256x256',
    'response_format': 'b64_json'
}).encode()
req = urllib.request.Request('${base_url}/v1/images/generations', data=body, method='POST', headers={'Content-Type': 'application/json'})
try:
    r = urllib.request.urlopen(req, timeout=${timeout})
    d = r.read()
except urllib.error.HTTPError as e:
    d = e.read()
except Exception as e:
    sys.stderr.write(str(e) + '\n')
    sys.exit(1)
os.write(1, d)
sys.stdout.flush()
" 2>/dev/null
}

_imagies_wait_idle() {
    local base_url="$1" max_wait="${2:-30}"
    local elapsed=0
    while [ "$elapsed" -lt "$max_wait" ]; do
        local status generating
        status=$(_imagies_get "${base_url}${IMAGIES_ENGINE_PATH}" 10)
        generating=$(echo "$status" | python3 -c "import sys,json; print(json.load(sys.stdin)['generating'])" 2>/dev/null)
        [ "$generating" = "False" ] && return 0
        sleep 2
        elapsed=$((elapsed + 2))
    done
    return 1
}

_imagies_force_unload() {
    local base_url="$1"
    local _try
    for _try in 1 2 3; do
        _imagies_control "${base_url}${IMAGIES_ENGINE_PATH}/active" DELETE 10 >/dev/null 2>&1
        _imagies_wait_idle "$base_url" 10
        _imagies_control "${base_url}${IMAGIES_ENGINE_PATH}/model" DELETE 300 >/dev/null 2>&1
        local status loaded
        status=$(_imagies_get "${base_url}${IMAGIES_ENGINE_PATH}" 10)
        loaded=$(echo "$status" | python3 -c "import sys,json; print(json.load(sys.stdin)['loaded'])" 2>/dev/null)
        [ "$loaded" = "False" ] && return 0
        sleep 2
    done
    return 1
}

# ── shared test logic (called with variant-specific vars) ──────────────────────

_imagies_test_model_registered() {
    local default_model="$1" label="$2"
    local models
    models=$(get "$BASE_URL/models")
    assert_contains "$models" "\"$default_model\"" \
        "$label model $default_model registered in LiteLLM" || return 1
    echo "OK: ${label}_model_registered ($default_model)"
}

_imagies_test_server_health() {
    local base_url="$1" label="$2"
    local out
    out=$(_imagies_get "$base_url/healthz")
    assert_not_empty "$out" "$label wrapper health responds" || return 1
    assert_contains "$out" '"ok"' "$label wrapper health returns ok" || return 1
    echo "OK: ${label}_server_health"
}

_imagies_test_models_list() {
    local base_url="$1" label="$2"
    shift 2
    local expected_models=("$@")

    local out
    out=$(_imagies_get "$base_url/v1/models")
    assert_not_empty "$out" "$label v1/models responds" || return 1

    for m in "${expected_models[@]}"; do
        assert_contains "$out" "\"$m\"" "$label models list contains $m" || return 1
    done
    echo "OK: ${label}_models_list"
}

_imagies_test_status() {
    local base_url="$1" label="$2"
    local out
    out=$(_imagies_get "${base_url}${IMAGIES_ENGINE_PATH}")
    assert_not_empty "$out" "$label status responds" || return 1
    assert_contains "$out" '"idle_timeout_seconds"' "$label status has idle_timeout" || return 1
    assert_contains "$out" '"loaded"' "$label status has loaded field" || return 1
    assert_contains "$out" '"generating"' "$label status has generating field" || return 1
    assert_contains "$out" '"models"' "$label status has models field" || return 1
    echo "OK: ${label}_status"
}

_imagies_test_unload() {
    local base_url="$1" label="$2"
    _imagies_force_unload "$base_url"
    local status_out loaded
    status_out=$(_imagies_get "${base_url}${IMAGIES_ENGINE_PATH}")
    loaded=$(echo "$status_out" | python3 -c "import sys,json; print(json.load(sys.stdin)['loaded'])" 2>/dev/null)
    assert_eq "$loaded" "False" "$label ctx unloaded" || return 1
    echo "OK: ${label}_unload"
}

_imagies_test_double_unload() {
    local base_url="$1" label="$2"
    _imagies_force_unload "$base_url"
    local out
    out=$(_imagies_control "${base_url}${IMAGIES_ENGINE_PATH}/model" DELETE 300)
    assert_eq "$out" "204" "$label double unload idempotent" || return 1
    echo "OK: ${label}_double_unload"
}

_imagies_test_auto_load_on_generate() {
    local base_url="$1" default_model="$2" label="$3"
    _imagies_force_unload "$base_url"
    # drain any orphaned requests from previous runs
    sleep 3
    _imagies_force_unload "$base_url"

    local status_before loaded_before
    status_before=$(_imagies_get "${base_url}${IMAGIES_ENGINE_PATH}")
    loaded_before=$(echo "$status_before" | python3 -c "import sys,json; print(json.load(sys.stdin)['loaded'])" 2>/dev/null)
    assert_eq "$loaded_before" "False" "$label starts unloaded" || return 1

    # Call the wrapper directly (not through LiteLLM) to avoid router retry storms
    # Retry once on transient errors (BAD_GATEWAY from orphaned requests killing sd-server)
    local out _gen_try
    for _gen_try in 1 2; do
        out=$(_imagies_generate_direct "$base_url" "$default_model" 600)
        _imagies_wait_idle "$base_url" 120
        if echo "$out" | grep -qi "BAD_GATEWAY"; then
            echo "  WARN: $label got BAD_GATEWAY (attempt $_gen_try), retrying..."
            _imagies_force_unload "$base_url"
            sleep 2
            continue
        fi
        break
    done

    if echo "$out" | grep -qi "\"error\""; then
        echo "  FAIL: $label generation error: $(echo "$out" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("error",{}).get("message",d.get("error","?")))' 2>/dev/null)"
        return 1
    fi

    assert_contains "$out" '"b64_json"' "$label response contains b64_json" || return 1
    assert_contains "$out" '"data"' "$label response contains data array" || return 1

    local status_after loaded_after _try
    for _try in 1 2 3 4 5; do
        status_after=$(_imagies_get "${base_url}${IMAGIES_ENGINE_PATH}" 30)
        loaded_after=$(echo "$status_after" | python3 -c "import sys,json; print(json.load(sys.stdin)['loaded'])" 2>/dev/null)
        [ "$loaded_after" = "True" ] && break
        sleep 2
    done
    assert_eq "$loaded_after" "True" "$label ctx loaded after generation" || return 1
    echo "OK: ${label}_auto_load_on_generate"
}

_imagies_test_image_generation() {
    local base_url="$1" default_model="$2" label="$3"

    _imagies_wait_idle "$base_url" 120
    local out
    out=$(_imagies_generate_direct "$base_url" "$default_model" 600)
    _imagies_wait_idle "$base_url" 120

    if echo "$out" | grep -qi "\"error\""; then
        echo "  FAIL: $label generation error: $(echo "$out" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("error",{}).get("message",d.get("error","?")))' 2>/dev/null)"
        return 1
    fi

    assert_contains "$out" '"b64_json"' "$label response has b64_json" || return 1

    local b64_len
    b64_len=$(echo "$out" | python3 -c "
import sys, json
d = json.load(sys.stdin)
data = d.get('data', [])
if data:
    print(len(data[0].get('b64_json', '')))
else:
    print(0)
" 2>/dev/null)

    if [ "${b64_len:-0}" -lt 1000 ]; then
        echo "  FAIL: $label b64_json too short ($b64_len chars)"
        return 1
    fi
    echo "  OK: b64_json length=$b64_len"
    echo "OK: ${label}_image_generation"
}

_imagies_test_model_swap() {
    local base_url="$1" alt_model="$2" label="$3"

    _imagies_wait_idle "$base_url" 120
    local out
    out=$(_imagies_generate_direct "$base_url" "$alt_model" 600)
    _imagies_wait_idle "$base_url" 120

    if echo "$out" | grep -qi "\"error\""; then
        echo "  FAIL: $label swap error: $(echo "$out" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("error",{}).get("message",d.get("error","?")))' 2>/dev/null)"
        return 1
    fi

    assert_contains "$out" '"b64_json"' "$label swap response has b64_json" || return 1
    echo "OK: ${label}_model_swap"
}

_imagies_test_double_load() {
    local base_url="$1" label="$2" default_model="$3"
    local out
    out=$(_imagies_control "${base_url}${IMAGIES_ENGINE_PATH}/model" PUT 300 "$default_model")
    assert_not_empty "$out" "$label load responds" || return 1

    local out2
    out2=$(_imagies_control "${base_url}${IMAGIES_ENGINE_PATH}/model" PUT 60 "$default_model")
    assert_eq "$out2" "204" "$label double load idempotent" || return 1
    echo "OK: ${label}_double_load"
}

_imagies_test_cleanup_unload() {
    local base_url="$1" label="$2"
    _imagies_force_unload "$base_url"

    local status_out loaded
    status_out=$(_imagies_get "${base_url}${IMAGIES_ENGINE_PATH}")
    loaded=$(echo "$status_out" | python3 -c "import sys,json; print(json.load(sys.stdin)['loaded'])" 2>/dev/null)
    assert_eq "$loaded" "False" "$label ctx unloaded after cleanup" || return 1
    echo "OK: ${label}_cleanup_unload"
}

# ── CPU variant ────────────────────────────────────────────────────────────────

if [ "${IMAGIES:-}" = "1" ]; then
IMAGIES_CPU_URL="http://imagies:7234"
IMAGIES_CPU_PREFIX="local-imagies-cpu-"
IMAGIES_CPU_DEFAULT="${IMAGIES_CPU_PREFIX}sd-turbo"
IMAGIES_CPU_ALT="${IMAGIES_CPU_PREFIX}sdxl-turbo"
IMAGIES_CPU_MODELS=(
    "${IMAGIES_CPU_PREFIX}sdxl-turbo"
    "${IMAGIES_CPU_PREFIX}sd-turbo"
)

test_imagies_cpu_model_registered()      { _imagies_test_model_registered "$IMAGIES_CPU_DEFAULT" "imagies-cpu"; }
test_imagies_cpu_server_health()         { _imagies_test_server_health "$IMAGIES_CPU_URL" "imagies-cpu"; }
test_imagies_cpu_models_list()           { _imagies_test_models_list "$IMAGIES_CPU_URL" "imagies-cpu" "${IMAGIES_CPU_MODELS[@]}"; }
test_imagies_cpu_status()                { _imagies_test_status "$IMAGIES_CPU_URL" "imagies-cpu"; }
test_imagies_cpu_unload()                { _imagies_test_unload "$IMAGIES_CPU_URL" "imagies-cpu"; }
test_imagies_cpu_double_unload()         { _imagies_test_double_unload "$IMAGIES_CPU_URL" "imagies-cpu"; }
test_imagies_cpu_auto_load_on_generate() { _imagies_test_auto_load_on_generate "$IMAGIES_CPU_URL" "$IMAGIES_CPU_DEFAULT" "imagies-cpu"; }
test_imagies_cpu_image_generation()      { _imagies_test_image_generation "$IMAGIES_CPU_URL" "$IMAGIES_CPU_DEFAULT" "imagies-cpu"; }
test_imagies_cpu_model_swap()            { _imagies_test_model_swap "$IMAGIES_CPU_URL" "$IMAGIES_CPU_ALT" "imagies-cpu"; }
test_imagies_cpu_double_load()           { _imagies_test_double_load "$IMAGIES_CPU_URL" "imagies-cpu" "$IMAGIES_CPU_DEFAULT"; }
test_imagies_cpu_cleanup_unload()        { _imagies_test_cleanup_unload "$IMAGIES_CPU_URL" "imagies-cpu"; }

ALL_TESTS+=(
    test_imagies_cpu_model_registered
    test_imagies_cpu_server_health
    test_imagies_cpu_models_list
    test_imagies_cpu_status
    test_imagies_cpu_unload
    test_imagies_cpu_double_unload
    test_imagies_cpu_auto_load_on_generate
    test_imagies_cpu_image_generation
    test_imagies_cpu_model_swap
    test_imagies_cpu_double_load
    test_imagies_cpu_cleanup_unload
)

fi

# ── CUDA variant (only when IMAGIES_CUDA=1) ─────────────────────────────────────

if [ "${IMAGIES_CUDA:-}" = "1" ]; then

IMAGIES_CUDA_URL="http://imagies-cuda:7234"
IMAGIES_CUDA_PREFIX="local-imagies-cuda-"
IMAGIES_CUDA_DEFAULT="${IMAGIES_CUDA_PREFIX}sd-turbo"
IMAGIES_CUDA_ALT="${IMAGIES_CUDA_PREFIX}sdxl-turbo"
IMAGIES_CUDA_MODELS=(
    "${IMAGIES_CUDA_PREFIX}flux-schnell"
    "${IMAGIES_CUDA_PREFIX}sdxl-lightning"
    "${IMAGIES_CUDA_PREFIX}sdxl-turbo"
    "${IMAGIES_CUDA_PREFIX}sd-turbo"
    "${IMAGIES_CUDA_PREFIX}juggernaut-xi"
)

test_imagies_cuda_model_registered()      { _imagies_test_model_registered "$IMAGIES_CUDA_DEFAULT" "imagies-cuda"; }
test_imagies_cuda_server_health()         { _imagies_test_server_health "$IMAGIES_CUDA_URL" "imagies-cuda"; }
test_imagies_cuda_models_list()           { _imagies_test_models_list "$IMAGIES_CUDA_URL" "imagies-cuda" "${IMAGIES_CUDA_MODELS[@]}"; }
test_imagies_cuda_status()                { _imagies_test_status "$IMAGIES_CUDA_URL" "imagies-cuda"; }
test_imagies_cuda_unload()                { _imagies_test_unload "$IMAGIES_CUDA_URL" "imagies-cuda"; }
test_imagies_cuda_double_unload()         { _imagies_test_double_unload "$IMAGIES_CUDA_URL" "imagies-cuda"; }
test_imagies_cuda_auto_load_on_generate() { _imagies_test_auto_load_on_generate "$IMAGIES_CUDA_URL" "$IMAGIES_CUDA_DEFAULT" "imagies-cuda"; }
test_imagies_cuda_image_generation()      { _imagies_test_image_generation "$IMAGIES_CUDA_URL" "$IMAGIES_CUDA_DEFAULT" "imagies-cuda"; }
test_imagies_cuda_model_swap()            { _imagies_test_model_swap "$IMAGIES_CUDA_URL" "$IMAGIES_CUDA_ALT" "imagies-cuda"; }
test_imagies_cuda_double_load()           { _imagies_test_double_load "$IMAGIES_CUDA_URL" "imagies-cuda" "$IMAGIES_CUDA_DEFAULT"; }
test_imagies_cuda_cleanup_unload()        { _imagies_test_cleanup_unload "$IMAGIES_CUDA_URL" "imagies-cuda"; }

ALL_TESTS+=(
    test_imagies_cuda_model_registered
    test_imagies_cuda_server_health
    test_imagies_cuda_models_list
    test_imagies_cuda_status
    test_imagies_cuda_unload
    test_imagies_cuda_double_unload
    test_imagies_cuda_auto_load_on_generate
    test_imagies_cuda_image_generation
    test_imagies_cuda_model_swap
    test_imagies_cuda_double_load
    test_imagies_cuda_cleanup_unload
)

fi
