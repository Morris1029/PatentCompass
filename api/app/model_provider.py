"""Application configuration facade over framework-independent model gateways."""

from time import monotonic_ns

import httpx  # Kept here so existing controlled HTTP tests can patch the transport.

from patentcompass_core.generation import EmbeddingConfig, EmbeddingGateway, GenerationConfig, ResponsesGateway

from app.config import get_settings
from app.errors import AppError


def measured(ctx, stage, invoke, attempt=1):
    """Public telemetry contains timing boundaries and token counts, never model inputs."""
    trace = {"stage": stage, "attempt": attempt}
    ctx.emit("model.started", trace)
    # Comparable across prefork processes on the same host, even if its wall clock is adjusted.
    start = monotonic_ns() // 1000
    try:
        result = invoke()
    except AppError as error:
        ctx.emit("model.finished", {**trace, "error_code": error.code, "monotonic_start_us": start,
                                    "monotonic_end_us": monotonic_ns() // 1000})
        raise
    end = monotonic_ns() // 1000
    usage = {k: v for k, v in (result.get("usage") or {}).items() if k.endswith("_tokens") and isinstance(v, int)}
    ctx.emit("model.finished", {**trace, "usage": usage, "monotonic_start_us": start, "monotonic_end_us": end})
    return result


def _generation():
    settings = get_settings()
    return ResponsesGateway(GenerationConfig(settings.llm_base_url, settings.llm_api_key, settings.llm_model,
                                            settings.model_timeout, settings.llm_extra_body))


def chat(messages: list[dict], tools: list[dict] | None = None) -> dict:
    return _generation().chat(messages, tools)


def stream_chat(messages: list[dict], tools: list[dict] | None = None, on_delta=None) -> dict:
    return _generation().stream_chat(messages, tools, on_delta)


def embed(texts: list[str]) -> list[list[float]]:
    settings = get_settings()
    return EmbeddingGateway(EmbeddingConfig(settings.embedding_base_url, settings.embedding_api_key,
                                          settings.embedding_model, settings.model_timeout)).embed(texts)


def search_web(query: str) -> dict:
    return _generation().search_web(query)


def generate_image(prompt: str, size: str) -> dict:
    from app.errors import AppError
    from urllib.parse import urlsplit, urlunsplit
    settings = get_settings()
    base = settings.image_base_url or settings.llm_base_url
    key = settings.image_api_key or settings.llm_api_key
    if not base or not key or not settings.image_model:
        raise AppError(503, "IMAGE_MODEL_NOT_CONFIGURED", "尚未配置图像模型")
    parsed = urlsplit(base)
    native = bool(parsed.hostname and parsed.hostname.endswith(".aliyuncs.com"))
    if native:
        endpoint = urlunsplit((parsed.scheme, parsed.netloc, "/api/v1/services/aigc/multimodal-generation/generation", "", ""))
        payload = {"model": settings.image_model, "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
                   "parameters": {"size": size.replace("x", "*"), "n": 1}}
    else:
        endpoint = base.rstrip("/") + "/images/generations"
        payload = {"model": settings.image_model, "prompt": prompt, "size": size.replace("*", "x"), "n": 1}
    try:
        response = httpx.post(endpoint,
            headers={"Authorization": "Bearer " + key}, timeout=settings.image_timeout,
            json=payload)
        response.raise_for_status()
        result = response.json()
        url = (next(item["image"] for item in result["output"]["choices"][0]["message"]["content"] if "image" in item)
               if native else result["data"][0]["url"])
        if not isinstance(url, str):
            raise ValueError()
        return {"url": url, "model": settings.image_model, "prompt": prompt, "size": size,
                "usage": result.get("usage", {}), "purpose": "illustration"}
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, StopIteration) as error:
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
        raise AppError(502, "IMAGE_GENERATION_FAILED", "生图服务调用失败，请检查模型权限及配置后重试",
                       {"upstream_status": status}) from error
