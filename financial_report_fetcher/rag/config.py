"""RAG 配置：读取 config.yaml 的 rag: 段；缺省关闭。"""

from dataclasses import dataclass, field
from typing import Any, Dict, List

from .snapshot_models import SnapshotLimits

import yaml

_CONFIG_PATHS = ["config.yaml", "config.yml"]


def _load_yaml() -> Dict[str, Any]:
    for name in _CONFIG_PATHS:
        try:
            with open(name, encoding="utf-8") as f:
                data = yaml.safe_load(f)
            if isinstance(data, dict):
                return data
        except OSError:
            continue
    return {}


def _to_bool(value: Any, default: bool) -> bool:
    """把 YAML 值转 bool；防御字符串 "false"/"0" 被 bool() 误判为 True 的陷阱"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")


@dataclass
class RagConfig:
    enabled: bool = False
    store_path: str = "data/rag"
    chunk_size: int = 800
    chunk_overlap: int = 100
    top_k: int = 8
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_backend: str = 'fastembed'
    embedding_revision: str = ''
    embedding_model_path: str = ''
    embedding_device: str = 'auto'
    embedding_batch_size: int = 4
    embedding_max_length: int = 2048
    hf_endpoint: str = ""
    auto_ingest: bool = False
    snapshot_batch_size: int = 256
    snapshot_max_payload_bytes: int = 2147483648
    snapshot_min_free_bytes: int = 1073741824
    snapshot_copy_timeout_seconds: int = 120

    def __post_init__(self) -> None:
        self.snapshot_limits()
        if self.embedding_backend not in ('fastembed', 'sentence_transformers'):
            raise ValueError('unsupported embedding backend')
        if self.embedding_backend == 'sentence_transformers':
            import re
            from .qwen_embedding import MODEL_ID, MODEL_REVISION
            if self.embedding_model != MODEL_ID or self.embedding_revision != MODEL_REVISION:
                raise ValueError('unsupported sentence transformer model or revision')
            if not re.fullmatch(r'[0-9a-f]{40}', self.embedding_revision):
                raise ValueError('fixed embedding revision required')
            if self.embedding_device not in ('auto', 'cpu', 'mps') or type(self.embedding_batch_size) is not int or self.embedding_batch_size < 1 or type(self.embedding_max_length) is not int or not 1 <= self.embedding_max_length <= 32768:
                raise ValueError('invalid embedding settings')

    def embedding_identity(self) -> str:
        if self.embedding_backend == 'fastembed':
            return self.embedding_model
        return f'{self.embedding_backend}|{self.embedding_model}|{self.embedding_revision}|1024|{self.embedding_max_length}|query-v1|normalized'

    def snapshot_limits(self) -> SnapshotLimits:
        return SnapshotLimits(batch_size=self.snapshot_batch_size,
                              max_payload_bytes=self.snapshot_max_payload_bytes,
                              min_free_bytes=self.snapshot_min_free_bytes,
                              copy_timeout_seconds=self.snapshot_copy_timeout_seconds)
    # 增强分析：分析时用 RAG 检索上下文替代截断全文（需 enabled: true）
    enhanced_analysis: bool = True
    # 分析页默认勾选维度；空列表时用 analyzer 内置默认 5 个维度
    analysis_dimensions: List[str] = field(default_factory=list)
    # 问答接入 MCP 工具：允许模型按需调用外部数据工具；无本地索引时仍可用
    mcp_tools: bool = True
    mcp_tool_timeout: int = 30          # 单次工具调用超时（秒）
    mcp_max_tool_rounds: int = 3        # 最大工具调用轮数
    mcp_max_tool_calls: int = 10        # 单次普通问答总工具调用上限
    market_recap_max_tool_calls: int = 16  # 今日 A 股复盘含一次主动资讯搜索的独立尝试上限（运行时硬封顶 16）
    mcp_tool_whitelist: List[str] = field(default_factory=list)  # 空=自动常用清单
    web_search: bool = True             # 配置 TAVILY_API_KEY 时允许网页搜索
    web_search_timeout: int = 15        # 单次网页搜索超时（秒）
    # 自适应 rerank：仅检索质量差/不确定时用 cross-encoder 精排（需安装 sentence-transformers）
    rerank: bool = False
    rerank_model: str = "BAAI/bge-reranker-base"
    rerank_candidates: int = 30      # 精排前放宽召回数
    rerank_score_threshold: float = 0.5    # top-1 相似度低于此值 → 触发 rerank
    rerank_margin_threshold: float = 0.05  # top-1 与 top-2 断层小于此值 → 触发 rerank

    @classmethod
    def load(cls) -> "RagConfig":
        raw = (_load_yaml().get("rag") or {})
        dims_raw = raw.get("analysis_dimensions")
        dims = [str(d) for d in dims_raw] if isinstance(dims_raw, list) else []
        return cls(
            enabled=_to_bool(raw.get("enabled"), False),
            store_path=str(raw.get("store_path", "data/rag")),
            chunk_size=int(raw.get("chunk_size", 800)),
            chunk_overlap=int(raw.get("chunk_overlap", 100)),
            top_k=int(raw.get("top_k", 8)),
            embedding_model=str(raw.get("embedding_model", "BAAI/bge-small-zh-v1.5")),
            embedding_backend=str(raw.get('embedding_backend', 'fastembed')),
            embedding_revision=str(raw.get('embedding_revision', '')),
            embedding_model_path=str(raw.get('embedding_model_path', '')),
            embedding_device=str(raw.get('embedding_device', 'auto')),
            embedding_batch_size=raw.get('embedding_batch_size', 4),
            embedding_max_length=raw.get('embedding_max_length', 2048),
            hf_endpoint=str(raw.get("hf_endpoint", "") or ""),
            auto_ingest=_to_bool(raw.get("auto_ingest"), False),
            snapshot_batch_size=raw.get('snapshot_batch_size', 256),
            snapshot_max_payload_bytes=raw.get('snapshot_max_payload_bytes', 2147483648),
            snapshot_min_free_bytes=raw.get('snapshot_min_free_bytes', 1073741824),
            snapshot_copy_timeout_seconds=raw.get('snapshot_copy_timeout_seconds', 120),
            enhanced_analysis=_to_bool(raw.get("enhanced_analysis"), True),
            analysis_dimensions=dims,
            mcp_tools=_to_bool(raw.get("mcp_tools"), True),
            mcp_tool_timeout=int(raw.get("mcp_tool_timeout", 30)),
            mcp_max_tool_rounds=int(raw.get("mcp_max_tool_rounds", 3)),
            mcp_max_tool_calls=int(raw.get("mcp_max_tool_calls", 10)),
            market_recap_max_tool_calls=int(raw.get("market_recap_max_tool_calls", 16)),
            mcp_tool_whitelist=[str(w) for w in raw.get("mcp_tool_whitelist", [])]
            if isinstance(raw.get("mcp_tool_whitelist"), list) else [],
            web_search=_to_bool(raw.get("web_search"), True),
            web_search_timeout=int(raw.get("web_search_timeout", 15)),
            rerank=_to_bool(raw.get("rerank"), False),
            rerank_model=str(raw.get("rerank_model", "BAAI/bge-reranker-base")),
            rerank_candidates=int(raw.get("rerank_candidates", 30)),
            rerank_score_threshold=float(raw.get("rerank_score_threshold", 0.5)),
            rerank_margin_threshold=float(raw.get("rerank_margin_threshold", 0.05)),
        )
