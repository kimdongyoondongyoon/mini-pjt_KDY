"""Policy RAG: hybrid search (Chroma + Titan embeddings, BM25 + kiwipiepy) with
query expansion and a lexical rerank. Corpus: policy, price table, license summaries, SPDX originals."""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .middleware import with_retry

ROOT = Path(__file__).resolve().parent.parent
CORPUS_FILES = [
    ROOT / "data/policy/company_sw_policy.md",
    ROOT / "data/policy/price_table.md",
    ROOT / "data/licenses/license_summaries.md",
]
ORIGINALS = ROOT / "data/licenses/originals"
EMBED_MODEL = "amazon.titan-embed-text-v2:0"
TIMEOUT = 60

# query expansion: trigger -> general domain synonyms (no phrases copied from the corpus)
EXPANSIONS = {
    "gpl": ["카피레프트", "copyleft", "오픈소스 라이선스"],
    "사내": ["회사", "내부", "업무"],
    "승인": ["신청", "허가", "절차"],
    "가격": ["단가", "금액"],
    "비용": ["단가", "금액"],
    "얼마": ["단가", "금액"],
}
STOP = {"가격", "단가", "얼마", "비용", "원", "의", "은", "는", "이", "가"}


@dataclass
class Chunk:
    id: str
    source: str  # workspace-relative path
    section: str
    text: str
    kind: str  # policy | price | license | original
    score: float = 0.0


def _load_env() -> None:
    env = ROOT.parent / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def build_chunks() -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in CORPUS_FILES:
        rel = _rel(path)
        kind = "price" if "price_table" in rel else "license" if "license_summaries" in rel else "policy"
        section, head = "", ""
        buf: list[str] = []

        def flush():
            body = "\n".join(buf).strip()
            if body:
                chunks.append(Chunk(f"{rel}#{len(chunks)}", rel, section, f"[{section}]\n{body}", kind))
            buf.clear()

        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^(#{2,3}) (.*)", line)
            if m:
                flush()
                section = m.group(2).strip()
                continue
            if line.startswith("|"):
                cells = [c.strip() for c in line.strip("|").split("|")]
                if set("".join(cells)) <= set("-: ") or cells[0] in ("분류", "프로그램"):
                    head = line
                    continue
                # one chunk per table row, keeping the section title and column header
                body = f"[{section}] {line}"
                chunks.append(Chunk(f"{rel}#{len(chunks)}", rel, section, body, kind))
                continue
            buf.append(line)
        flush()
    for p in sorted(ORIGINALS.glob("*.txt")):
        text = p.read_text(encoding="utf-8", errors="ignore")
        for i in range(0, min(len(text), 6000), 1500):
            chunks.append(Chunk(f"{_rel(p)}#{i}", _rel(p), p.stem, f"[{p.stem}]\n{text[i:i+1500]}", "original"))
    return chunks


_kiwi = None


def tokenize(text: str) -> list[str]:
    global _kiwi
    from kiwipiepy import Kiwi

    if _kiwi is None:
        _kiwi = Kiwi()
    toks = [t.form.lower() for t in _kiwi.tokenize(text) if t.tag[0] in "NVSX" or t.tag.startswith("SL")]
    toks += re.findall(r"[a-z0-9][a-z0-9.\-]*", text.lower())
    return toks


class _Titan:
    def __init__(self):
        import boto3
        from botocore.config import Config

        _load_env()
        self.client = boto3.client(
            "bedrock-runtime",
            region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
            config=Config(read_timeout=TIMEOUT, connect_timeout=TIMEOUT, retries={"max_attempts": 0}),
        )

    def __call__(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            r = with_retry(self.client.invoke_model, modelId=EMBED_MODEL, body=json.dumps({"inputText": t[:8000]}))
            out.append(json.loads(r["body"].read())["embedding"])
        return out


class Retriever:
    def __init__(self, chunks: list[Chunk] | None = None, persist_dir: str | None = None):
        import chromadb
        from rank_bm25 import BM25Okapi

        self.chunks = chunks or build_chunks()
        self.by_id = {c.id: c for c in self.chunks}
        self.embed = _Titan()
        self.bm25 = BM25Okapi([tokenize(c.text) for c in self.chunks])
        client = chromadb.PersistentClient(path=persist_dir or tempfile.mkdtemp(prefix="chroma_"))
        self.col = client.get_or_create_collection("policy", metadata={"hnsw:space": "cosine"})
        self.col.add(
            ids=[c.id for c in self.chunks],
            documents=[c.text for c in self.chunks],
            embeddings=self.embed([c.text for c in self.chunks]),
        )

    @staticmethod
    def expand(query: str) -> str:
        low = query.lower()
        extra: list[str] = []
        for key, terms in EXPANSIONS.items():
            if key in low:
                extra += terms
        return query + " " + " ".join(dict.fromkeys(extra)) if extra else query

    def search(self, query: str, k: int = 5) -> list[Chunk]:
        q = self.expand(query)
        n = len(self.chunks)
        vec = self.col.query(query_embeddings=self.embed([q]), n_results=min(n, 20))["ids"][0]
        qt = tokenize(q)
        scores = self.bm25.get_scores(qt)
        bm = [self.chunks[i].id for i in sorted(range(n), key=lambda i: -scores[i])[:20] if scores[i] > 0]
        fused: dict[str, float] = {}
        for ranking in (vec, bm):  # reciprocal rank fusion
            for r, cid in enumerate(ranking):
                fused[cid] = fused.get(cid, 0.0) + 1.0 / (60 + r)
        # rerank: boost chunks covering more of the original query's terms
        orig = set(tokenize(query)) - STOP
        for cid in fused:
            ct = set(tokenize(self.by_id[cid].text))
            fused[cid] += 0.02 * len(orig & ct) / max(1, len(orig))
        ranked = sorted(fused, key=lambda c: -fused[c])
        out = []
        for cid in ranked:
            ch = self.by_id[cid]
            if ch.kind == "price" and not self._price_matches(query, ch):
                continue  # price rows only when the program itself is named
            out.append(Chunk(ch.id, ch.source, ch.section, ch.text, ch.kind, round(fused[cid], 4)))
            if len(out) == k:
                break
        return out

    @staticmethod
    def _price_matches(query: str, ch: Chunk) -> bool:
        name = ch.text.split("|")[1] if "|" in ch.text else ""
        q = query.lower()
        words = [w for w in re.findall(r"[a-z0-9가-힣]+", name.lower()) if w not in {"professional", "pro", "microsoft", "office"} or w in q]
        # the distinctive program word (e.g. 반디집, bandizip, acrobat, figma, knox) must be in the query
        key = [w for w in words if w not in {"기업용", "volume"}]
        return any(w in q for w in key[:3]) and any(
            w in q for w in key if w not in {"adobe", "pro", "plus"} and len(w) > 1
        )
