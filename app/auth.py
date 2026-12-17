"""Sign-in for the whole app: one username and password, set in .env.

APP_USERNAME / APP_PASSWORD   the login. Until both are set, the login page says so
                               and nothing else in the app can be opened.
SESSION_SECRET                optional; signs the sign-in cookie. When empty it's derived
                               from the login, so changing the password signs everyone out.
SESSION_DAYS                  how long a sign-in lasts (default 7).

The cookie holds "username|expiry|signature" (HMAC-SHA256), is HttpOnly and SameSite=Lax.
After 5 wrong passwords from one address, sign-in from it pauses for 5 minutes.
"""
import hashlib
import hmac
import os
import threading
import time

COOKIE = "jobhunt_session"
MAX_FAILS, LOCK_SECONDS = 5, 300
_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()


def configured() -> bool:
    return bool(os.getenv("APP_USERNAME") and os.getenv("APP_PASSWORD"))


def _secret() -> bytes:
    s = os.getenv("SESSION_SECRET")
    if s:
        return s.encode()
    base = f"jobhunt-session\0{os.getenv('APP_USERNAME', '')}\0{os.getenv('APP_PASSWORD', '')}"
    return hashlib.sha256(base.encode()).digest()


def _sign(payload: str) -> str:
    return hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()


def max_age() -> int:
    return int(float(os.getenv("SESSION_DAYS", "7")) * 86400)


def check_password(username: str, password: str) -> bool:
    if not configured():
        return False
    ok_user = hmac.compare_digest(username.encode(), os.environ["APP_USERNAME"].encode())
    ok_pass = hmac.compare_digest(password.encode(), os.environ["APP_PASSWORD"].encode())
    return ok_user and ok_pass


def make_cookie(username: str) -> str:
    payload = f"{username}|{int(time.time()) + max_age()}"
    return f"{payload}|{_sign(payload)}"


def user_from_cookie(value: str | None) -> str | None:
    if not value or not configured():
        return None
    try:
        username, expiry, sig = value.rsplit("|", 2)
    except ValueError:
        return None
    if not hmac.compare_digest(sig, _sign(f"{username}|{expiry}")):
        return None
    if not expiry.isdigit() or int(expiry) < time.time() or username != os.environ["APP_USERNAME"]:
        return None
    return username


# ---------- slowing down password guessing ----------
def locked_for(ip: str) -> int:
    """Seconds until this address may try again (0 = now)."""
    with _fails_lock:
        recent = [t for t in _fails.get(ip, []) if t > time.time() - LOCK_SECONDS]
        _fails[ip] = recent
        if len(recent) < MAX_FAILS:
            return 0
        return int(recent[0] + LOCK_SECONDS - time.time()) + 1


def record_failure(ip: str):
    with _fails_lock:
        _fails.setdefault(ip, []).append(time.time())


def clear_failures(ip: str):
    with _fails_lock:
        _fails.pop(ip, None)
