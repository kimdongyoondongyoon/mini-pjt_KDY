import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.retriever import Retriever, build_chunks  # noqa: E402


@pytest.fixture(scope="module")
def r():
    return Retriever()


def test_corpus_covers_all_sources():
    srcs = {c.source for c in build_chunks()}
    assert "data/policy/company_sw_policy.md" in srcs
    assert "data/policy/price_table.md" in srcs
    assert "data/licenses/license_summaries.md" in srcs
    assert any(s.startswith("data/licenses/originals/") for s in srcs)


def test_gpl_internal_tool(r):
    res = r.search("GPL 사내 도구")
    ban = [c for c in res if c.source.endswith("company_sw_policy.md") and c.section.startswith("3.") and "GPL-2.0" in c.text and "금지" in c.text]
    assert ban, [c.text[:60] for c in res]
    assert res.index(ban[0]) < 3
    assert any(c.section.startswith("1.") and "사내 도구" in c.text for c in res)


def test_lgpl_approval_procedure(r):
    res = r.search("LGPL 승인 절차")
    assert any(c.source.endswith("company_sw_policy.md") and c.section.startswith("4.") for c in res[:3])


def test_bandizip_price(r):
    res = r.search("반디집 Professional 가격")
    assert res[0].kind == "price" and "27,500" in res[0].text


def test_winrar_has_no_price_row(r):
    res = r.search("WinRAR 가격")
    assert not [c for c in res if c.kind == "price"]


def test_other_programs_keep_their_price_rows(r):
    res = r.search("Figma 가격")
    assert any(c.kind == "price" and "180,000" in c.text for c in res)
