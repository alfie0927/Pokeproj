"""Needs you: buyer questions waiting, cards back with you after a cancelled or returned sale, open returns and
not-received claims. Kept off List cards so listing stays about listing."""
from ui.common import header
from ui.list_page import after_sale_box


def page():
    header("Needs you", "Buyer questions, cards to relist, and open returns or claims")
    after_sale_box()
