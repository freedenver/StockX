"""LLM 客户端核心

统一接口, 支持 OpenAI 兼容 API (base_url + api_key):
  - OpenAI / Azure OpenAI
  - DeepSeek
  - 通义千问 (Qwen)
  - 智谱 (GLM)
  - 月之暗面 (Kimi)
  - Ollama / vLLM / LocalAI (本地模型)

用法:
  from llm.client import LLMClient

  client = LLMClient()                          # 从配置文件/环境变量加载
  client = LLMClient(base_url="...", api_key="...", model="...")

  resp = client.chat("你好")
  resp = client.chat([{"role":"user","content":"分析这只股票"}], system="你是分析师")
  resp = client.chat_json("请以JSON格式输出", schema={...})
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generator

logger = logging.getLogger("stockx.llm")

CONFIG_FILE = Path("data/llm_config.json")

DEFAULT_CONFIGS = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-4o", "gpt-4o-mini", "gpt-4-turbo", "gpt-3.5-turbo"],
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-max", "qwen-plus", "qwen-turbo", "qwen-long"],
    },
    "glm": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4", "glm-4-flash", "glm-4-plus", "glm-4-long"],
    },
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k"],
    },
    "yi": {
        "base_url": "https://api.lingyiwanwu.com/v1",
        "models": ["yi-lightning", "yi-large", "yi-medium", "yi-spark"],
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "models": ["qwen2.5:7b", "llama3.1:8b", "deepseek-r1:7b"],
        "api_key": "ollama",
    },
}


@dataclass
class LLMConfig:
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 4096
    timeout: int = 120
    provider: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)


@dataclass
class LLMResponse:
    content: str
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str = ""
    latency: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.content.strip()


def _load_config_from_file() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _load_config_from_env() -> dict:
    cfg = {}
    if os.getenv("LLM_BASE_URL"):
        cfg["base_url"] = os.getenv("LLM_BASE_URL")
    if os.getenv("LLM_API_KEY"):
        cfg["api_key"] = os.getenv("LLM_API_KEY")
    if os.getenv("LLM_MODEL"):
        cfg["model"] = os.getenv("LLM_MODEL")
    if os.getenv("LLM_PROVIDER"):
        cfg["provider"] = os.getenv("LLM_PROVIDER")
    if os.getenv("LLM_TEMPERATURE"):
        try:
            cfg["temperature"] = float(os.getenv("LLM_TEMPERATURE"))
        except ValueError:
            pass
    if os.getenv("LLM_MAX_TOKENS"):
        try:
            cfg["max_tokens"] = int(os.getenv("LLM_MAX_TOKENS"))
        except ValueError:
            pass
    return cfg


def _detect_provider(base_url: str) -> str:
    url = base_url.lower()
    for name, info in DEFAULT_CONFIGS.items():
        if info["base_url"].lower() in url:
            return name
    return "custom"


def resolve_config(
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    **kwargs,
) -> LLMConfig:
    file_cfg = _load_config_from_file()
    env_cfg = _load_config_from_env()

    resolved_url = base_url or env_cfg.get("base_url") or file_cfg.get("base_url", "")
    resolved_key = api_key or env_cfg.get("api_key") or file_cfg.get("api_key", "")
    resolved_model = model or env_cfg.get("model") or file_cfg.get("model", "")
    resolved_provider = provider or env_cfg.get("provider") or file_cfg.get("provider", "")

    if not resolved_provider and resolved_url:
        resolved_provider = _detect_provider(resolved_url)

    temperature = kwargs.get("temperature") or env_cfg.get("temperature") or file_cfg.get("temperature", 0.7)
    max_tokens = kwargs.get("max_tokens") or env_cfg.get("max_tokens") or file_cfg.get("max_tokens", 4096)
    timeout = kwargs.get("timeout") or file_cfg.get("timeout", 120)

    extra = {}
    for k in ("top_p", "frequency_penalty", "presence_penalty", "response_format", "seed", "stop"):
        if k in kwargs:
            extra[k] = kwargs[k]
        elif k in file_cfg:
            extra[k] = file_cfg[k]

    return LLMConfig(
        base_url=resolved_url,
        api_key=resolved_key,
        model=resolved_model,
        temperature=float(temperature),
        max_tokens=int(max_tokens),
        timeout=int(timeout),
        provider=resolved_provider,
        extra=extra,
    )


class LLMClient:
    """统一 LLM 客户端, OpenAI 兼容 API"""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        **kwargs,
    ):
        self.config = resolve_config(base_url, api_key, model, provider, **kwargs)
        self._client = None

    @property
    def is_available(self) -> bool:
        return self.config.is_configured

    @property
    def provider(self) -> str:
        return self.config.provider

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError(
                "openai 库未安装, 请运行: pip install openai"
            )
        self._client = OpenAI(
            base_url=self.config.base_url,
            api_key=self.config.api_key,
            timeout=self.config.timeout,
        )
        return self._client

    def chat(
        self,
        messages: str | list[dict[str, str]],
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        **kwargs,
    ) -> LLMResponse:
        if isinstance(messages, str):
            user_content = messages
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": user_content})
        elif system:
            messages = [{"role": "system", "content": system}] + list(messages)

        client = self._get_client()
        use_model = model or self.config.model
        use_temp = temperature if temperature is not None else self.config.temperature
        use_max = max_tokens or self.config.max_tokens

        params = {
            "model": use_model,
            "messages": messages,
            "temperature": use_temp,
            "max_tokens": use_max,
        }
        params.update(self.config.extra)
        params.update(kwargs)

        t0 = time.time()
        try:
            resp = client.chat.completions.create(**params)
        except Exception as e:
            logger.error(f"LLM 调用失败: {e}")
            return LLMResponse(content="", model=use_model, latency=time.time() - t0)

        latency = time.time() - t0
        choice = resp.choices[0] if resp.choices else None
        content = choice.message.content if choice and choice.message else ""
        finish = choice.finish_reason if choice else ""

        usage = {}
        if resp.usage:
            usage = {
                "prompt_tokens": resp.usage.prompt_tokens or 0,
                "completion_tokens": resp.usage.completion_tokens or 0,
                "total_tokens": resp.usage.total_tokens or 0,
            }

        return LLMResponse(
            content=content,
            model=resp.model or use_model,
            usage=usage,
            finish_reason=finish,
            latency=latency,
            raw=resp.model_dump() if hasattr(resp, "model_dump") else {},
        )

    def chat_json(
        self,
        messages: str | list[dict[str, str]],
        system: str | None = None,
        schema: dict | None = None,
        **kwargs,
    ) -> dict | None:
        if schema:
            sys_extra = f"\n\n请严格按以下JSON Schema输出:\n```json\n{json.dumps(schema, ensure_ascii=False, indent=2)}\n```"
            system = (system or "") + sys_extra

        if isinstance(messages, str):
            messages = messages + "\n\n请以JSON格式输出,不要包含markdown代码块标记。"

        resp = self.chat(messages, system=system, **kwargs)
        if resp.is_empty:
            return None

        content = resp.content.strip()
        if content.startswith("```"):
            lines = content.split("\n")
            lines = [l for l in lines if not l.strip().startswith("```")]
            content = "\n".join(lines).strip()

        try:
            return json.loads(content)
        except json.JSONDecodeError:
            for prefix in ("{", "["):
                idx = content.find(prefix)
                if idx >= 0:
                    try:
                        return json.loads(content[idx:])
                    except json.JSONDecodeError:
                        continue
            logger.warning(f"LLM JSON解析失败, 原始内容前200字: {content[:200]}")
            return None

    def chat_stream(
        self,
        messages: str | list[dict[str, str]],
        system: str | None = None,
        **kwargs,
    ) -> Generator[str, None, None]:
        if isinstance(messages, str):
            user_content = messages
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": user_content})
        elif system:
            messages = [{"role": "system", "content": system}] + list(messages)

        client = self._get_client()
        params = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "stream": True,
        }
        params.update(self.config.extra)
        params.update(kwargs)

        try:
            stream = client.chat.completions.create(**params)
            for chunk in stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except Exception as e:
            logger.error(f"LLM 流式调用失败: {e}")
            yield f"[ERROR] {e}"

    def test_connection(self) -> dict:
        if not self.is_available:
            return {"ok": False, "error": "LLM未配置(base_url/api_key/model)"}
        try:
            resp = self.chat("你好,请回复'连接成功'", max_tokens=20)
            if resp.is_empty:
                return {"ok": False, "error": "LLM返回空内容"}
            return {
                "ok": True,
                "content": resp.content[:100],
                "model": resp.model,
                "provider": self.config.provider,
                "latency": resp.latency,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}


def list_providers() -> list[dict]:
    result = []
    for name, info in DEFAULT_CONFIGS.items():
        result.append({
            "name": name,
            "base_url": info["base_url"],
            "models": info["models"],
            "needs_key": name != "ollama",
        })
    return result


def generate_config_template(provider: str = "deepseek") -> str:
    if provider not in DEFAULT_CONFIGS:
        provider = "deepseek"
    info = DEFAULT_CONFIGS[provider]
    cfg = {
        "provider": provider,
        "base_url": info["base_url"],
        "api_key": "sk-xxx",
        "model": info["models"][0],
        "temperature": 0.7,
        "max_tokens": 4096,
        "timeout": 120,
    }
    return json.dumps(cfg, ensure_ascii=False, indent=2)