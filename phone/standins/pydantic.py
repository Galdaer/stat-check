"""The parts of pydantic Stat Check uses, in plain Python: typed fields, defaults, nested models, checks.

pydantic's own core is compiled, and no build of it for Android is published. tests_phone holds this to
the real one's answers."""
import re, types, typing
from datetime import date, datetime
_NONE = object()
class Rule:
    """A Field, Query or Path: a default and what the value must be."""
    def __init__(self, default=..., default_factory=None, **rules): self.default, self.factory, self.rules = default, default_factory, rules
    def start(self): return self.factory() if self.factory else self.default
    def check(self, v, where):
        r = self.rules; bad = None
        if v is None: return v
        size = len(v) if hasattr(v, "__len__") else None
        if r.get("gt") is not None and not v > r["gt"]: bad = f"Input should be greater than {r['gt']}"
        elif r.get("ge") is not None and not v >= r["ge"]: bad = f"Input should be greater than or equal to {r['ge']}"
        elif r.get("lt") is not None and not v < r["lt"]: bad = f"Input should be less than {r['lt']}"
        elif r.get("le") is not None and not v <= r["le"]: bad = f"Input should be less than or equal to {r['le']}"
        elif size is not None and size < (r.get("min_length") or 0): bad = "too short"
        elif size is not None and r.get("max_length") is not None and size > r["max_length"]: bad = "too long"
        elif r.get("pattern") and not re.search(r["pattern"], v): bad = "wrong form"
        elif isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))) and (r.get("allow_inf_nan") is False or any(k in r for k in ("gt", "ge", "lt", "le"))): bad = "not a number"
        if bad: raise ValidationError(f"{where}: {bad}")
        return v
def Field(default=..., **rules): return Rule(default, **rules)
def ConfigDict(**k): return k
class SecretStr(str):
    def get_secret_value(self): return str.__str__(self)
    def __repr__(self): return "SecretStr('**********')"
class AwareDatetime(datetime): pass
class ValidationError(ValueError):
    def errors(self):
        where, _, what = str(self).partition(": ")
        return [{"type": "value_error", "loc": [where], "msg": what}]
def convert(kind, v, where):
    origin, args = typing.get_origin(kind), typing.get_args(kind)
    if kind is typing.Any: return v
    if origin is typing.Annotated:
        v = convert(args[0], v, where)
        for a in args[1:]:
            if isinstance(a, Rule): a.check(v, where)
        return v
    if kind is SecretStr:
        if isinstance(v, str): return SecretStr(v)
        raise ValidationError(f"{where}: not text")
    if kind is AwareDatetime:
        v = convert(datetime, v, where)
        if v.tzinfo is None: raise ValidationError(f"{where}: needs a time zone")
        return v
    if kind is dict or kind is list:
        if isinstance(v, kind): return v
        raise ValidationError(f"{where}: not a {kind.__name__}")
    if origin in (typing.Union, types.UnionType):
        if v is None and type(None) in args: return None
        for exact in (a for a in args if isinstance(a, type) and type(v) is a): return v
        for a in args:
            if a is type(None): continue
            try: return convert(a, v, where)
            except ValidationError as e: last = e
        raise last
    if origin is typing.Literal:
        if v in args: return v
        raise ValidationError(f"{where}: not one of {args}")
    if origin in (list, tuple, set):
        if not isinstance(v, (list, tuple, set)): raise ValidationError(f"{where}: not a list")
        if origin is tuple and args and args[-1] is not Ellipsis:
            if len(v) != len(args): raise ValidationError(f"{where}: needs {len(args)} values")
            return tuple(convert(a, x, where) for a, x in zip(args, v))
        return [convert(args[0], x, where) for x in v] if origin is list and args else v
    if origin is dict:
        if not isinstance(v, dict): raise ValidationError(f"{where}: not a dict")
        return {convert(args[0], k, where): convert(args[1], x, where) for k, x in v.items()}
    if isinstance(kind, type) and issubclass(kind, BaseModel):
        if isinstance(v, kind): return v
        if isinstance(v, BaseModel): v = dict(v.__dict__)
        if isinstance(v, dict): return kind(**v)
        raise ValidationError(f"{where}: not a {kind.__name__}")
    if v is None: raise ValidationError(f"{where}: missing")
    try:
        if kind is bool:
            if isinstance(v, bool): return v
            return {"true": True, "1": True, "false": False, "0": False}[str(v).lower()]
        if kind is int:
            f = float(v)
            if f != int(f): raise ValueError
            return int(v) if not isinstance(v, float) else int(f)
        if kind is float: return float(v)
        if kind is str:
            if not isinstance(v, str): raise ValueError
            return str.__str__(v)
        if issubclass(kind, datetime): return v if isinstance(v, datetime) else datetime.fromisoformat(v)
        if issubclass(kind, date): return v if isinstance(v, date) else kind.fromisoformat(v)
    except (ValueError, KeyError, TypeError): raise ValidationError(f"{where}: not a {kind.__name__}") from None
    return v
class BaseModel:
    model_config = {}
    def __init__(self, **given):
        self.__dict__["model_fields_set"] = set(); known = self._fields(); extra = set(given) - set(known)
        if extra and self.model_config.get("extra") == "forbid": raise ValidationError(f"{sorted(extra)[0]}: not expected")
        for name, kind in known.items():
            rule = getattr(type(self), name, _NONE); rule = rule if isinstance(rule, Rule) else Rule(... if rule is _NONE else rule)
            if name in given: v = rule.check(convert(kind, given[name], name), name); self.model_fields_set.add(name)
            else:
                v = rule.start()
                if v is ...: raise ValidationError(f"{name}: missing")
                if isinstance(v, (list, dict)): v = type(v)(v)
            self.__dict__[name] = v
    @classmethod
    def _fields(cls):
        if "_hints" not in cls.__dict__: cls._hints = {k: v for k, v in typing.get_type_hints(cls, include_extras=True).items() if not k.startswith(("_", "model_"))}
        return cls._hints
    def model_dump(self, exclude_unset=False, exclude_none=False, mode="python", **_):
        out = _dump(self, exclude_unset, exclude_none); return plain(out) if mode == "json" else out
def _dump(v, unset, none):
    if isinstance(v, BaseModel): return {k: _dump(v.__dict__[k], unset, none) for k in v._fields() if not (unset and k not in v.model_fields_set) and not (none and v.__dict__[k] is None)}
    if isinstance(v, dict): return {k: _dump(x, unset, none) for k, x in v.items() if not (none and x is None)}
    if isinstance(v, (list, tuple, set)): return type(v)(_dump(x, unset, none) for x in v)
    return v
def plain(v):
    if isinstance(v, BaseModel): return {k: plain(v.__dict__[k]) for k in v._fields()}
    if isinstance(v, dict): return {str(k): plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)): return [plain(x) for x in v]
    if isinstance(v, datetime):
        t = v.isoformat(); return t[:-6] + "Z" if t.endswith("+00:00") else t
    if isinstance(v, date): return v.isoformat()
    return v
