"""LLM Provider 抽象：多模型路由与主备 Failover。

- `LLMProvider` 是最小契约（async ainvoke）。
- `FailoverProvider` 按顺序尝试，异常时切换下一个（主备）。
- `LangChainProvider` 把 langchain-openai 的 ChatOpenAI 适配进来，
  使既有引擎可平滑接入，不直接依赖具体 SDK。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Protocol, Sequence, runtime_checkable


@dataclass
class Completion:
    content: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    raw: Any = None
    tool_calls: List[dict] = field(default_factory=list)


@runtime_checkable
class LLMProvider(Protocol):
    model: str

    async def ainvoke(self, messages: Sequence[Any], **kwargs: Any) -> Completion:
        ...


def _extract_usage(raw: Any) -> tuple[int, int]:
    """从 langchain AIMessage / openai 响应提取 token 用量。"""
    um = getattr(raw, "usage_metadata", None)
    if isinstance(um, dict):
        return int(um.get("input_tokens", 0) or 0), int(um.get("output_tokens", 0) or 0)
    rm = getattr(raw, "response_metadata", None)
    if isinstance(rm, dict):
        tu = rm.get("token_usage") or {}
        if tu:
            return (int(tu.get("prompt_tokens", 0) or 0),
                    int(tu.get("completion_tokens", 0) or 0))
    return 0, 0


def _extract_tool_calls(raw: Any) -> List[dict]:
    """从 langchain AIMessage / 任意响应对象提取规范化的 tool_calls。"""
    calls = getattr(raw, "tool_calls", None)
    if calls is None and isinstance(raw, dict):
        calls = raw.get("tool_calls")
    out: List[dict] = []
    for i, tc in enumerate(calls or []):
        if isinstance(tc, dict):
            name = tc.get("name") or (tc.get("function") or {}).get("name") or ""
            args = tc.get("args")
            if args is None:
                args = (tc.get("function") or {}).get("arguments") or {}
            if isinstance(args, str):
                import json as _json
                try:
                    args = _json.loads(args)
                except (ValueError, TypeError):
                    args = {"raw": args}
            out.append({
                "name": str(name),
                "args": args if isinstance(args, dict) else {"value": args},
                "id": str(tc.get("id") or f"call_{i}"),
            })
        else:
            name = getattr(tc, "name", "") or ""
            args = getattr(tc, "args", None)
            if not isinstance(args, dict):
                args = {}
            out.append({
                "name": str(name),
                "args": args,
                "id": str(getattr(tc, "id", "") or f"call_{i}"),
            })
    return out


class LangChainProvider:
    """适配 langchain ChatOpenAI。"""

    def __init__(self, llm: Any):
        self._llm = llm
        self.model = getattr(llm, "model_name", None) or getattr(llm, "model", "") or ""

    async def ainvoke(self, messages: Sequence[Any], **kwargs: Any) -> Completion:
        res = await self._llm.ainvoke(list(messages), **kwargs)
        usage_in, usage_out = _extract_usage(res)
        return Completion(
            content=str(getattr(res, "content", "") or ""),
            input_tokens=usage_in,
            output_tokens=usage_out,
            model=self.model,
            raw=res,
            tool_calls=_extract_tool_calls(res),
        )


class FailoverProvider:
    """主备 Failover：依次尝试，全失败则抛最后一次异常。"""

    def __init__(self, providers: Sequence[LLMProvider]):
        if not providers:
            raise ValueError("FailoverProvider 至少需要一个 provider")
        self.providers = list(providers)
        self.model = self.providers[0].model

    async def ainvoke(self, messages: Sequence[Any], **kwargs: Any) -> Completion:
        last: Optional[BaseException] = None
        for p in self.providers:
            try:
                return await p.ainvoke(messages, **kwargs)
            except Exception as exc:  # noqa: BLE001 - 交给下一个 provider
                last = exc
        assert last is not None
        raise last
