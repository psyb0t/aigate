"""Resource manager MCP tests: group mapping and lock lifetime per tool call.

Run through tests/unit/run.sh. The competing-group unloads target service
hostnames that do not exist on the test network, so they fail fast and are
logged, as they would be for a disabled service.
"""

import os
import json
import unittest
from unittest.mock import AsyncMock, patch

import redis.asyncio as aioredis
import httpx

os.environ.setdefault("RESOURCE_LOCK_REDIS_HOST", os.environ["TEST_REDIS_HOST"])
os.environ.setdefault("RESOURCE_LOCK_REDIS_USERNAME", "litellm")
os.environ.setdefault(
    "RESOURCE_LOCK_REDIS_PASSWORD", os.environ["TEST_LITELLM_REDIS_PASSWORD"]
)

import hardware_lock  # noqa: E402
import resource_manager as rm  # noqa: E402
from hardware_lock import HardwareLocks  # noqa: E402
from litellm.proxy._experimental.mcp_server.mcp_server_manager import (  # noqa: E402
    MCPServerManager,
)

CUDA_KEY = HardwareLocks.key("CUDA")
CPU_KEY = HardwareLocks.key("CPU")


class ToolFailed(Exception):
    """Raised by the fake MCP tool to simulate a failing tool call."""


async def _is_held(client: aioredis.Redis, key: str) -> bool:
    # GET, not EXISTS: the litellm ACL user may only run the lock's commands.
    return await client.get(key) is not None


class MCPGroupTest(unittest.TestCase):
    def test_imagies_aliases_route_to_the_matching_service(self) -> None:
        for device, service in (("cpu", "imagies"), ("cuda", "imagies-cuda")):
            with self.subTest(device=device):
                model = f"local-imagies-{device}-sd-turbo"
                group = rm._get_group(model)
                self.assertEqual(group, f"{device}-img")
                self.assertEqual(rm._imagies_url_for(model, group), f"http://{service}:7234")

    def test_ollama_cache_groups_share_cuda_hardware(self) -> None:
        cases = [
            ("local-ollama-cuda-llama3.2-3b", "cuda-llm"),
            ("local-ollama-cuda-qwen3-abliterated-16b", "cuda-llm"),
        ]
        for model, expected in cases:
            with self.subTest(model=model):
                self.assertEqual(rm._get_group(model), expected)
                self.assertEqual(rm._get_hw(expected), "CUDA")

    def test_inference_tools_map_to_hardware_groups(self) -> None:
        cases = [
            ("predictalot_cuda", "forecast_univariate_chronos_2", "cuda-predictalot"),
            ("predictalot", "forecast_univariate_chronos_2", "cpu-predictalot"),
            ("mcp_tools", "upscale_image", "cpu-img"),
            ("mcp_tools", "upscale_image_cuda", "cuda-img"),
            ("mcp-tools", "upscale_image_cuda", "cuda-img"),
        ]
        for server, tool, want in cases:
            with self.subTest(server=server, tool=tool):
                self.assertEqual(rm._mcp_group(server, tool), want)

    def test_admin_and_unknown_calls_skip_the_lock(self) -> None:
        cases = [
            ("decidealot_cuda", "list_models"),
            ("decidealot_cuda", "unload_models"),
            ("decidealot_cuda", "system_one"),
            ("decidealot", "system_one_batch"),
            ("predictalot_cuda", "list_univariate_models"),
            ("predictalot_cuda", "get_model_info"),
            ("audiolla_cuda", "transcribe"),
            ("mcp_tools", "generate_image"),
            ("mcp_tools", "search_web"),
            (None, "system_one"),
            ("", "system_one"),
        ]
        for server, tool in cases:
            with self.subTest(server=server, tool=tool):
                self.assertIsNone(rm._mcp_group(server, tool))

    def test_qwen3_encoder_maps_to_the_cuda_llamacpp_group(self) -> None:
        self.assertEqual(
            rm._get_group("local-llamacpp-cuda-qwen3-8b"),
            "cuda-llamacpp",
        )


class ImagiesEngineControlTest(unittest.IsolatedAsyncioTestCase):
    async def test_preload_calls_the_engine_route_with_full_model_id(self) -> None:
        base = "http://imagies:7234"
        model_id = "local-imagies-cpu-sd-turbo"
        for status in (204, 404, 405, 503):
            with self.subTest(status=status):
                requests = []

                def handle(request):
                    requests.append(request)
                    return httpx.Response(status if len(requests) == 1 else 200)

                client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
                with patch.object(rm.httpx, "AsyncClient", return_value=client):
                    await rm._preload_imagies(base, model_id)
                self.assertEqual(requests[0].method, "PUT")
                self.assertEqual(requests[0].url.path, "/v1/generation/engines/sdcpp/model")
                self.assertEqual(json.loads(requests[0].content), {"model": model_id})
                self.assertEqual(len(requests), 1)


    async def test_unload_prefers_bulk_and_falls_back_only_when_missing(self) -> None:
        base = "http://imagies:7234"
        for status in (200, 404, 405, 409, 503):
            with self.subTest(status=status):
                requests = []

                def handle(request):
                    requests.append((request.method, request.url.path))
                    return httpx.Response(status if len(requests) == 1 else 204)

                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                    response = await rm._unload_imagies_model(client, base)
                expected_requests = [("POST", "/v1/unload")]
                if status in (404, 405):
                    expected_requests.append(("DELETE", "/v1/generation/engines/sdcpp/model"))
                self.assertEqual(requests, expected_requests)
                self.assertEqual(response.status_code, 204 if len(requests) == 2 else status)


class MediaBulkUnloadTest(unittest.IsolatedAsyncioTestCase):
    async def test_talkies_falls_back_to_legacy_bulk_with_bearer_auth(self) -> None:
        base = "http://talkies:8000"
        for status, paths in (
            (200, ["/v1/unload"]),
            (409, ["/v1/unload"]),
            (404, ["/v1/unload", "/unload"]),
            (405, ["/v1/unload", "/unload"]),
        ):
            with self.subTest(status=status):
                requests = []

                def handle(request):
                    requests.append(request)
                    first = len(requests) == 1
                    return httpx.Response(status if first else 200, json={"unloaded": []})

                client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
                with patch.object(rm.httpx, "AsyncClient", return_value=client):
                    handled = await rm._unload_via_bulk(
                        base, "cpu-talkies", "test-token", legacy_path="/unload",
                    )
                self.assertTrue(handled)
                self.assertEqual([request.url.path for request in requests], paths)
                for request in requests:
                    self.assertEqual(request.headers["Authorization"], "Bearer test-token")


class LlamacppUnloadTest(unittest.IsolatedAsyncioTestCase):
    async def test_ollama_unloads_models_on_the_selected_server(self) -> None:
        for base in ("http://ollama-cuda:11434",):
            with self.subTest(base=base):
                calls = []

                def handle(request):
                    calls.append(request)
                    if request.method == "GET":
                        return httpx.Response(
                            200, json={"models": [{"name": "example:latest"}]}
                        )
                    return httpx.Response(200, json={"done": True})

                client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
                with patch.object(rm.httpx, "AsyncClient", return_value=client):
                    await rm._unload_cuda_ollama(base, "cuda-llm")
                self.assertEqual(
                    [str(call.url) for call in calls],
                    [f"{base}/api/ps", f"{base}/api/generate"],
                )
                self.assertEqual(
                    json.loads(calls[1].content),
                    {"model": "example:latest", "keep_alive": 0, "stream": False},
                )

    async def test_ollama_unload_http_errors_are_not_success(self) -> None:
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(500))
        )
        with patch.object(rm.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(httpx.HTTPStatusError):
                await rm._unload_cuda_ollama("http://ollama-cuda:11434", "cuda-llm")

    async def test_cuda_unload_requests_qwen3_encoder_eviction(self) -> None:
        calls: list[tuple[str, str, list[str]]] = []
        saved_unload = rm._unload_via_api_ps

        async def fake_unload(
            base_url: str,
            group: str,
            model_ids: list[str],
            auth_token: str = "",
        ) -> None:
            self.assertEqual(auth_token, "")
            calls.append((base_url, group, model_ids))

        self.addCleanup(setattr, rm, "_unload_via_api_ps", saved_unload)
        rm._unload_via_api_ps = fake_unload

        await rm._unload_cuda_llamacpp()

        self.assertEqual(
            calls,
            [
                (
                    "http://llamacpp-cuda:8000",
                    "cuda-llamacpp",
                    ["surya-ocr-2", "qwen3-8b"],
                )
            ],
        )


class MCPLockLifetimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_ollama_evicts_competing_cuda_services(self) -> None:
        cases = [
            ("local-ollama-cuda-qwen3-abliterated-16b", "cuda-llm", "cuda-img"),
        ]
        for model, own_group, competing_group in cases:
            with self.subTest(model=model):
                unloads = {group: AsyncMock() for group in rm._UNLOAD_FNS}
                with patch.dict(rm._UNLOAD_FNS, unloads):
                    await rm.proxy_handler_instance.async_pre_call_hook(
                        None, None, {"model": model}, "completion"
                    )
                    try:
                        self.assertTrue(await _is_held(self.inspect, CUDA_KEY))
                        unloads[competing_group].assert_awaited_once()
                        unloads[own_group].assert_not_awaited()
                    finally:
                        await rm._release_held_lock({})
                    self.assertFalse(await _is_held(self.inspect, CUDA_KEY))

    async def asyncSetUp(self) -> None:
        self.inspect = aioredis.Redis(
            host=os.environ["TEST_REDIS_HOST"],
            username="litellm",
            password=os.environ["TEST_LITELLM_REDIS_PASSWORD"],
            decode_responses=True,
        )
        await self.inspect.delete(CUDA_KEY, CPU_KEY)
        self._saved_call_tool = MCPServerManager.call_tool
        self.addCleanup(setattr, MCPServerManager, "call_tool", self._saved_call_tool)
        # Each test runs on its own event loop. The process-wide lock client
        # must be rebuilt on this loop, as one LiteLLM worker would build it.
        hardware_lock._locks = None

    async def asyncTearDown(self) -> None:
        await self.inspect.delete(CUDA_KEY, CPU_KEY)
        await self.inspect.aclose()
        if hardware_lock._locks is not None:
            await hardware_lock._locks._client.aclose()
            hardware_lock._locks = None

    def _install_tool(self, outcome: str) -> list:
        """Replace the real call_tool with one that runs the pre-call hook the
        way LiteLLM does, records which locks were held, then finishes with
        the given outcome. The resource manager patch then wraps it."""
        seen: list = []
        inspect = self.inspect

        async def fake_call_tool(self, server_name, name, *args, **kwargs):
            await rm.proxy_handler_instance.async_pre_call_hook(
                None, None, {rm._MCP_TOOL_NAME_KEY: name}, rm._MCP_CALL_TYPE
            )
            seen.append(
                (await _is_held(inspect, CUDA_KEY), await _is_held(inspect, CPU_KEY))
            )
            if outcome == "error":
                raise ToolFailed("tool failed")
            return "ok"

        MCPServerManager.call_tool = fake_call_tool
        rm._patch_mcp_call_tool()
        return seen

    async def test_cuda_inference_tool_holds_cuda_lock_until_it_returns(self) -> None:
        seen = self._install_tool("ok")
        result = await MCPServerManager.call_tool(
            object(), "predictalot_cuda", "forecast_univariate_chronos_2", {}
        )
        self.assertEqual(result, "ok")
        self.assertEqual(seen, [(True, False)])
        self.assertFalse(await _is_held(self.inspect, CUDA_KEY))

    async def test_lock_is_released_when_the_tool_fails(self) -> None:
        seen = self._install_tool("error")
        with self.assertRaises(ToolFailed):
            await MCPServerManager.call_tool(
                object(), "predictalot", "forecast_univariate_chronos_2", {}
            )
        self.assertEqual(seen, [(False, True)])
        self.assertFalse(await _is_held(self.inspect, CPU_KEY))

    async def test_admin_tool_takes_no_lock(self) -> None:
        seen = self._install_tool("ok")
        await MCPServerManager.call_tool(
            object(), "decidealot_cuda", "unload_models", {}
        )
        self.assertEqual(seen, [(False, False)])

    async def test_decidealot_inference_has_no_recursive_outer_lock(self) -> None:
        seen = self._install_tool("ok")
        await MCPServerManager.call_tool(object(), "decidealot_cuda", "system_one", {})
        self.assertEqual(seen, [(False, False)])


if __name__ == "__main__":
    unittest.main()
