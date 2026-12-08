"""Bounded pagination metadata; callers count and fetch account-scoped rows."""
from dataclasses import dataclass


def _positive(value, default):
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value > 0 else default
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18:
        number = int(value)
        return number if number > 0 else default
    return default


@dataclass(frozen=True)
class Pagination:
    total: int
    page: int
    per_page: int

    @property
    def pages(self):
        return (self.total + self.per_page - 1) // self.per_page

    @property
    def offset(self):
        return (self.page - 1) * self.per_page

    @property
    def has_previous(self):
        return self.page > 1

    @property
    def has_next(self):
        return self.page < self.pages


def paginate(total, *, page=1, per_page=20, max_per_page=100):
    """Normalize query values, cap page size, and clamp to the last page.

    Invalid page/size values default to 1/20. Empty results use page 1 with
    zero pages. ``total`` must count only records the current account may see.
    Use a deterministic ORDER BY with SQL LIMIT/OFFSET; do not load all rows.
    """
    if type(total) is not int or total < 0:
        raise ValueError('total must be a nonnegative integer')
    if type(max_per_page) is not int or max_per_page < 1:
        raise ValueError('max_per_page must be a positive integer')
    size = min(_positive(per_page, 20), max_per_page)
    pages = (total + size - 1) // size
    return Pagination(total, min(_positive(page, 1), max(1, pages)), size)
