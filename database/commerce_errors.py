"""Expected commerce rejections, distinct from persistence/programming failures."""


class PromoUnavailable(ValueError):
    """The selected promotion cannot currently be reserved for this checkout."""
