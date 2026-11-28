"""纯 Python 标准库增量向量缓存与 RRF 混合语义检索核（零第三方依赖）。"""

from array import array
from dataclasses import dataclass
import hashlib
import math
import operator
from pathlib import Path
import sys

from .models import MAX_EMBED_DIM, now
from .runners.ollama_http import DEFAULT_EMBED_MODEL, EMBED_MAX_TEXT_CHARS, OllamaHttpRunner
from .storage import Storage

DEFAULT_RRF_K = 60
DEFAULT_MIN_SEMANTIC_SCORE = 0.25
MAX_VECTOR_DIM = MAX_EMBED_DIM


def content_hash(text: str) -> str:
    """计算规范化文本的 SHA-256 哈希，作为增量向量缓存主键。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sanitize_for_embedding(text: str, repo_path: Path | str | None = None) -> str:
    """在发送给本机嵌入模型与落盘缓存前，预截断超长输入并强制脱敏密钥、环境变量值与隐私路径。"""
    from .memory import sanitize_fact_text

    bounded = (text or "")[: EMBED_MAX_TEXT_CHARS * 4]
    clean, _ = sanitize_fact_text(bounded, repo_path)
    return clean.strip()[:EMBED_MAX_TEXT_CHARS]


def l2_normalize(vector: list[float] | tuple[float, ...] | array) -> list[float]:
    """对向量执行 L2 归一化，便于后续直接以点积计算余弦相似度。"""
    if not 1 <= len(vector) <= MAX_EMBED_DIM:
        raise ValueError("向量维度超出范围")
    try:
        values = [float(item) for item in vector]
    except (TypeError, OverflowError):
        raise ValueError("向量数值无效") from None
    if not all(map(math.isfinite, values)):
        raise ValueError("向量包含非有限数值")
    scale = max(map(abs, values))
    if not scale:
        raise ValueError("零向量无法执行 L2 归一化")
    scaled = [v / scale for v in values]
    norm = math.hypot(*scaled)
    return [v / norm for v in scaled]


def encode_vector(vector: list[float] | tuple[float, ...]) -> tuple[int, bytes]:
    """将向量 L2 归一化并以小端 float32 array('f') 紧凑编码为二进制 BLOB。"""
    if len(vector) > MAX_EMBED_DIM:
        raise ValueError(f"向量维度超过安全上限 {MAX_EMBED_DIM}")
    normalized = l2_normalize(vector)
    arr = array("f", normalized)
    if sys.byteorder != "little":
        arr.byteswap()
    return len(arr), arr.tobytes()


def decode_vector(dim: int, blob: bytes) -> array:
    """从 SQLite BLOB 解码为本机字节序 float32 array('f')。"""
    if not 1 <= dim <= MAX_EMBED_DIM or len(blob) != dim * 4:
        raise ValueError("向量缓存维度越界或与字节长度不匹配")
    arr = array("f")
    arr.frombytes(blob)
    if sys.byteorder != "little":
        arr.byteswap()
    if not math.isclose(math.hypot(*arr), 1., rel_tol=1e-5):
        raise ValueError("缓存未包含有限的单位向量")
    return arr


def cosine_similarity(vec_a: array | list[float], vec_b: array | list[float]) -> float:
    """计算两个已 L2 归一化向量的余弦相似度（纯 Python 点积，裁剪至 [-1, 1]）。"""
    if len(vec_a) != len(vec_b) or not vec_a:
        raise ValueError("向量维度不匹配或为空")
    dot = sum(map(operator.mul, vec_a, vec_b))
    if dot > 1.0:
        return 1.0
    if dot < -1.0:
        return -1.0
    return float(dot)


@dataclass
class EmbeddingBatch:
    vectors: list[array] | None
    available: bool
    model: str
    cache_hits: int
    cache_misses: int
    fallback_reason: str | None = None


def embed_texts(
    db: Storage | None,
    texts: list[str],
    *,
    model: str = DEFAULT_EMBED_MODEL,
    runner: OllamaHttpRunner | None = None,
    timeout: float = 15.0,
    repo_path: Path | str | None = None,
) -> EmbeddingBatch:
    """增量向量缓存封装：优先读 SQLite embedding_cache，仅对未命中项请求本机 Ollama。"""
    if not texts:
        return EmbeddingBatch([], True, model, 0, 0, None)

    sanitized = [sanitize_for_embedding(t, repo_path) for t in texts]
    hashes = [content_hash(t) for t in sanitized]

    cached_blobs: dict[str, tuple[int, bytes]] = {}
    if db is not None:
        cached_blobs = db.get_embeddings(hashes, model)

    decoded_by_hash: dict[str, array] = {}
    for h, (dim, blob) in cached_blobs.items():
        try:
            decoded_by_hash[h] = decode_vector(dim, blob)
        except ValueError:
            # 损坏缓存记录自动视为未命中并重算覆盖
            continue

    missing_order: list[tuple[str, str]] = []
    seen_missing: set[str] = set()
    cache_hits = 0
    cache_misses = 0
    for h, text in zip(hashes, sanitized):
        if h in decoded_by_hash:
            cache_hits += 1
        else:
            cache_misses += 1
            if h not in seen_missing:
                seen_missing.add(h)
                missing_order.append((h, text))

    dims = {len(v) for v in decoded_by_hash.values()}
    if len(dims) > 1:
        return EmbeddingBatch(None, False, model, cache_hits, cache_misses, "缓存向量维度不一致")
    if missing_order:
        client = runner or OllamaHttpRunner(timeout=timeout)
        raw_vectors = client.embed([t for _, t in missing_order], model=model, timeout=timeout)
        if raw_vectors is None or len(raw_vectors) != len(missing_order):
            reason = getattr(client, "last_embed_error", None) or "本机 Ollama 嵌入服务不可用，已降级为词法检索"
            return EmbeddingBatch(None, False, model, cache_hits, cache_misses, reason)

        to_store: list[tuple[str, str, int, bytes, str]] = []
        ts = now()
        for (h, _), raw_vec in zip(missing_order, raw_vectors):
            try:
                dim, blob = encode_vector(raw_vec)
                dims.add(dim)
                if len(dims) > 1:
                    raise ValueError("同模型嵌入向量维度不一致")
                decoded_by_hash[h] = decode_vector(dim, blob)
                to_store.append((h, model, dim, blob, ts))
            except ValueError as exc:
                return EmbeddingBatch(None, False, model, cache_hits, cache_misses, f"嵌入向量校验失败：{exc}")

        if db is not None and to_store:
            try:
                db.put_embeddings(to_store)
            except ValueError as exc:
                return EmbeddingBatch(None, False, model, cache_hits, cache_misses, str(exc))

    ordered = [decoded_by_hash[h] for h in hashes]
    return EmbeddingBatch(ordered, True, model, cache_hits, cache_misses, None)


@dataclass
class HybridHit:
    id: str
    match_mode: str
    lexical_score: float
    semantic_score: float | None
    rrf_score: float


@dataclass
class HybridRankResult:
    hits: list[HybridHit]
    match_mode: str
    model: str
    cache_hits: int
    cache_misses: int
    fallback_reason: str | None = None

    def meta(self) -> dict:
        return {
            "match_mode": self.match_mode,
            "model": self.model,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "fallback_reason": self.fallback_reason,
        }


def hybrid_rank(
    query_text: str,
    candidates: list[dict],
    *,
    db: Storage | None = None,
    use_semantic: bool = False,
    model: str = DEFAULT_EMBED_MODEL,
    runner: OllamaHttpRunner | None = None,
    timeout: float = 15.0,
    rrf_k: int = DEFAULT_RRF_K,
    min_semantic_score: float = DEFAULT_MIN_SEMANTIC_SCORE,
    top_k: int | None = None,
    repo_path: Path | str | None = None,
) -> HybridRankResult:
    """
    RRF（Reciprocal Rank Fusion）混合排序器。
    candidates 每项需含 {"id": str, "text": str, "lexical_score": float}，可选 "tie_breaker"。
    """
    if not candidates:
        mode = "lexical" if not use_semantic else "hybrid"
        return HybridRankResult([], mode, model, 0, 0, None)

    # 1. 词法排名（仅对 lexical_score > 0 分配 1-based 排名）
    lex_ranked = sorted(
        (c for c in candidates if float(c.get("lexical_score", 0.0)) > 0.0),
        key=lambda c: (float(c.get("lexical_score", 0.0)), c.get("tie_breaker", "")),
        reverse=True,
    )
    lex_rank_map = {c["id"]: rank for rank, c in enumerate(lex_ranked, start=1)}

    # 2. 若启用语义检索，尝试获取查询与全部候选向量（全命中缓存时无需访问 Ollama）
    if use_semantic and (query_text or "").strip():
        texts = [query_text, *(str(c.get("text", "")) for c in candidates)]
        batch = embed_texts(db, texts, model=model, runner=runner, timeout=timeout, repo_path=repo_path)
        if batch.available and batch.vectors is not None and len(batch.vectors) == len(texts):
            query_vec = batch.vectors[0]
            cand_vecs = batch.vectors[1:]
            sem_scores: dict[str, float] = {}
            for cand, vec in zip(candidates, cand_vecs):
                try:
                    sem_scores[cand["id"]] = cosine_similarity(query_vec, vec)
                except ValueError:
                    sem_scores[cand["id"]] = 0.0

            sem_ranked = sorted(
                (c for c in candidates if sem_scores.get(c["id"], 0.0) >= min_semantic_score),
                key=lambda c: (sem_scores.get(c["id"], 0.0), float(c.get("lexical_score", 0.0)), c.get("tie_breaker", "")),
                reverse=True,
            )
            sem_rank_map = {c["id"]: rank for rank, c in enumerate(sem_ranked, start=1)}

            scored: list[tuple[tuple, HybridHit]] = []
            for cand in candidates:
                cid = cand["id"]
                lex_rank = lex_rank_map.get(cid)
                sem_rank = sem_rank_map.get(cid)
                if lex_rank is None and sem_rank is None:
                    continue
                rrf = (1.0 / (rrf_k + lex_rank) if lex_rank is not None else 0.0) + (
                    1.0 / (rrf_k + sem_rank) if sem_rank is not None else 0.0
                )
                lex_score = round(float(cand.get("lexical_score", 0.0)), 6)
                sem_score = round(float(sem_scores.get(cid, 0.0)), 6)
                hit = HybridHit(
                    id=cid,
                    match_mode="hybrid",
                    lexical_score=lex_score,
                    semantic_score=sem_score,
                    rrf_score=round(rrf, 6),
                )
                scored.append(((hit.rrf_score, sem_score, lex_score, cand.get("tie_breaker", "")), hit))

            scored.sort(key=lambda item: item[0], reverse=True)
            hits = [item[1] for item in (scored[:top_k] if top_k is not None else scored)]
            return HybridRankResult(hits, "hybrid", model, batch.cache_hits, batch.cache_misses, None)

        # Ollama 离线或异常：无损回退词法排序并标注 lexical_fallback
        hits = [
            HybridHit(
                id=c["id"],
                match_mode="lexical_fallback",
                lexical_score=round(float(c.get("lexical_score", 0.0)), 6),
                semantic_score=None,
                rrf_score=round(1.0 / (rrf_k + lex_rank_map[c["id"]]), 6),
            )
            for c in (lex_ranked[:top_k] if top_k is not None else lex_ranked)
        ]
        return HybridRankResult(
            hits, "lexical_fallback", model, batch.cache_hits, batch.cache_misses, batch.fallback_reason
        )

    # 3. 纯词法模式
    hits = [
        HybridHit(
            id=c["id"],
            match_mode="lexical",
            lexical_score=round(float(c.get("lexical_score", 0.0)), 6),
            semantic_score=None,
            rrf_score=round(1.0 / (rrf_k + lex_rank_map[c["id"]]), 6),
        )
        for c in (lex_ranked[:top_k] if top_k is not None else lex_ranked)
    ]
    return HybridRankResult(hits, "lexical", model, 0, 0, None)
