"""Shared card-text polish (owner rule 2026-12-19).

Every line header in every card gets bold markup; live-price lines carry a
dedicated emoji in the formatters themselves. This helper bolds the plain
``• label:`` / ``emoji label:`` prefixes so all pipelines (wallets, VSM,
spot hunter, Ourbit innovation) stay consistent without touching the
historical ``bot/messages_v7.py`` card contracts.
"""
from __future__ import annotations

import re

_LINE_LABEL_RE = re.compile(
    r"^([•]\s*|[^\w\s]{1,4}\s+)(?!<b>)([^:<\n]{1,48}:)", re.M)


def bold_line_labels(text: str) -> str:
    """Bold every un-bolded line-header label (``• حد ضرر اولیه:`` etc.)."""
    return _LINE_LABEL_RE.sub(
        lambda m: f"{m.group(1)}<b>{m.group(2)}</b>", text)
