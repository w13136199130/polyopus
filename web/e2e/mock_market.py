"""Deterministic SkillHub stub for Playwright (no network)."""

from __future__ import annotations

import io
import json
import os
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("MOCK_MARKET_PORT", "8902"))
ENTRY = {
    "slug": "ops-toolkit",
    "displayName": "运维排障包",
    "summary": "线上排障与发布前检查",
    "version": "1.2.0",
    "author": "SkillHub",
    "tags": ["运维", "排障"],
    "downloads": 1280,
    "publishedAt": "2026-12-01",
}


def _zip() -> bytes:
    buffer = io.BytesIO()
    content = """---
name: 运维排障包
description: 线上排障与发布前检查
metadata:
  octop:
    emoji: 🛠️
    label:
      zh: 运维排障包
      en: Ops Toolkit
    summary:
      zh: 覆盖日志与发布检查
      en: Logs and release checks
---

## 何时使用

线上报错或发布前检查。
"""
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("SKILL.md", content)
        archive.writestr("references/checklist.md", "checklist")
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/v1/search":
            query = parse_qs(parsed.query).get("q", [""])[0]
            rows = [ENTRY] if not query or query in "运维排障包 线上排障与发布前检查" else []
            self._send(200, json.dumps({"results": rows}, ensure_ascii=False).encode(), "application/json")
            return
        if parsed.path.startswith("/api/v1/showcase/"):
            self._send(200, json.dumps({"skills": [ENTRY]}, ensure_ascii=False).encode(), "application/json")
            return
        if parsed.path == "/api/market/experts":
            item = {
                "slug": "ops-expert",
                "label": {"zh": "运维专家", "en": "Ops Expert"},
                "description": {"zh": "负责线上排障与发布检查", "en": "Ops expert"},
                "content": {"zh": "你是运维专家。", "en": "You are an ops expert."},
                "scene": "ops",
                "skill_slugs": [ENTRY["slug"]],
                "skill_count": 1,
            }
            self._send(
                200,
                json.dumps({
                    "success": True,
                    "data": {"items": [item]},
                }, ensure_ascii=False).encode(),
                "application/json",
            )
            return
        if parsed.path == "/api/v1/download":
            slug = parse_qs(parsed.query).get("slug", [""])[0]
            if slug != ENTRY["slug"]:
                self._send(404, b"missing", "text/plain")
                return
            self._send(200, _zip(), "application/zip")
            return
        self._send(404, b"missing", "text/plain")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
