class Response:
    media_type = None
    def __init__(self, content=None, status_code=200, headers=None, media_type=None, **_): self.content, self.status_code, self.headers, self.media_type = content, status_code, dict(headers or {}), media_type or self.media_type
    def set_cookie(self, *_, **__): pass
class JSONResponse(Response):
    def __init__(self, content=None, status_code=200, **k): super().__init__(content, status_code, **k); self.data = content
class PlainTextResponse(Response): media_type = "text/plain"
class HTMLResponse(Response): media_type = "text/html"
class RedirectResponse(Response): pass
class StreamingResponse(Response): pass
class FileResponse(Response): pass
