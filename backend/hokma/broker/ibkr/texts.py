"""The text the IBKR connection says by itself: an order that arrived while the session was not live. The loss and return of the connection are
the generic band of `hokma.market.watch`, a symbol without data is `market.error.not_entitled`, and the refusals of an order are stable codes. Texts live
in the catalogs; nothing here names an account or a user."""
from hokma.i18n import t


def order_not_connected() -> str:
    """The answer to an order that arrived while the session was not live: nothing was sent."""
    return t("ibkr.order.not_connected")
