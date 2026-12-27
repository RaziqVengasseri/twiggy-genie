"""REST routes the web app uses for the cart panel, menus and the orders page.

They call exactly the same engine functions as the MCP tools, so every guardrail applies here too.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from app.api.deps import require_auth
from app.auth.service import AuthContext
from app.commerce import approvals, catalog, orders
from app.commerce import cart as cart_svc
from app.commerce.errors import CommerceError
from app.commerce.views import CartMutationOut, CartOut, MenuOut, OrderListOut, OrderOut, SearchOut
from app.db import session_scope

router = APIRouter()


class AddItemIn(BaseModel):
    dish_id: str = Field(max_length=10)
    quantity: int = Field(default=1, ge=1, le=25)
    replace_cart: bool = False
    budget_approval_id: str | None = Field(default=None, max_length=60)


class EditCartIn(BaseModel):
    action: Literal["set_quantity", "remove", "clear", "replace"]
    dish_id: str | None = Field(default=None, max_length=10)
    quantity: int | None = Field(default=None, ge=0, le=25)
    new_dish_id: str | None = Field(default=None, max_length=10)
    replace_cart: bool = False
    budget_approval_id: str | None = Field(default=None, max_length=60)
    cart_version: int | None = None  # the cart on the screen. If it has changed since, nothing is changed (CART_CONFLICT)


@router.get("/api/cart", response_model=CartOut)
def get_cart(ctx: AuthContext = Depends(require_auth)) -> CartOut:
    with session_scope() as db:
        return cart_svc.view_cart(db, ctx.user_id)


@router.post("/api/cart/items", response_model=CartMutationOut)
def add_item(body: AddItemIn, ctx: AuthContext = Depends(require_auth)):
    with session_scope() as db:
        return cart_svc.add_to_cart(
            db, ctx.user_id, body.dish_id, body.quantity,
            replace_cart=body.replace_cart, budget_approval_id=body.budget_approval_id,
        )


@router.post("/api/cart/edit", response_model=CartMutationOut)
def edit_cart(body: EditCartIn, ctx: AuthContext = Depends(require_auth)):
    with session_scope() as db:
        return cart_svc.edit_cart(
            db, ctx.user_id, body.action, dish_id=body.dish_id, quantity=body.quantity,
            new_dish_id=body.new_dish_id, replace_cart=body.replace_cart, budget_approval_id=body.budget_approval_id,
            cart_version=body.cart_version,
        )


@router.post("/api/approvals/{approval_id}/decline", status_code=204)
def decline_approval(approval_id: str, ctx: AuthContext = Depends(require_auth)):
    with session_scope() as db:
        if not approvals.decline(db, ctx.user_id, approval_id):
            raise CommerceError("APPROVAL_NOT_FOUND", "No pending approval with that id.", http_status=404)
        return Response(status_code=204)


@router.get("/api/orders", response_model=OrderListOut)
def list_orders(ctx: AuthContext = Depends(require_auth)) -> OrderListOut:
    with session_scope() as db:
        return orders.list_orders(db, ctx.user_id)


@router.get("/api/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, ctx: AuthContext = Depends(require_auth)) -> OrderOut:
    with session_scope() as db:
        return orders.track_order(db, ctx.user_id, order_id)


@router.post("/api/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_order(order_id: str, ctx: AuthContext = Depends(require_auth)) -> OrderOut:
    with session_scope() as db:
        return orders.cancel_order(db, ctx.user_id, order_id)


@router.get("/api/restaurants/search", response_model=SearchOut)
def search(
    query: str | None = Query(default=None, max_length=100),
    cuisine: str | None = Query(default=None, max_length=40),
    veg_only: bool = False,
    max_price: int | None = Query(default=None, gt=0),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    ctx: AuthContext = Depends(require_auth),
) -> SearchOut:
    with session_scope() as db:
        user = cart_svc.order_context(db, ctx.user_id)
        return catalog.search(
            db, user,
            catalog.SearchFilters(query=query, cuisine=cuisine, veg_only=veg_only, max_price=max_price,
                                  max_eta_minutes=max_eta_minutes),
        )


@router.get("/api/restaurants/{restaurant_id}/menu", response_model=MenuOut)
def menu(restaurant_id: str, ctx: AuthContext = Depends(require_auth)) -> MenuOut:
    with session_scope() as db:
        return catalog.get_menu(db, cart_svc.order_context(db, ctx.user_id), restaurant_id)
