from typing import Annotated

from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.api.deps import ADMIN_COOKIE, DatabaseDep, ViewerDep
from app.config import get_settings
from app.services import auth
from app.services.limits import client_ip, enforce

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Login(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@router.get("/me")
def me(viewer: ViewerDep) -> dict[str, bool]:
    return {"admin": viewer.is_admin, "login_available": bool(get_settings().admin_password_hash)}


@router.post("/login", status_code=204)
async def login(body: Login, request: Request, response: Response, db: DatabaseDep) -> None:
    settings = get_settings()
    enforce(f"login:{client_ip(request)}", settings.login_attempts_per_15_minutes, 15 * 60)
    if not settings.admin_password_hash:
        raise HTTPException(status_code=404, detail="The panel login is not set up on this server.")
    # scrypt takes a moment on purpose: off the event loop.
    if not await run_in_threadpool(auth.verify_password, body.password, settings.admin_password_hash):
        raise HTTPException(status_code=401, detail="Wrong password.")
    token = await run_in_threadpool(auth.create_session, db)
    response.set_cookie(
        ADMIN_COOKIE, token, max_age=settings.admin_session_hours * 3600, httponly=True, samesite="strict",
        secure=settings.cookie_secure,
    )


@router.post("/logout", status_code=204)
def logout(response: Response, db: DatabaseDep, token: Annotated[str | None, Cookie(alias=ADMIN_COOKIE)] = None) -> None:
    auth.end_session(db, token)
    response.delete_cookie(ADMIN_COOKIE)
