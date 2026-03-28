import secrets
from aiohttp import web
from db import get_user

sessions = {}


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    sessions[token] = user_id
    return token


def delete_session(token: str):
    if token in sessions:
        del sessions[token]


def current_user(request):
    token = request.cookies.get("session_token")
    if not token:
        return None

    user_id = sessions.get(token)
    if not user_id:
        return None

    return get_user(user_id)


def require_user(request):
    user = current_user(request)
    if not user:
        raise web.HTTPUnauthorized(text="Not logged in")
    return user
