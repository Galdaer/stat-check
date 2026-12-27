class FastMCP:
    """Connectors for AI apps need a server, so on a phone their tools are never offered."""
    def __init__(self, *_, **__): pass
    def tool(self, *a, **__): return a[0] if a and callable(a[0]) else lambda fn: fn
    def http_app(self, *_, **__): return type("App", (), {"lifespan": None})()
    def __getattr__(self, _): return lambda *a, **k: (lambda fn: fn)
