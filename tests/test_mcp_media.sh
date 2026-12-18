#!/bin/bash

_MCP_ACCEPT="Accept: application/json, text/event-stream"

_mcp_call_tool() {
    local tool_name="$1" args_json="$2"
    local response
    response=$(curl -s -X POST "$BASE_URL/mcp/" \
        -H "Content-Type: application/json" \
        -H "$AUTH_HEADER" \
        -H "$_MCP_ACCEPT" \
        -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"$tool_name\",\"arguments\":$args_json}}")
    echo "$response" | grep "^data:" | head -1 | sed 's/^data: //'
}

_mcp_tool_description() {
    local tool_name="$1"
    local tools_json
    tools_json=$(_mcp_tools_list)
    echo "$tools_json" | python3 -c "
import sys, json
data = json.load(sys.stdin)
tools = data.get('result', {}).get('tools', [])
for t in tools:
    if t['name'] == '$tool_name':
        print(t.get('description', ''))
        break
" 2>/dev/null
}

# ── MCP media tools present ───────────────────────────────────────────────

_has_image_providers() {
    [ "${HUGGINGFACE:-}" = "1" ] || [ "${OPENAI:-}" = "1" ] || [ "${IMAGIES:-}" = "1" ] || [ "${IMAGIES_CUDA:-}" = "1" ]
}

_has_tts_providers() {
    [ "${TALKIES:-}" = "1" ] || [ "${TALKIES_CUDA:-}" = "1" ] || [ "${OPENAI:-}" = "1" ]
}

test_mcp_media_tools_present() {
    local tools_json
    tools_json=$(_mcp_tools_list)
    assert_not_empty "$tools_json" "mcp tools response" || return 1

    if _has_image_providers; then
        assert_contains "$tools_json" '"mcp_tools-generate_image"' \
            "generate_image tool present (image providers enabled)" || return 1
    else
        assert_not_contains "$tools_json" '"mcp_tools-generate_image"' \
            "generate_image tool absent (no image providers)" || return 1
    fi

    if _has_tts_providers; then
        assert_contains "$tools_json" '"mcp_tools-generate_tts"' \
            "generate_tts tool present (TTS providers enabled)" || return 1
    else
        assert_not_contains "$tools_json" '"mcp_tools-generate_tts"' \
            "generate_tts tool absent (no TTS providers)" || return 1
    fi

    echo "OK: mcp_media_tools_present"
}

# ── Tool descriptions list available models ───────────────────────────────

test_mcp_media_tool_descriptions() {
    if _has_image_providers; then
        local img_desc
        img_desc=$(_mcp_tool_description "mcp_tools-generate_image")
        assert_not_empty "$img_desc" "generate_image has description" || return 1

        if [ "${HUGGINGFACE:-}" = "1" ]; then
            assert_contains "$img_desc" "hf-flux-schnell" \
                "image description lists hf-flux-schnell (HUGGINGFACE=1)" || return 1
        fi
        if [ "${OPENAI:-}" = "1" ]; then
            assert_contains "$img_desc" "openai-dall-e-3" \
                "image description lists openai-dall-e-3 (OPENAI=1)" || return 1
        fi
        if [ "${IMAGIES:-}" = "1" ]; then
            assert_contains "$img_desc" "local-imagies-cpu-sd-turbo" \
                "image description lists local-imagies-cpu-sd-turbo (IMAGIES=1)" || return 1
        fi
        if [ "${IMAGIES_CUDA:-}" = "1" ]; then
            assert_contains "$img_desc" "local-imagies-cuda-sd-turbo" \
                "image description lists local-imagies-cuda-sd-turbo (IMAGIES_CUDA=1)" || return 1
        fi
    fi

    if _has_tts_providers; then
        local tts_desc
        tts_desc=$(_mcp_tool_description "mcp_tools-generate_tts")
        assert_not_empty "$tts_desc" "generate_tts has description" || return 1

        if [ "${TALKIES:-}" = "1" ]; then
            assert_contains "$tts_desc" "local-talkies-kokoro-tts" \
                "tts description lists kokoro (TALKIES=1)" || return 1
        fi
        if [ "${TALKIES_CUDA:-}" = "1" ]; then
            assert_contains "$tts_desc" "local-talkies-cuda-kokoro-tts" \
                "tts description lists kokoro-cuda (TALKIES_CUDA=1)" || return 1
        fi
        if [ "${TALKIES_CUDA:-}" = "1" ]; then
            assert_contains "$tts_desc" "local-talkies-cuda-qwen3-tts" \
                "tts description lists talkies-cuda Qwen3-TTS (TALKIES_CUDA=1)" || return 1
        fi
        if [ "${OPENAI:-}" = "1" ]; then
            assert_contains "$tts_desc" "openai-tts-1" \
                "tts description lists openai-tts-1 (OPENAI=1)" || return 1
        fi
    fi

    echo "OK: mcp_media_tool_descriptions"
}

# ── Image generation with bad model ───────────────────────────────────────

test_mcp_media_image_bad_model() {
    if ! _has_image_providers; then
        echo "  SKIP: no image providers enabled"
        echo "OK: mcp_media_image_bad_model (skipped)"
        return 0
    fi

    local result
    result=$(_mcp_call_tool "mcp_tools-generate_image" \
        '{"prompt":"test","model":"nonexistent-model-xyz"}')
    assert_not_empty "$result" "got response for bad model" || return 1
    assert_contains "$result" "nonexistent-model-xyz" \
        "error mentions the bad model name" || return 1

    echo "OK: mcp_media_image_bad_model"
}

# ── TTS with bad model ───────────────────────────────────────────────────

test_mcp_media_tts_bad_model() {
    if ! _has_tts_providers; then
        echo "  SKIP: no TTS providers enabled"
        echo "OK: mcp_media_tts_bad_model (skipped)"
        return 0
    fi

    local result
    result=$(_mcp_call_tool "mcp_tools-generate_tts" \
        '{"text":"test","model":"nonexistent-tts-xyz"}')
    assert_not_empty "$result" "got response for bad model" || return 1
    assert_contains "$result" "nonexistent-tts-xyz" \
        "error mentions the bad model name" || return 1

    echo "OK: mcp_media_tts_bad_model"
}

# ── Image generation (actual call) ───────────────────────────────────────

test_mcp_media_generate_image() {
    if ! _has_image_providers; then
        echo "  SKIP: no image providers enabled"
        echo "OK: mcp_media_generate_image (skipped)"
        return 0
    fi

    local result
    result=$(_mcp_call_tool "mcp_tools-generate_image" \
        '{"prompt":"a solid red square on white background"}')
    assert_not_empty "$result" "got image response" || return 1

    local valid
    valid=$(echo "$result" | python3 -c "
import sys, json
data = json.load(sys.stdin)
content = data.get('result', {}).get('content', [])
for c in content:
    if c.get('type') != 'text':
        continue
    inner = json.loads(c['text'])
    if inner.get('prompt') and (inner.get('url') or inner.get('urls')):
        print('yes')
        sys.exit()
print('no')
" 2>/dev/null)
    assert_eq "$valid" "yes" \
        "response contains JSON with prompt and url" || return 1

    echo "OK: mcp_media_generate_image"
}

# ── Image generation via imagies-cuda (through LiteLLM + resource manager) ─

test_mcp_media_generate_image_imagies_cuda() {
    if [ "${IMAGIES_CUDA:-}" != "1" ]; then
        echo "  SKIP: IMAGIES_CUDA not enabled"
        echo "OK: mcp_media_generate_image_imagies_cuda (skipped)"
        return 0
    fi

    local result
    result=$(_mcp_call_tool "mcp_tools-generate_image" \
        '{"prompt":"a solid blue circle on white background","model":"local-imagies-cuda-sd-turbo","size":"512x512"}')
    assert_not_empty "$result" "got imagies-cuda image response" || return 1

    local valid
    valid=$(echo "$result" | python3 -c "
import sys, json
data = json.load(sys.stdin)
content = data.get('result', {}).get('content', [])
for c in content:
    if c.get('type') != 'text':
        continue
    inner = json.loads(c['text'])
    if inner.get('prompt') and inner.get('model') == 'local-imagies-cuda-sd-turbo' and (inner.get('url') or inner.get('urls')):
        print('yes')
        sys.exit()
print('no')
" 2>/dev/null)
    assert_eq "$valid" "yes" \
        "imagies-cuda response has prompt, correct model, and url" || return 1

    echo "OK: mcp_media_generate_image_imagies_cuda"
}

# ── TTS generation (actual call) ─────────────────────────────────────────

test_mcp_media_generate_tts() {
    if ! _has_tts_providers; then
        echo "  SKIP: no TTS providers enabled"
        echo "OK: mcp_media_generate_tts (skipped)"
        return 0
    fi

    local result
    result=$(_mcp_call_tool "mcp_tools-generate_tts" \
        '{"text":"hello world"}')
    assert_not_empty "$result" "got tts response" || return 1

    local valid
    valid=$(echo "$result" | python3 -c "
import sys, json
data = json.load(sys.stdin)
content = data.get('result', {}).get('content', [])
for c in content:
    if c.get('type') != 'text':
        continue
    inner = json.loads(c['text'])
    if inner.get('text') and inner.get('url') and inner.get('voice'):
        print('yes')
        sys.exit()
print('no')
" 2>/dev/null)
    assert_eq "$valid" "yes" "response contains JSON with text, voice, and url" || return 1

    echo "OK: mcp_media_generate_tts"
}

# ── E2E: LLM → tool_call → MCP image gen → LLM response ────────────────

test_mcp_media_e2e_llm_image_gen() {
    if [ "${IMAGIES_CUDA:-}" != "1" ] || [ "${OLLAMA_CUDA:-}" != "1" ]; then
        echo "  SKIP: IMAGIES_CUDA + OLLAMA_CUDA not both enabled"
        echo "OK: mcp_media_e2e_llm_image_gen (skipped)"
        return 0
    fi

    local llm_model="local-ollama-cuda-qwen3-8b"
    local img_model="local-imagies-cuda-sd-turbo"

    # Step 1: Ask LLM to generate an image, forcing tool use
    local step1
    step1=$(curl -s -X POST "$BASE_URL/v1/chat/completions" \
        -H "Content-Type: application/json" \
        -H "$AUTH_HEADER" \
        -d "$(cat <<EOJSON
{
    "model": "$llm_model",
    "messages": [{"role":"user","content":"Generate an image of a red cat using the $img_model model. Use the generate_image tool."}],
    "tools": [{
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "Generate an image from a text prompt",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type":"string","description":"image description"},
                    "model": {"type":"string"},
                    "size": {"type":"string","default":"512x512"}
                },
                "required": ["prompt"]
            }
        }
    }],
    "tool_choice": {"type":"function","function":{"name":"generate_image"}},
    "extra_body": {"chat_template_kwargs": {"enable_thinking": false}}
}
EOJSON
)")
    assert_not_empty "$step1" "step1: LLM responded" || return 1

    # Extract tool call
    local tool_call_id tool_args
    tool_call_id=$(echo "$step1" | python3 -c "
import sys, json
data = json.load(sys.stdin)
tc = data['choices'][0]['message'].get('tool_calls', [])
print(tc[0]['id'] if tc else '')
" 2>/dev/null)
    assert_not_empty "$tool_call_id" "step1: LLM returned tool_call" || return 1

    tool_args=$(echo "$step1" | python3 -c "
import sys, json
data = json.load(sys.stdin)
tc = data['choices'][0]['message']['tool_calls'][0]
print(tc['function']['arguments'])
" 2>/dev/null)
    assert_not_empty "$tool_args" "step1: tool_call has arguments" || return 1
    echo "  OK: step1: LLM wants to call generate_image with: $tool_args"

    # Step 2: Execute the tool via MCP
    local mcp_result
    mcp_result=$(_mcp_call_tool "mcp_tools-generate_image" "$tool_args")
    assert_not_empty "$mcp_result" "step2: MCP returned result" || return 1

    # Extract the text content from MCP response
    local tool_output
    tool_output=$(echo "$mcp_result" | python3 -c "
import sys, json
data = json.load(sys.stdin)
content = data.get('result', {}).get('content', [])
for c in content:
    if c.get('type') == 'text':
        print(c['text'])
        break
" 2>/dev/null)
    assert_not_empty "$tool_output" "step2: MCP tool returned content" || return 1

    # Verify image was actually generated
    local has_url
    has_url=$(echo "$tool_output" | python3 -c "
import sys, json
d = json.load(sys.stdin)
print('yes' if d.get('url') or d.get('urls') else 'no')
" 2>/dev/null)
    assert_eq "$has_url" "yes" "step2: image has url" || return 1
    echo "  OK: step2: MCP generated image"

    # Step 3: Send tool result back to LLM, get final response
    local tmpfile
    tmpfile=$(mktemp)
    python3 -c "
import json, sys

step1 = json.loads(sys.stdin.read())
assistant_msg = step1['choices'][0]['message']
clean_msg = {'role': assistant_msg['role']}
if assistant_msg.get('tool_calls'):
    clean_msg['tool_calls'] = assistant_msg['tool_calls']
if assistant_msg.get('content'):
    clean_msg['content'] = assistant_msg['content']

payload = {
    'model': '$llm_model',
    'messages': [
        {'role': 'user', 'content': 'Generate an image of a red cat using the $img_model model. Use the generate_image tool.'},
        clean_msg,
        {'role': 'tool', 'tool_call_id': '$tool_call_id', 'content': $(echo "$tool_output" | python3 -c "import sys,json; print(json.dumps(sys.stdin.read()))")}
    ]
}
print(json.dumps(payload))
" <<< "$step1" > "$tmpfile" 2>/dev/null

    local step3
    step3=$(curl -s -X POST "$BASE_URL/v1/chat/completions" \
        -H "Content-Type: application/json" \
        -H "$AUTH_HEADER" \
        -d @"$tmpfile")
    rm -f "$tmpfile"
    assert_not_empty "$step3" "step3: LLM responded to tool result" || return 1

    local final_content
    final_content=$(echo "$step3" | python3 -c "
import sys, json
data = json.load(sys.stdin)
msg = data.get('choices',[{}])[0].get('message',{})
# accept either content or tool_calls (some models echo tool results)
content = msg.get('content','') or ''
has_tool_calls = bool(msg.get('tool_calls'))
if content or has_tool_calls:
    print(content if content else '(tool_call response)')
" 2>/dev/null)
    assert_not_empty "$final_content" "step3: LLM gave final response" || return 1
    echo "  OK: step3: LLM final response: ${final_content:0:200}"

    echo "OK: mcp_media_e2e_llm_image_gen"
}

# ── Image upscaling (upscale_image / upscale_image_cuda) ─────────────────

readonly UPSCALE_DEFAULT_MODEL="realesrgan-x4plus"
readonly UPSCALERS_DISABLED="none"
readonly UPSCALE_FIXTURE_SIZE=32
# Four CPU tiles, which runs longer than LiteLLM's default MCP call timeout.
readonly UPSCALE_LONG_FIXTURE_SIZE=384

_upscale_enabled() {
    case "$1" in
        cpu) [ "${IMAGIES:-}" = "1" ] && [ "${IMAGIES_UPSCALERS:-$UPSCALE_DEFAULT_MODEL}" != "$UPSCALERS_DISABLED" ] ;;
        cuda) [ "${IMAGIES_CUDA:-}" = "1" ] && [ "${IMAGIES_CUDA_UPSCALERS:-$UPSCALE_DEFAULT_MODEL}" != "$UPSCALERS_DISABLED" ] ;;
        *) return 1 ;;
    esac
}

_upscale_tool() {
    if [ "$1" = "cuda" ]; then
        echo "mcp_tools-upscale_image_cuda"
    else
        echo "mcp_tools-upscale_image"
    fi
}

_upscale_service() {
    if [ "$1" = "cuda" ]; then
        echo "imagies-cuda"
    else
        echo "imagies"
    fi
}

# Writes a square RGB PNG of the given size without third-party libraries.
_upscale_write_fixture() {
    python3 -c '
import struct
import sys
import zlib

size = int(sys.argv[2])
rows = b"".join(
    b"\x00" + b"".join(
        bytes(((x * 7) % 256, (y * 5) % 256, (x * y) % 256)) for x in range(size)
    )
    for y in range(size)
)

def chunk(kind, data):
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

png = b"\x89PNG\r\n\x1a\n"
png += chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
png += chunk(b"IDAT", zlib.compress(rows))
png += chunk(b"IEND", b"")
with open(sys.argv[1], "wb") as handle:
    handle.write(png)
' "$1" "$2"
}

# Uploads the fixture and prints its public storage URL.
_upscale_upload_fixture() {
    local key="$1" size="${2:-$UPSCALE_FIXTURE_SIZE}" file
    file=$(mktemp)
    _upscale_write_fixture "$file" "$size" || { rm -f "$file"; return 1; }
    local code
    code=$(curl -s -o /dev/null -w "%{http_code}" -X PUT \
        "$BASE_URL/storage/uploads/$key" \
        -H "Authorization: Bearer $HYBRIDS3_UPLOADS_KEY" \
        -H "Content-Type: image/png" \
        --data-binary "@$file")
    rm -f "$file"
    [ "$code" = "200" ] || return 1
    local public
    public=$(docker compose -f "$WORKDIR/docker-compose.yml" exec -T mcp \
        printenv PUBLIC_BASE_URL 2>/dev/null)
    echo "${public%/}/storage/uploads/$key"
}

_upscale_delete_upload() {
    curl -s -o /dev/null -X DELETE \
        "$BASE_URL/storage/uploads/$1" \
        -H "Authorization: Bearer $HYBRIDS3_UPLOADS_KEY"
}

# Prints the inner JSON a tool call returned.
_upscale_payload() {
    python3 -c '
import json
import sys

data = json.load(sys.stdin)
for item in data.get("result", {}).get("content", []):
    if item.get("type") == "text":
        print(item["text"])
        break
' 2>/dev/null
}

_upscale_field() {
    python3 -c '
import json
import sys

value = json.load(sys.stdin).get(sys.argv[1], "")
print(value)
' "$1" 2>/dev/null
}

# Prints "<format> <width>x<height>" for a PNG or WebP in storage. Fetches
# through BASE_URL because the public storage URL may not resolve on the host.
_upscale_probe() {
    curl -sf "$BASE_URL/storage/${1##*/storage/}" | python3 -c '
import struct
import sys

data = sys.stdin.buffer.read()
if data[:8] == b"\x89PNG\r\n\x1a\n":
    width, height = struct.unpack(">II", data[16:24])
    print(f"png {width}x{height}")
elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
    kind = data[12:16]
    if kind == b"VP8 ":
        width, height = struct.unpack("<HH", data[26:30])
        print(f"webp {width & 0x3FFF}x{height & 0x3FFF}")
    elif kind == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        print(f"webp {(bits & 0x3FFF) + 1}x{((bits >> 14) & 0x3FFF) + 1}")
    elif kind == b"VP8X":
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        print(f"webp {width}x{height}")
else:
    print("unknown")
'
}

_upscale_staged_count() {
    docker compose -f "$WORKDIR/docker-compose.yml" exec -T "$1" \
        python -c 'import os; print(len(os.listdir("/data/images")))' 2>/dev/null
}

_test_upscale_tool_listed() {
    local device="$1" tool tools_json
    tool=$(_upscale_tool "$device")
    tools_json=$(_mcp_tools_list)
    if _upscale_enabled "$device"; then
        assert_contains "$tools_json" "\"$tool\"" "$tool listed" || return 1
        local description
        description=$(_mcp_tool_description "$tool")
        assert_contains "$description" "${UPSCALE_DEFAULT_MODEL}" \
            "$tool description names the default upscaler" || return 1
    else
        assert_not_contains "$tools_json" "\"$tool\"" "$tool absent" || return 1
    fi
    echo "OK: upscale_${device}_tool_listed"
}

_test_upscale_image() {
    local device="$1" args="$2" want_format="$3" want_size="$4"
    local fixture_size="${5:-$UPSCALE_FIXTURE_SIZE}"
    local tool service key source
    tool=$(_upscale_tool "$device")
    service=$(_upscale_service "$device")
    key="upscale-test-$device-$$-$(date +%s).png"
    source=$(_upscale_upload_fixture "$key" "$fixture_size")
    assert_not_empty "$source" "fixture uploaded" || return 1

    local result payload url
    result=$(_mcp_call_tool "$tool" "{\"image_url\":\"$source\"$args}")
    payload=$(echo "$result" | _upscale_payload)
    _upscale_delete_upload "$key"
    assert_not_empty "$payload" "$tool returned a payload" || return 1
    url=$(echo "$payload" | _upscale_field url)
    assert_not_empty "$url" "$tool returned a url: $payload" || return 1
    assert_eq "$(echo "$payload" | _upscale_field model)" "${UPSCALE_DEFAULT_MODEL}" \
        "$tool used the default upscaler" || return 1
    assert_eq "$(echo "$payload" | _upscale_field format)" "$want_format" \
        "$tool reports the format" || return 1
    assert_eq "$(_upscale_probe "$url")" "$want_format $want_size" \
        "stored result is a $want_size $want_format" || return 1
    assert_eq "$(_upscale_staged_count "$service")" "0" \
        "$service staging directory is empty" || return 1

    local result_key="${url##*/storage/}"
    curl -s -o /dev/null -X DELETE "$BASE_URL/storage/$result_key" \
        -H "Authorization: Bearer $HYBRIDS3_UPLOADS_KEY"
    echo "OK: upscale_${device}_image ${want_format} ${want_size}"
}

_test_upscale_rejects() {
    local device="$1" tool service key source
    tool=$(_upscale_tool "$device")
    service=$(_upscale_service "$device")
    key="upscale-reject-$device-$$-$(date +%s).png"
    source=$(_upscale_upload_fixture "$key")
    assert_not_empty "$source" "fixture uploaded" || return 1

    local cases=(
        "{\"image_url\":\"$source\",\"output_format\":\"bmp\"}|output_format"
        "{\"image_url\":\"$source\",\"model\":\"nonexistent-upscaler\"}|enabled: ${UPSCALE_DEFAULT_MODEL}"
        "{\"image_url\":\"$source\",\"scale\":5}|error"
        "{\"image_url\":\"ftp://example.com/a.png\"}|http or https"
        "{\"image_url\":\"http://litellm:4000/\"}|public address"
        "{\"image_url\":\"http://127.0.0.1/a.png\"}|public address"
        "{\"image_url\":\"http://unresolvable.invalid/a.png\"}|resolve"
    )
    local entry args want payload failed=0
    for entry in "${cases[@]}"; do
        args="${entry%|*}"
        want="${entry##*|}"
        payload=$(_mcp_call_tool "$tool" "$args" | _upscale_payload)
        assert_contains "$payload" "\"error\"" "$args returns an error" || failed=1
        assert_contains "$payload" "$want" "$args error mentions $want" || failed=1
        assert_not_contains "$payload" "\"url\"" "$args stores nothing" || failed=1
    done
    _upscale_delete_upload "$key"
    assert_eq "$(_upscale_staged_count "$service")" "0" \
        "$service staging directory is empty after failures" || return 1
    [ "$failed" = "0" ] || return 1
    echo "OK: upscale_${device}_rejects"
}

_skip_unless_upscale() {
    if ! _upscale_enabled "$1"; then
        echo "  SKIP: $1 upscaling not enabled"
        echo "OK: $2 (skipped)"
        return 1
    fi
}

test_mcp_upscale_cpu_tool_listed() { _test_upscale_tool_listed cpu; }
test_mcp_upscale_cuda_tool_listed() { _test_upscale_tool_listed cuda; }

test_mcp_upscale_cpu_image() {
    _skip_unless_upscale cpu mcp_upscale_cpu_image || return 0
    _test_upscale_image cpu "" png 128x128
}

test_mcp_upscale_cpu_long_running() {
    _skip_unless_upscale cpu mcp_upscale_cpu_long_running || return 0
    local want=$((UPSCALE_LONG_FIXTURE_SIZE * 4))
    _test_upscale_image cpu "" png "${want}x${want}" "$UPSCALE_LONG_FIXTURE_SIZE"
}

test_mcp_upscale_cpu_rejects() {
    _skip_unless_upscale cpu mcp_upscale_cpu_rejects || return 0
    _test_upscale_rejects cpu
}

test_mcp_upscale_cuda_image() {
    _skip_unless_upscale cuda mcp_upscale_cuda_image || return 0
    _test_upscale_image cuda "" png 128x128
}

test_mcp_upscale_cuda_scale_and_format() {
    _skip_unless_upscale cuda mcp_upscale_cuda_scale_and_format || return 0
    _test_upscale_image cuda ",\"scale\":2,\"output_format\":\"webp\",\"model\":\"${UPSCALE_DEFAULT_MODEL}\"" webp 64x64
}

test_mcp_upscale_cuda_rejects() {
    _skip_unless_upscale cuda mcp_upscale_cuda_rejects || return 0
    _test_upscale_rejects cuda
}

ALL_TESTS+=(
    test_mcp_media_tools_present
    test_mcp_media_tool_descriptions
    test_mcp_media_image_bad_model
    test_mcp_media_tts_bad_model
    test_mcp_media_generate_image
    test_mcp_media_generate_image_imagies_cuda
    test_mcp_media_generate_tts
    test_mcp_media_e2e_llm_image_gen
    test_mcp_upscale_cpu_tool_listed
    test_mcp_upscale_cuda_tool_listed
    test_mcp_upscale_cpu_image
    test_mcp_upscale_cpu_long_running
    test_mcp_upscale_cpu_rejects
    test_mcp_upscale_cuda_image
    test_mcp_upscale_cuda_scale_and_format
    test_mcp_upscale_cuda_rejects
)
