"""独立 OCR 进程的本机协议；文档内容仅留在本机。"""

import json
import os
import sys
from dataclasses import asdict

from .ocr import OcrBlock, OcrUnavailable, PaddleStructureBackend


def handle_request(backend, request, on_partial=None):
    if (not isinstance(request, dict) or set(request) != {"pdf_path", "page"}
            or not isinstance(request["pdf_path"], str) or not request["pdf_path"]
            or len(request["pdf_path"]) > 4096 or isinstance(request["page"], bool)
            or not isinstance(request["page"], int) or request["page"] < 1):
        return {"ok": False, "kind": "failed", "message": "OCR 请求无效"}
    try:
        def serialize(blocks):
            if (not isinstance(blocks, list) or len(blocks) > 10000
                    or any(not isinstance(block, OcrBlock) or block.page_number != request["page"] for block in blocks)):
                raise ValueError("OCR 页面结果无效")
            return [asdict(block) for block in blocks]
        def forward(blocks):
            if on_partial is not None:
                on_partial({"ok": True, "partial": True, "blocks": serialize(blocks)})
        method = getattr(backend, "extract_page_with_partial", None)
        blocks = (method(request["pdf_path"], request["page"], forward) if callable(method)
                  else backend.extract_page(request["pdf_path"], request["page"]))
        return {"ok": True, "blocks": serialize(blocks)}
    except OcrUnavailable as exc:
        return {"ok": False, "kind": "unavailable", "message": str(exc)[:300]}
    except Exception as exc:
        return {"ok": False, "kind": "failed", "message": str(exc)[:300]}


def main():
    # Paddle 及其原生库可能直接写 stdout；协议使用独立 fd，普通日志不混入结果。
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    backend = PaddleStructureBackend()
    def write_response(result):
        payload = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > 2 * 1024 * 1024 - 1:
            payload = b'{"ok":false,"kind":"failed","message":"OCR response too large"}'
        protocol.write(payload + b"\n")
    while True:
        line = sys.stdin.buffer.readline(16385)
        if not line:
            break
        try:
            if len(line) > 16384 or not line.endswith(b"\n"):
                break
            result = handle_request(backend, json.loads(line), write_response)
            write_response(result)
        except (ValueError, TypeError, UnicodeDecodeError):
            protocol.write(b'{"ok":false,"kind":"failed","message":"invalid request"}\n')


if __name__ == "__main__":
    main()
