"""Compose the room HTTP API without changing its public paths."""

from fastapi import APIRouter

from app.api.room import expression, game, investigation, lobby, player

router = APIRouter()
for module in (lobby, game, investigation, player, expression):
    router.include_router(module.router, prefix="/rooms")
