"""NVIDIA NIM inference client for Quantara Labs."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
import urllib.error
import urllib.request
from enum import StrEnum

logger = logging.getLogger("quantara.ai.nim_client")

DEFAULT_NIM_URL = "https://integrate.api.nvidia.com/v1"


class NimModel(StrEnum):
    """Verified working models on NVIDIA NIM free tier and external providers."""

    FAST_CHAT = "nvidia/nemotron-3.5-lightning-30b-a3b"
    DEEP_REASONING = "nvidia/nemotron-3.5-lightning-30b-a3b"
    FAST_SENTIMENT = "nvidia/nemotron-3.5-lightning-30b-a3b"
    FLAGSHIP_AUDIT = "nvidia/nemotron-3-ultra-550b-a55b"


class NimClient:
    """Async and sync client for NVIDIA NIM / OpenAI API with automated rate limit retry."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 45.0,
    ) -> None:
        if api_key is not None:
            key = api_key
        else:
            key = os.getenv("LLM_API_KEY") or os.getenv("NVIDIA_NIM_API_KEY") or ""
            if not key:
                try:
                    from dotenv import load_dotenv

                    load_dotenv(".env.research", override=False)
                    load_dotenv(".env", override=False)
                    key = os.getenv("LLM_API_KEY") or os.getenv("NVIDIA_NIM_API_KEY") or ""
                except Exception:
                    pass
        self.api_key = key
        effective_base = base_url or os.getenv("LLM_BASE_URL") or DEFAULT_NIM_URL
        self.base_url = effective_base.rstrip("/")
        self.timeout = timeout_seconds

    def is_configured(self) -> bool:
        """Check if an API key is available."""
        return bool(self.api_key and (self.api_key.startswith("nvapi-") or len(self.api_key) >= 16))

    def chat_completion_sync(
        self,
        messages: list[dict[str, str]],
        model: NimModel | str = NimModel.FAST_CHAT,
        max_tokens: int = 512,
        temperature: float = 0.2,
        max_retries: int = 4,
    ) -> str:
        """Synchronously execute a chat completion request with exponential backoff."""
        if not self.is_configured():
            raise ValueError("NVIDIA NIM API key is not configured (NVIDIA_NIM_API_KEY).")

        env_model = os.getenv("LLM_MODEL")
        if env_model:
            model_name = env_model
        elif isinstance(model, NimModel):
            model_name = model.value
        else:
            model_name = str(model)
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "QuantaraNIM/1.0",
        }
        payload = {
            "model": model_name,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        body = json.dumps(payload).encode("utf-8")

        for attempt in range(max_retries):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp_data = json.loads(resp.read().decode("utf-8"))
                    choices = resp_data.get("choices", [])
                    if not choices:
                        return ""
                    message = choices[0].get("message", {})
                    content = message.get("content")
                    if content is not None:
                        return str(content).strip()
                    # Fallback if reasoning_content is returned
                    reasoning = message.get("reasoning_content")
                    return str(reasoning or "").strip()
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="ignore")
                if exc.code in (429, 503):
                    sleep_time = (2.0**attempt) + random.uniform(0.1, 0.6)
                    logger.warning(
                        "NIM HTTP %d (%s). Retrying in %.2fs (attempt %d/%d)",
                        exc.code,
                        err_body[:80],
                        sleep_time,
                        attempt + 1,
                        max_retries,
                    )
                    time.sleep(sleep_time)
                    continue
                logger.error("NIM HTTP %d: %s", exc.code, err_body[:200])
                raise RuntimeError(
                    f"NIM request failed with HTTP {exc.code}: {err_body[:200]}"
                ) from exc
            except Exception:
                if attempt == max_retries - 1:
                    raise
                sleep_time = 1.0 + (attempt * 0.5)
                time.sleep(sleep_time)

        if model_name != NimModel.FAST_CHAT.value:
            logger.warning(
                "Deep reasoning model failed; attempting fallback to %s", NimModel.FAST_CHAT.value
            )
            return self.chat_completion_sync(
                messages,
                model=NimModel.FAST_CHAT,
                max_tokens=max_tokens,
                temperature=temperature,
                max_retries=2,
            )

        raise RuntimeError(f"Exhausted {max_retries} retries against NVIDIA NIM API.")

    async def chat_completion(
        self,
        messages: list[dict[str, str]],
        model: NimModel | str = NimModel.FAST_CHAT,
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> str:
        """Asynchronously execute a chat completion in thread pool."""
        return await asyncio.to_thread(
            self.chat_completion_sync,
            messages=messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
        )
