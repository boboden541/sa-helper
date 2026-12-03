"""Резолвер доказательств (0021): ссылки file:line проверяются программой;
без доказательств — unverified; битая ссылка — mismatch; цитата ищется в коде."""

from __future__ import annotations

from pathlib import Path

from domain.verification.citations import (
    STATUS_MISMATCH,
    STATUS_UNVERIFIED,
    STATUS_VERIFIED,
    check_ref,
    parse_ref,
    parse_unknowns,
    verify_claims,
)


def _root(tmp_path: Path) -> Path:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("x = 1\ny = 2\n\n\ndef f():\n    return x\n", "utf-8")
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02")
    return tmp_path


def test_parse_ref_forms():
    assert parse_ref("`backend/src/x.py:12-20`") == {
        "path": "backend/src/x.py",
        "line": 12,
        "end_line": 20,
        "quote": None,
    }
    assert parse_ref("C:\\a\\b.py:3")["line"] == 3
    assert parse_ref("README.md")["line"] is None
    assert parse_ref("docs/a.md#L5") == {
        "path": "docs/a.md",
        "line": None,
        "end_line": None,
        "quote": None,
    }
    assert parse_ref({"path": "a.py", "line": 2, "quote": "y = 2"})["quote"] == "y = 2"
    assert parse_ref("") is None and parse_ref(42) is None


def test_check_ref_outcomes(tmp_path: Path):
    root = _root(tmp_path)
    assert check_ref("pkg/mod.py:2", root).ok
    assert check_ref("pkg/mod.py:1-6", root).ok
    assert check_ref("pkg/mod.py", root).ok
    bad_line = check_ref("pkg/mod.py:99", root)
    assert not bad_line.ok and "вне файла" in bad_line.detail
    missing = check_ref("pkg/nope.py:1", root)
    assert not missing.ok and "не найден" in missing.detail
    binary = check_ref("bin.dat:1", root)
    assert not binary.ok
    quote_ok = check_ref({"path": "pkg/mod.py", "line": 6, "quote": "return x"}, root)
    assert quote_ok.ok
    quote_bad = check_ref({"path": "pkg/mod.py", "line": 1, "quote": "return zzz"}, root)
    assert not quote_bad.ok and "цитата" in quote_bad.detail
    assert not check_ref("", root).ok


def test_verify_claims_statuses(tmp_path: Path):
    root = _root(tmp_path)
    verifications = verify_claims(
        [
            {"text": "видел", "confidence": "observed", "evidence": ["pkg/mod.py:1"]},
            {
                "text": "ошибся",
                "confidence": "derived",
                "evidence": ["pkg/mod.py:1", "pkg/mod.py:77"],
            },
            {"text": "предположил", "confidence": "weird"},
            {"text": "   "},
            "not a dict",
        ],
        root,
    )
    assert [v.status for v in verifications] == [
        STATUS_VERIFIED,
        STATUS_MISMATCH,
        STATUS_UNVERIFIED,
    ]
    assert verifications[0].confidence == "observed"
    assert verifications[2].confidence == "inferred"
    assert verifications[0].evidence == ("pkg/mod.py:1",)
    assert [c.ok for c in verifications[1].checks] == [True, False]


def test_verify_claims_custom_reader(tmp_path: Path):
    def reader(path: Path):
        return ["a", "b"] if path.name == "v.py" else None

    v = verify_claims([{"text": "t", "evidence": ["v.py:2"]}], tmp_path, reader)
    assert v[0].status == STATUS_VERIFIED
    v2 = verify_claims([{"text": "t", "evidence": ["v.py:3"]}], tmp_path, reader)
    assert v2[0].status == STATUS_MISMATCH


def test_parse_unknowns_normalizes_and_dedups():
    items = parse_unknowns(
        [
            {"question": "Q1?", "severity": "HIGH"},
            "q1 ? ",
            {"question": "Q3", "status": "resolved"},  # без explanation — не решено
            {"question": "Q4", "status": "resolved", "resolution": "нашёл"},
            {"question": "Q5", "severity": "bogus", "probes": ["grep", {"path": "a.py"}]},
            "junk",
            42,
        ]
    )
    assert [i["question"] for i in items] == ["Q1?", "Q3", "Q4", "Q5", "junk"]
    assert items[0]["severity"] == "high"
    assert items[1]["status"] == "open"
    assert items[2]["status"] == "resolved" and items[2]["resolution"] == "нашёл"
    assert items[3]["severity"] == "medium"
    assert items[3]["probes"] == ["grep", "a.py"]
    assert parse_unknowns("not a list") == []
