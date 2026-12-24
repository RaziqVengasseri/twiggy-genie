"""One exception type for every business-rule failure.

Each error has a stable machine-readable `code` (clients branch on it), a human `message`,
and optional `details`. The MCP layer turns it into a structured tool error and the REST layer
turns it into a JSON error response.
"""

from __future__ import annotations

from typing import Any


class CommerceError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None, http_status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.http_status = http_status

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


# Error codes used across the engine (kept here as documentation for clients and tests).
ERROR_CODES = {
    "DISH_NOT_FOUND": "The dish id does not exist.",
    "RESTAURANT_NOT_FOUND": "The restaurant id does not exist.",
    "RESTAURANT_CLOSED": "The restaurant is closed (is_open is false) and cannot take orders.",
    "DIFFERENT_CITY": "The restaurant is in a different city from the delivery address.",
    "DIET_VIOLATION": "The dish does not fit the user's diet.",
    "ALLERGEN_VIOLATION": "The dish contains one of the user's allergens.",
    "CART_HAS_OTHER_RESTAURANT": "The cart holds another restaurant's items; replace the cart explicitly.",
    "INVALID_QUANTITY": "Quantity is outside the allowed range.",
    "ITEM_NOT_IN_CART": "The dish is not in the cart.",
    "CART_EMPTY": "The cart is empty.",
    "CART_CONFLICT": "The cart changed concurrently; read it again and retry.",
    "SPENDING_LIMIT_EXCEEDED": "The change would exceed the spending limit the user stated.",
    "BUDGET_APPROVAL_REQUIRED": "The cart is above the default budget without an approval.",
    "APPROVAL_NOT_FOUND": "No matching pending approval.",
    "APPROVAL_EXPIRED": "The approval expired; ask the user again.",
    "APPROVAL_MISMATCH": "The approval does not match this exact change.",
    "CONFIRMATION_NOT_FOUND": "Unknown confirmation id.",
    "CONFIRMATION_EXPIRED": "The preview expired; call preview_order again.",
    "CONFIRMATION_INVALIDATED": "The cart or profile changed after the preview; preview again.",
    "ORDER_NOT_FOUND": "No such order for this user.",
    "ORDER_ALREADY_CANCELLED": "The order is already cancelled.",
    "CANCELLATION_NOT_ALLOWED": "Orders can be cancelled only before PREPARING.",
    "INVALID_ARGUMENT": "An argument is missing or invalid.",
    "INVALID_PROFILE": "Profile data is invalid.",
}
