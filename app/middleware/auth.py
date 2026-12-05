from __future__ import annotations

import bcrypt
import hashlib
import hmac
from fastapi import HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from starlette.status import HTTP_401_UNAUTHORIZED

from app.config import get_settings

security = HTTPBasic()

_COOKIE_VALUE = "authenticated"
# 会话有效期 7 天；SECRET_KEY 未配置时从 ADMIN_PASSWORD 派生，保证零配置下也不可伪造
_SESSION_MAX_AGE = 7 * 24 * 3600


def _hash_password(password: str) -> str:
    """Hash a password with bcrypt."""
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def _verify_password(plain: str, hashed: str) -> bool:
    """Verify a password against its hash."""
    return bcrypt.checkpw(plain.encode('utf-8'), hashed.encode('utf-8'))


def _secret_key() -> bytes:
    settings = get_settings()
    base = settings.secret_key or settings.admin_password
    return hashlib.sha256(("gitedutracker-session:" + base).encode("utf-8")).digest()


def _sign_session() -> str:
    """生成 HMAC 签名的会话 cookie 值：authenticated.<hex-signature>"""
    sig = hmac.new(_secret_key(), _COOKIE_VALUE.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{_COOKIE_VALUE}.{sig}"


def _is_valid_session(cookie: str) -> bool:
    value, _, sig = cookie.rpartition(".")
    if value != _COOKIE_VALUE or not sig:
        return False
    expected = hmac.new(_secret_key(), value.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def require_auth(request: Request) -> None:
    settings = get_settings()
    if not settings.require_auth:
        return
    session = request.cookies.get("session")
    if not session or not _is_valid_session(session):
        raise HTTPException(
            status_code=HTTP_401_UNAUTHORIZED,
            detail="未登录",
        )


def login_endpoint(
    credentials: HTTPBasicCredentials = Depends(security),
) -> JSONResponse:
    settings = get_settings()
    if not settings.require_auth:
        return JSONResponse(content={"detail": "未启用认证"})
    # Support both plain text and bcrypt hashed passwords
    stored = settings.admin_password
    supplied = credentials.password
    if stored.startswith('$2b$') or stored.startswith('$2a$'):
        # bcrypt hash
        ok = _verify_password(supplied, stored)
    else:
        # Plain text fallback（常数时间比较防时序侧信道）
        ok = hmac.compare_digest(supplied.encode("utf-8"), stored.encode("utf-8"))
    if not ok:
        raise HTTPException(
            status_code=HTTP_401_UNAUTHORIZED,
            detail="密码错误",
        )
    response = JSONResponse(content={"detail": "登录成功"})
    response.set_cookie(
        key="session", value=_sign_session(),
        httponly=True, samesite="lax", max_age=_SESSION_MAX_AGE,
    )
    return response


def hash_admin_password(password: str) -> str:
    """Hash admin password with bcrypt. Call this once after setting ADMIN_PASSWORD."""
    return _hash_password(password)
