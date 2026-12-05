"""Pure text primitives shared by content validation and Telegram delivery."""

TELEGRAM_TEXT_LIMIT = 4096
TELEGRAM_CAPTION_LIMIT = 1024


def escape_html(text: str) -> str:
    """Escape HTML text content without changing quotes or whitespace."""
    if not text:
        return ""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def split_telegram_html(text: str, limit: int = TELEGRAM_TEXT_LIMIT) -> list[str]:
    """Split stored Telegram HTML without cutting entities or formatting spans."""
    from html.parser import HTMLParser

    if limit < 2:
        raise ValueError('HTML chunk limit must be at least two UTF-16 units')

    class Chunks(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.open = []
            self.parts, self.result, self.size = [], [], 0

        def flush(self):
            if self.size:
                self.result.append(''.join(self.parts) + ''.join('</' + tag + '>' for tag, _ in reversed(self.open)))
            self.parts = [source for _, source in self.open]
            self.size = 0

        def handle_starttag(self, tag, attrs):
            source = self.get_starttag_text()
            self.parts.append(source)
            self.open.append((tag, source))

        def handle_endtag(self, tag):
            if self.open and self.open[-1][0] == tag:
                self.open.pop()
                self.parts.append('</' + tag + '>')

        def handle_data(self, data):
            for character in data:
                size = 2 if ord(character) > 0xffff else 1
                if self.size + size > limit:
                    self.flush()
                self.parts.append(escape_html(character))
                self.size += size

    parser = Chunks()
    parser.feed(text)
    parser.close()
    parser.flush()
    return parser.result
