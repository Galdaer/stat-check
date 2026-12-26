"""Shared helpers for loading service api.py modules without their
third-party dependencies installed (CI runners don't have fastapi/pydantic/
requests). Install minimal stand-ins into sys.modules BEFORE
importlib-loading the service module, so module-level imports and
decorators resolve. The stubs are deliberately dumb - these tests exercise the pure statistics/logic
functions, not FastAPI routing or pydantic validation."""

import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

import requests  # noqa: E402,F401 - the real one, before any stand-in

# weight_goal.py, which nutrition_service.py imports by name as it does in its image.
sys.path.insert(0, str(REPO_ROOT / "api"))


class _StubBaseModel:
    """Attribute-bag stand-in for pydantic.BaseModel - enough for code that
    constructs response models with keyword args and reads them back as
    attributes."""

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


class _StubHTTPException(Exception):
    def __init__(self, status_code, detail=""):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class _StubDockerNotFound(Exception):
    pass


def _stub_query(default=..., **_kwargs):
    return default


class _StubApp:
    """FastAPI() stand-in whose decorators are pass-throughs, so module-level
    @app.get(...)/@app.post(...)/@app.on_event(...) leave the underlying
    functions directly callable."""

    def __init__(self, *args, **kwargs):
        pass

    def _decorator(self, *args, **kwargs):
        def wrap(func):
            return func

        return wrap

    get = _decorator
    middleware = _decorator
    post = _decorator
    delete = _decorator
    put = _decorator
    patch = _decorator
    on_event = _decorator
    exception_handler = _decorator

    def add_middleware(self, *_args, **_kwargs):
        pass


def _install_stubs():
    fastapi_stub = types.ModuleType("fastapi")
    fastapi_stub.FastAPI = _StubApp  # type: ignore[attr-defined]
    fastapi_stub.HTTPException = _StubHTTPException  # type: ignore[attr-defined]
    fastapi_stub.Query = _stub_query  # type: ignore[attr-defined]
    # Response / fastapi.responses: health-metrics-api imports both since
    # 2026-07-12 (PDF and plain-text exports); without them the whole test
    # module failed to import and none of its tests ran.
    fastapi_stub.Response = _StubBaseModel  # type: ignore[attr-defined]
    fastapi_stub.Request = _StubBaseModel  # type: ignore[attr-defined]
    fastapi_stub.Path = _stub_query  # type: ignore[attr-defined]
    fastapi_stub.File = _stub_query  # type: ignore[attr-defined]
    fastapi_stub.UploadFile = _StubBaseModel  # type: ignore[attr-defined]
    sys.modules.setdefault("fastapi", fastapi_stub)
    responses_stub = types.ModuleType("fastapi.responses")
    responses_stub.PlainTextResponse = _StubBaseModel  # type: ignore[attr-defined]
    responses_stub.JSONResponse = _StubBaseModel  # type: ignore[attr-defined]
    sys.modules.setdefault("fastapi.responses", responses_stub)

    sys.modules.setdefault("fastapi.middleware", types.ModuleType("fastapi.middleware"))
    cors_stub = types.ModuleType("fastapi.middleware.cors")
    cors_stub.CORSMiddleware = object  # type: ignore[attr-defined]
    sys.modules.setdefault("fastapi.middleware.cors", cors_stub)

    # Imported by one service each: docker-ctl, fitdays-pipeline, rss-curator.
    docker_stub = types.ModuleType("docker")
    docker_stub.DockerClient = _StubBaseModel  # type: ignore[attr-defined]
    docker_stub.errors = types.SimpleNamespace(NotFound=_StubDockerNotFound)  # type: ignore[attr-defined]
    docker_stub.models = types.SimpleNamespace(  # type: ignore[attr-defined]
        containers=types.SimpleNamespace(Container=_StubBaseModel))
    sys.modules.setdefault("docker", docker_stub)
    for name in ("xlrd", "trafilatura"):
        sys.modules.setdefault(name, types.ModuleType(name))

    pydantic_stub = types.ModuleType("pydantic")
    pydantic_stub.BaseModel = _StubBaseModel  # type: ignore[attr-defined]
    sys.modules.setdefault("pydantic", pydantic_stub)

    requests_stub = types.ModuleType("requests")

    class _RequestException(Exception):
        pass

    def _no_network(*_args, **_kwargs):
        raise _RequestException("network calls are not available in unit tests")

    requests_stub.RequestException = _RequestException  # type: ignore[attr-defined]
    for name in ("ConnectionError", "HTTPError", "Timeout"):
        setattr(requests_stub, name, type(name, (_RequestException,), {}))
    requests_stub.Session = lambda: _StubBaseModel(headers={})  # type: ignore[attr-defined]
    requests_stub.get = _no_network  # type: ignore[attr-defined]
    requests_stub.post = _no_network  # type: ignore[attr-defined]
    requests_stub.delete = _no_network  # type: ignore[attr-defined]
    sys.modules.setdefault("requests", requests_stub)
