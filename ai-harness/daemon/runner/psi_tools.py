"""Регистрация ПСИ агентом (решение владельца 22.12 «ПСИ регистрирует ИИ»).

Инструмент mcp__harness__register_psi: агент передаёт payload (файл из
.harness/plans/<код>/, записанный им же при составлении документа, — или
секции инлайн); демон регистрирует версию доверенным колбэком домена
(psi_uc.create_version) — БЕЗ HTTP на защищённые порты, которые политика
команд запрещает агентам (щит FNR-18, инцидент AH-374: 6 отказов на curl
POST :8000). Отдельный модуль — лимит 800 строк на файл (барьер).
"""

from __future__ import annotations

import json
from pathlib import Path


def _resolve_payload_file(req, rel_path: str) -> Path | None:
    """Файл payload'а ищется от cwd прогона, затем от корня проекта
    (план может лежать в главном checkout — канон досье)."""
    bases = []
    for base in (req.cwd_path, req.worktree_path, req.outputs_agent_root):
        if base:
            bases.append(Path(str(base)))
    name = rel_path.lstrip("/\\")
    for base in bases:
        cand = base / name
        if cand.is_file():
            return cand
    for base in bases:  # вложенный путь без ведущего каталога
        cand = base / Path(name).name
        if cand.is_file():
            return cand
    return None


def psi_register_impl(req):
    """mcp__harness__register_psi: payload_file (путь к json) либо секции
    инлайн ({sections: [...], preambleMd: str}). Возвращает версию документа.
    Человек не участвует — регистрация выполняется агентом через доверенный
    колбэк демона (решение владельца 22.12)."""

    async def register_psi(args, ctx=None):
        if req.register_psi is None:
            return {"content": [{"type": "text", "text": "инструмент не подключён"}]}
        data = args or {}
        sections = data.get("sections")
        preamble = data.get("preamble_md") or data.get("preambleMd")
        payload_file = str(data.get("payload_file") or "").strip()
        if not sections and payload_file:
            path = _resolve_payload_file(req, payload_file)
            if path is None:
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": "payload_file не найден ни от cwd, "
                            f"ни от корня проекта: {payload_file}",
                        }
                    ]
                }
            try:
                parsed = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as err:
                return {"content": [{"type": "text", "text": f"payload не читается: {err}"}]}
            sections = parsed.get("sections")
            preamble = preamble or parsed.get("preambleMd")
        if not isinstance(sections, list) or not sections:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "нужен payload_file (путь к json из .harness/plans/<код>/) "
                        "или непустой sections[]",
                    }
                ]
            }
        try:
            result = await req.register_psi(sections, preamble)
        except Exception as err:  # noqa: BLE001 — отказ текстом, не сбой прогона
            return {
                "content": [{"type": "text", "text": f"регистрация не прошла: {str(err)[:300]}"}]
            }
        version = result.get("version")
        await req.emit(
            "system",
            text=f"ПСИ зарегистрирован агентом: версия {version} "
            f"({len(sections)} секций) — человек не участвует",
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"ПСИ зарегистрирован: версия {version}. "
                    "Дальше — по канону этапа (зеркало/ревизия/сквозной прогон).",
                }
            ]
        }

    return register_psi
