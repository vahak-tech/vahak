"""Admin API routes for inspecting, installing, and removing commercial licenses."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from vahak.api import deps, views
from vahak.api.deps import Admin, app_state
from vahak.api.errors import ApiError
from vahak.commercial.keys import LicenseError
from vahak.commercial.schedules.api import router as schedules_router
from vahak.commercial.store import (
    current_entitlements,
    current_token,
    install_license,
    remove_license,
)
from vahak_protocol.errors import ErrorCode

router = APIRouter(prefix="/api", dependencies=[Depends(deps.admin)])
router.include_router(schedules_router)
Who = Depends(deps.admin)


class InstallLicenseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    license_key: str = Field(min_length=1, max_length=16_384)


@router.get("/license")
async def get_license(request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.read() as session:
        token = await current_token(session)
        ent = await current_entitlements(session, state.config)
    return {
        "installed": bool(token),
        "license": views.entitlements(ent, read_only=who.user.read_only),
    }


@router.put("/license")
async def put_license(body: InstallLicenseInput, request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        try:
            ent = await install_license(
                session,
                state.config,
                body.license_key,
                org_id=who.org_id,
                user_id=who.user.id,
            )
        except LicenseError as exc:
            raise ApiError(ErrorCode.invalid_request, str(exc)) from exc
    state.wake_scheduler()
    state.hub.publish(who.org_id, "license", None)
    return {"installed": True, "license": ent.model_dump(mode="json")}


@router.delete("/license")
async def delete_license(request: Request, who: Admin = Who):
    state = app_state(request)
    async with state.db.write() as session:
        ent = await remove_license(session, org_id=who.org_id, user_id=who.user.id)
    state.wake_scheduler()
    state.hub.publish(who.org_id, "license", None)
    return {"installed": False, "license": ent.model_dump(mode="json")}
