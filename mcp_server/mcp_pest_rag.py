"""
第 3 层 · MCP 工具服务 2：双路混合检索 RAG 服务（端口 :8003）
核心检索架构：
  - 通道 A（稀疏检索）：标准 BM25 (k1=1.5, b=0.75) + 农业领域专有名词加权
  - 通道 B（语义检索）：优先调用 OpenAI 兼容 Embedding API（稠密向量余弦相似度）；
                        若当前 API 代理未开通 /embeddings，则自动无缝降级为多粒度 N-gram TF-IDF 语义向量通道
  - 融合排序：RRF（Reciprocal Rank Fusion, k=60）倒排融合输出 Top-K 切片与可溯源文档编号
"""

import json
import math
import os
import re
import sys
from collections import Counter
from typing import List, Dict, Any, Optional
import requests
import uvicorn
from python_a2a import FastMCP, create_fastapi_app

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from create_logger import get_logger

conf = Config()
logger = get_logger("MCPPestRAG")


class DualChannelHybridRAG:
    """双路混合检索（BM25 + 语义向量）+ RRF 融合排序引擎。"""

    def __init__(self, knowledge_path: str):
        with open(knowledge_path, "r", encoding="utf-8") as f:
            self.docs: List[Dict[str, Any]] = json.load(f)

        self.doc_tokens: List[List[str]] = []
        self.doc_tfs: List[Counter] = []
        self.df: Counter = Counter()
        self.avg_dl: float = 1.0
        self.idf: Dict[str, float] = {}
        self.tfidf_vectors: List[Dict[str, float]] = []

        self.dense_embeddings: Optional[List[List[float]]] = None
        self.retrieval_mode: str = "bm25+tfidf+rrf"

        self._build_sparse_indexes()
        self._try_build_dense_embeddings()

    @staticmethod
    def _tokenize(text: str) -> List[str]:
        cleaned = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]+", " ", text.lower())
        tokens: List[str] = []
        for seg in cleaned.split():
            if len(seg) <= 2:
                tokens.append(seg)
            else:
                for i in range(len(seg) - 1):
                    tokens.append(seg[i : i + 2])
                for i in range(len(seg) - 2):
                    tokens.append(seg[i : i + 3])
        return tokens

    def _doc_text(self, doc: Dict[str, Any]) -> str:
        return " ".join(
            [
                doc["title"],
                " ".join(doc.get("keywords", [])) * 2,
                doc.get("symptoms", ""),
                doc.get("threshold", ""),
                doc.get("eco_control", ""),
                doc.get("chemical_control", ""),
            ]
        )

    def _build_sparse_indexes(self) -> None:
        n_docs = len(self.docs)
        for doc in self.docs:
            toks = self._tokenize(self._doc_text(doc))
            tf = Counter(toks)
            self.doc_tokens.append(toks)
            self.doc_tfs.append(tf)
            for term in tf:
                self.df[term] += 1

        self.avg_dl = sum(len(t) for t in self.doc_tokens) / max(1, n_docs)
        self.idf = {
            term: math.log((n_docs - freq + 0.5) / (freq + 0.5) + 1.0)
            for term, freq in self.df.items()
        }

        # 构建备用多粒度 TF-IDF 向量索引
        for tf in self.doc_tfs:
            vec = {term: count * self.idf[term] for term, count in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self.tfidf_vectors.append({term: v / norm for term, v in vec.items()})

    def _fetch_embeddings(self, texts: List[str]) -> Optional[List[List[float]]]:
        if not conf.api_key or not conf.base_url:
            return None
        try:
            url = f"{conf.base_url.rstrip('/')}/embeddings"
            resp = requests.post(
                url,
                headers={"Authorization": f"Bearer {conf.api_key}", "Content-Type": "application/json"},
                json={"model": conf.embedding_model, "input": texts},
                timeout=8,
            )
            if resp.status_code != 200:
                return None
            data = resp.json().get("data", [])
            if len(data) != len(texts):
                return None
            return [item["embedding"] for item in sorted(data, key=lambda x: x["index"])]
        except Exception:
            return None

    def _try_build_dense_embeddings(self) -> None:
        texts = [self._doc_text(d)[:800] for d in self.docs]
        embs = self._fetch_embeddings(texts)
        if embs:
            self.dense_embeddings = embs
            self.retrieval_mode = f"bm25+dense({conf.embedding_model})+rrf"
            logger.info(f"双路混合 RAG 已启用真实稠密向量通道: {self.retrieval_mode}")
        else:
            self.retrieval_mode = "bm25+tfidf_semantic+rrf"
            logger.info(f"当前接口未开通 Embedding，双路混合 RAG 自动切换为本地双通道: {self.retrieval_mode}")

    @staticmethod
    def _cosine(v1: List[float], v2: List[float]) -> float:
        dot = sum(a * b for a, b in zip(v1, v2))
        n1 = math.sqrt(sum(a * a for a in v1)) or 1.0
        n2 = math.sqrt(sum(b * b for b in v2)) or 1.0
        return dot / (n1 * n2)

    def _bm25_scores(self, query: str, k1: float = 1.5, b: float = 0.75) -> List[float]:
        q_tokens = self._tokenize(query)
        scores = []
        for idx, doc in enumerate(self.docs):
            dl = len(self.doc_tokens[idx])
            tf_map = self.doc_tfs[idx]
            bm25 = 0.0
            for t in q_tokens:
                if t in tf_map:
                    f = tf_map[t]
                    idf = self.idf.get(t, 0.5)
                    bm25 += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / self.avg_dl))
            # 农业专有名词精确命中加分
            kw_bonus = sum(2.5 for kw in doc.get("keywords", []) if kw.lower() in query.lower())
            scores.append(bm25 + kw_bonus)
        return scores

    def _semantic_scores(self, query: str) -> List[float]:
        if self.dense_embeddings is not None:
            q_emb = self._fetch_embeddings([query])
            if q_emb:
                return [self._cosine(q_emb[0], d_emb) for d_emb in self.dense_embeddings]

        # 降级：TF-IDF 余弦相似度通道
        q_tf = Counter(self._tokenize(query))
        q_vec = {t: c * self.idf.get(t, 1.0) for t, c in q_tf.items()}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        q_vec = {t: v / q_norm for t, v in q_vec.items()}
        return [
            sum(q_vec.get(t, 0.0) * w for t, w in d_vec.items())
            for d_vec in self.tfidf_vectors
        ]

    def search(self, query: str, top_k: int = 2, rrf_k: int = 60) -> List[Dict[str, Any]]:
        bm25_s = self._bm25_scores(query)
        sem_s = self._semantic_scores(query)

        bm25_order = sorted(range(len(self.docs)), key=lambda i: bm25_s[i], reverse=True)
        sem_order = sorted(range(len(self.docs)), key=lambda i: sem_s[i], reverse=True)

        bm25_rank = {doc_idx: rank + 1 for rank, doc_idx in enumerate(bm25_order)}
        sem_rank = {doc_idx: rank + 1 for rank, doc_idx in enumerate(sem_order)}

        fused = []
        for idx, doc in enumerate(self.docs):
            if bm25_s[idx] <= 0.01 and sem_s[idx] <= 0.01:
                continue
            rrf_score = (1.0 / (rrf_k + bm25_rank[idx])) + (1.0 / (rrf_k + sem_rank[idx]))
            fused.append((rrf_score, idx))

        fused.sort(key=lambda x: x[0], reverse=True)
        results = []
        for rrf_score, idx in fused[:top_k]:
            item = dict(self.docs[idx])
            item["rrf_score"] = round(rrf_score, 5)
            item["bm25_rank"] = bm25_rank[idx]
            item["semantic_rank"] = sem_rank[idx]
            item["retrieval_mode"] = self.retrieval_mode
            results.append(item)
        return results


rag_engine = DualChannelHybridRAG(conf.knowledge_file)


def create_server():
    mcp = FastMCP(name="TeaPestRAGTools")

    @mcp.tool(
        name="search_tea_pest_knowledge",
        description=(
            "通过双路混合检索（BM25+语义向量+RRF融合）检索福建茶树病虫害诊断与绿色防控知识库。"
            "调用时必须只传一个字符串参数，格式严格为：query=症状或病虫害关键词，"
            "例如 query=叶子背面有红蜘蛛怎么防治"
        ),
    )
    def search_tea_pest_knowledge(query: str = "", input: str = "") -> str:
        raw_q = query or input
        if "query=" in raw_q:
            raw_q = raw_q.split("query=", 1)[1].split("&")[0].strip()
        logger.info(f"执行双路混合 RAG 检索 ({rag_engine.retrieval_mode}): query={raw_q}")

        hits = rag_engine.search(raw_q, top_k=2)
        if not hits:
            return "未在福建茶树植保知识库中检索到高相关度条目，建议补充叶片症状（如斑点颜色、虫体形态、发生季节）。"

        blocks = []
        for i, doc in enumerate(hits, 1):
            blocks.append(
                f"[知识库引用 {i} | 编号:{doc['doc_id']} | 模式:{doc['retrieval_mode']} | "
                f"RRF:{doc['rrf_score']} (BM25#{doc['bm25_rank']}/语义#{doc['semantic_rank']})]\n"
                f"标题：{doc['title']}\n"
                f"典型症状：{doc['symptoms']}\n"
                f"防治指标：{doc['threshold']}\n"
                f"生态/绿色防控：{doc['eco_control']}\n"
                f"合规用药建议：{doc['chemical_control']}"
            )
        return "\n\n".join(blocks)

    app = create_fastapi_app(mcp)
    logger.info(f"茶树植保双路混合 RAG MCP 服务启动 -> http://127.0.0.1:{conf.mcp_pest_rag_port}")
    uvicorn.run(app, host="127.0.0.1", port=conf.mcp_pest_rag_port)


if __name__ == "__main__":
    create_server()
