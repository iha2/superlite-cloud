"""The cookie JSON API under /web/api: every module here that exports `router` is mounted."""
from __future__ import annotations

import importlib
import pkgutil

from fastapi import APIRouter, Depends, Request
from fastapi.routing import APIRoute

from . import common

PREFIX = "/web/api"


def make_router(deps: dict) -> APIRouter:
    """`deps` holds at least `store` and `settings`; other modules read what else they need from it."""

    async def guard(request: Request) -> None:
        request.state.webdeps = deps
        if request.method in common.UNSAFE:
            common.check_origin(request)

    out = APIRouter(prefix=PREFIX, route_class=common.JsonRoute, dependencies=[Depends(guard)])
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda i: i.name):
        if info.name == "common":
            continue
        sub = getattr(importlib.import_module(f"{__name__}.{info.name}"), "router", None)
        if sub is None:
            continue
        for r in sub.routes:
            if isinstance(r, APIRoute):  # re-added so every route gets JsonRoute
                out.add_api_route(r.path, r.endpoint, methods=list(r.methods), name=r.name,
                                  status_code=r.status_code, response_class=r.response_class,
                                  dependencies=list(r.dependencies))
    _mount_product(out, deps)
    return out


def _mount_product(out: APIRouter, deps: dict) -> None:
    """The product routes live in product.py (written separately): mounted when the module exists."""
    try:
        from . import product
    except ModuleNotFoundError as e:
        if e.name != f"{__name__}.product":
            raise
        return
    product.register(out, deps)
