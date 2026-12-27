"""FastAPI with no web server: the same decorators, called straight from the app. Nothing listens on the network."""
import inspect
import re
import types
import typing

from fastapi.responses import Response
from pydantic import BaseModel, Rule, ValidationError, convert, plain
class HTTPException(Exception):
    def __init__(self, status_code, detail=None, headers=None): super().__init__(detail); self.status_code, self.detail = status_code, detail
class Request:
    def __init__(self): self.headers, self.client, self.state = {}, None, types.SimpleNamespace()
Query = Path = Rule
class APIRouter:
    def __init__(self, prefix="", **_): self.routes, self.handlers, self.prefix = [], {}, prefix
    def api_route(self, path, methods=("GET",), response_model=None, status_code=200, **_):
        form = re.compile("^" + re.sub(r"\\?\{(\w+)[^}]*\\?\}", r"(?P<\1>[^/]+)", re.sub(r"[.]", r"\\.", self.prefix + path)) + "$")
        def keep(fn):
            for verb in methods: self.routes.append((verb, form, fn, response_model, status_code))
            return fn
        return keep
    def get(self, p, **k): return self.api_route(p, ("GET",), **k)
    def post(self, p, **k): return self.api_route(p, ("POST",), **k)
    def patch(self, p, **k): return self.api_route(p, ("PATCH",), **k)
    def put(self, p, **k): return self.api_route(p, ("PUT",), **k)
    def delete(self, p, **k): return self.api_route(p, ("DELETE",), **k)
class FastAPI(APIRouter):
    def __init__(self, **_): super().__init__()
    def include_router(self, r, **_): self.routes += r.routes
    def exception_handler(self, kind): return lambda fn: self.handlers.setdefault(kind, fn)
    def middleware(self, _): return lambda fn: fn
    def add_middleware(self, *_, **__): pass
    def mount(self, *_, **__): pass
    def on_event(self, _): return lambda fn: fn
    def answer(self, verb, path, query=None, body=None):
        """(status, what came back, its media type or None for plain data)"""
        for v, form, fn, model, code in self.routes:
            m = form.match(path)
            if v != verb or not m: continue
            try:
                hints = typing.get_type_hints(fn, include_extras=True); args = {}
                for name, p in inspect.signature(fn).parameters.items():
                    kind = hints.get(name, typing.Any); rule = p.default if isinstance(p.default, Rule) else Rule(... if p.default is p.empty else p.default)
                    if kind is Request: args[name] = Request(); continue
                    in_path = name in m.groupdict(); given = {**(query or {}), **m.groupdict()}
                    if not in_path and (kind is dict or isinstance(kind, type) and issubclass(kind, BaseModel)): args[name] = convert(kind, body, name); continue
                    if name in given:
                        x = given[name]
                        if typing.get_origin(kind) is list and not isinstance(x, (list, tuple)): x = [x]
                        args[name] = rule.check(convert(kind, x, name), name)
                    elif rule.start() is ...: raise ValidationError(f"{name}: missing")
                    else: args[name] = rule.start()
            except ValidationError as e: return 422, {"detail": e.errors()}, None
            try:
                out = fn(**args)
                if isinstance(out, Response): return out.status_code, out.data if hasattr(out, "data") else out.content, out.media_type
                return code, plain(convert(model, out, "answer") if model else out), None
            except HTTPException as e: return e.status_code, {"detail": e.detail}, None
            except Exception as e:
                for kind, handler in self.handlers.items():
                    if isinstance(e, kind): r = handler(None, e); return r.status_code, r.data, None
                raise
        return 404, {"detail": "Not Found"}, None
    def call(self, verb, path, query=None, body=None): return self.answer(verb, path, query, body)[:2]
