class _No:
    def __getattr__(self, n): raise ImportError("no pictures here")
Image = _No(); ImageOps = _No()
class UnidentifiedImageError(OSError): pass
