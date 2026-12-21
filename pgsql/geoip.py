#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GeoLite2-City 地區查詢。"""

from __future__ import annotations

import atexit
import ipaddress
import threading
from pathlib import Path
from typing import Optional

_BASE_DIR = Path(__file__).resolve().parent.parent
GEOIP_FILE = _BASE_DIR / "GeoLite2-City.mmdb"

_reader = None
_reader_lock = threading.Lock()


def _reader_instance():
    """懶加載 GeoIP reader，避免每條代理消息重開數據庫。"""
    global _reader
    if _reader is None:
        with _reader_lock:
            if _reader is None:
                if not GEOIP_FILE.is_file():
                    return None
                try:
                    import geoip2.database

                    _reader = geoip2.database.Reader(str(GEOIP_FILE))
                except (ImportError, OSError):
                    return None
    return _reader


def _name(value) -> str:
    names = getattr(value, "names", {}) or {}
    if isinstance(names, dict):
        return names.get("zh-CN") or names.get("en") or ""
    return getattr(value, "name", "") or ""


def lookup_area(ip: object) -> str:
    """按 IP 返回「国家 / 省州 / 城市」，查不到时返回空字符串。"""
    if ip in (None, ""):
        return ""

    reader = _reader_instance()
    if reader is None:
        return ""

    # local_ip 可能是逗號分隔的多個網卡地址，逐個嘗試第一個可定位地址。
    values = ip if isinstance(ip, (list, tuple, set)) else str(ip).split(",")
    for item in values:
        value = str(item).strip()
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if not address.is_global:
            continue

        try:
            result = reader.city(value)
        except Exception:
            continue

        country = _name(result.country)
        region = _name(result.subdivisions.most_specific)
        city = _name(result.city)
        area = " / ".join(part for part in (country, region, city) if part)
        if area:
            return area
    return ""


def close_reader() -> None:
    """關閉進程內共享的 GeoIP reader。"""
    global _reader
    reader = _reader
    _reader = None
    if reader is not None:
        try:
            reader.close()
        except Exception:
            pass


atexit.register(close_reader)


__all__ = ["GEOIP_FILE", "lookup_area", "close_reader"]
