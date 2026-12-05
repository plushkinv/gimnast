"""General page-backed user area screens."""

ACCESS_BLOCKED_PAGE_KEY = 'access_blocked'


def pagination_data(page: int, total: int, page_size: int) -> dict:
    """Expose navigation facts; stored pages own controls and their layout."""
    return {
        "has_previous": page > 0,
        "has_next": (page + 1) * page_size < total,
        "previous_page": max(page - 1, 0),
        "next_page": page + 1,
    }


def detail_pages(items: list[dict], page: int = 0) -> dict:
    """Page plain label/value projections before HTML escaping, including captions."""
    budget = 600
    pages: list[list[dict]] = [[]]
    used = 0
    for original in items:
        item = {**original, "label": str(original.get("label") or "")[:80]}
        overhead = len(item["label"].encode("utf-16-le")) // 2 + 10
        value = str(item.get("value", ""))
        chunks: list[str] = []
        start = size = 0
        for index, character in enumerate(value):
            width = 2 if ord(character) > 0xFFFF else 1
            if size + width > budget - overhead:
                chunks.append(value[start:index])
                start, size = index, 0
            size += width
        chunks.append(value[start:])
        for chunk in chunks:
            size = overhead + len(chunk.encode("utf-16-le")) // 2
            if pages[-1] and used + size > budget:
                pages.append([])
                used = 0
            pages[-1].append({**item, "value": chunk})
            used += size
    current = min(max(int(page), 0), len(pages) - 1)
    return {
        "items": pages[current], "page_number": current + 1, "page_count": len(pages),
        **pagination_data(current, len(pages), 1),
    }


async def render_access_blocked_page(target, *, force_new: bool = False) -> None:
    """Renders an editable locked screen."""
    from bot.utils.page_renderer import render_page

    await render_page(target, page_key=ACCESS_BLOCKED_PAGE_KEY, force_new=force_new)
