"""ПСИ не утверждает автоматическую проверку без ссылки на её результат (FNR-22 4.1.5).

AH-384: документ сообщил владельцу «точная сверка вычисленными стилями
выполнена автоматом при приёмке истории», хотя такой проверки никто не делал.
Регистрация версии отклоняет фразу об уже выполненной автоматической проверке,
если рядом (в том же предложении) нет ссылки «check:<пачка>» на зелёную пачку
проверок истории или её детей.
"""

from __future__ import annotations

import re

from domain.model.validators import DomainError
from domain.verification.citations import parse_record_ref
from sqlalchemy.ext.asyncio import AsyncSession

_NOUN = r"(?:сверк|проверк|тест)\w*"
_DONE = r"(?:выполнен|проведен|сделан|пройден|подтвержд[её]н)\w*"
_AUTO = r"(?:автомат\w*|программ\w*|скрипт\w*)"
# «сверка … выполнена автоматом», «автоматические проверки … пройдены»,
# «сверка автоматически выполнена» — завершённая проверка, а не поведение продукта
_AUTOMATED_DONE = re.compile(
    rf"{_NOUN}[^.!?]{{0,80}}?{_DONE}\s+(?:\w+\s+){{0,2}}{_AUTO}"
    rf"|{_AUTO}\s+(?:\w+\s+){{0,2}}{_NOUN}[^.!?]{{0,60}}?{_DONE}"
    rf"|{_NOUN}[^.!?]{{0,60}}?{_AUTO}\s+(?:\w+\s+)?{_DONE}",
    re.IGNORECASE,
)
_CHECK_LINK = re.compile(r"check:[0-9a-fA-F-]{4,36}(?:/[\w.:-]{1,32})?")
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]?")


def _texts(sections: list[dict], preamble_md: str | None) -> list[str]:
    out = [preamble_md or ""]
    for section in sections or []:
        out.append(str(section.get("heading") or ""))
        for item in section.get("items", []) or []:
            out += [str(item.get("action") or ""), str(item.get("expected") or "")]
    return [t for t in out if t.strip()]


def automated_claims(sections: list[dict], preamble_md: str | None) -> list[tuple[str, list]]:
    """[(предложение, ссылки check: в нём)] для фраз об автоматической проверке."""
    found: list[tuple[str, list]] = []
    for text in _texts(sections, preamble_md):
        for sentence in _SENTENCE.findall(text):
            if _AUTOMATED_DONE.search(sentence):
                found.append((sentence.strip(), _CHECK_LINK.findall(sentence)))
    return found


async def reject_unlinked_automated_claims(
    session: AsyncSession, story, sections: list[dict], preamble_md: str | None
) -> None:
    """DomainError — фраза об автоматической проверке без действующей ссылки."""
    claims = automated_claims(sections, preamble_md)
    if not claims:
        return
    from usecase.task.record_refs import resolve_record_refs

    refs = [r for _s, links in claims for r in links if parse_record_ref(r)]
    resolved = await resolve_record_refs(session, story, refs)
    for sentence, links in claims:
        ok = [r for r in links if resolved.get(r) is not None and resolved[r].ok]
        if not ok:
            detail = "; ".join(f"{r}: {resolved[r].detail}" for r in links if r in resolved)
            raise DomainError(
                "ПСИ утверждает автоматическую проверку без ссылки на её результат: «"
                + sentence[:200]
                + "». Добавь в то же предложение ссылку check:<пачка> на зелёную пачку "
                "проверок истории или убери утверждение" + (f" ({detail})" if detail else "")
            )
