"""Which user the current code is running for.

Web requests get it from the session cookie (set by the middleware in server.py). Background threads have no
request, so they set it themselves from the job, recording or post they are working on. Every module that
touches user data asks here, which is what keeps one user's creators, clips and accounts away from
another's."""
import collections
import contextlib
import contextvars

_uid = contextvars.ContextVar("peakcut_uid", default=None)
_ai_key = contextvars.ContextVar("peakcut_ai_key", default=None)


class NoUser(RuntimeError):
    pass


def uid() -> str:
    u = _uid.get()
    if u is None:
        raise NoUser("No signed-in user in this context")
    return u


def uid_or_none():
    return _uid.get()


def set_uid(u):
    """For a thread that works for one user for its whole life."""
    _uid.set(u)


def ai_key() -> str:
    """The AI key explicitly assigned to this thread/job, or None."""
    return _ai_key.get()


def set_ai_key(k: str):
    """Set the AI key for this job/context."""
    return _ai_key.set(k)


def reset_ai_key(token):
    """Restore previous AI key context."""
    if token is not None:
        _ai_key.reset(token)


@contextlib.contextmanager
def as_user(u):
    token = _uid.set(u)
    try:
        yield
    finally:
        _uid.reset(token)


def bind(fn):
    """Wrap fn so it runs as the current user and assigned AI key, even on another thread."""
    u = _uid.get()
    k = _ai_key.get()

    def run(*a, **kw):
        token_u = _uid.set(u)
        token_k = _ai_key.set(k)
        try:
            return fn(*a, **kw)
        finally:
            _ai_key.reset(token_k)
            _uid.reset(token_u)

    return run


# A number per user that goes up whenever something they can see changes (a job, a creator, an account).
# The page sends back the number it last saw; if it is the same, the server answers "nothing new" without
# touching the disk or building anything. With many people online this is what keeps the page checks cheap.
_ver = collections.defaultdict(int)


def bump(u=None):
    u = u or _uid.get()
    if u:
        _ver[u] += 1


def version(u=None) -> int:
    return _ver[u or uid()]
