"""Hosts whose published terms refuse our use stay out of the code and defaults.

docs/decisions.md#upstream-terms-theairtraffic-dropped-2026-11-26
"""
from __future__ import annotations

from pathlib import Path

from app.config import Settings

_APP = Path(__file__).resolve().parents[1] / "app"
# theairtraffic.com terms (2026-10-31): the map's data files "are not a public
# API"; no bulk download of the full feed; personal non-commercial use only.
_REFUSED_HOSTS = ("theairtraffic.com",)


def test_refused_hosts_absent_from_app_code() -> None:
    hits = [
        f"{p.relative_to(_APP)}: {host}"
        for p in _APP.rglob("*.py")
        for host in _REFUSED_HOSTS
        if host in p.read_text(encoding="utf-8")
    ]
    assert hits == []


def test_refused_hosts_absent_from_default_feed_list() -> None:
    default = Settings.model_fields["adsb_feed_urls"].default
    assert not any(h in default for h in _REFUSED_HOSTS)
