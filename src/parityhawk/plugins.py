"""Optional ParityHawk Pro add-on. The free core works the same without it."""

_cache = {}


def installed():
    if "mod" not in _cache:
        try:
            import parityhawk_pro
            _cache["mod"] = parityhawk_pro
        except ImportError:
            _cache["mod"] = None
    return _cache["mod"]


def pro():
    """The Pro module if it is installed AND has a valid licence, else None."""
    m = installed()
    if m is None:
        return None
    try:
        return m if m.licensed() else None
    except Exception:
        return None


def reset():
    _cache.clear()
