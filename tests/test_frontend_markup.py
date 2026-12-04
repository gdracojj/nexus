from html.parser import HTMLParser
from pathlib import Path


class _FaviconParser(HTMLParser):
    """Detects the declared 32 px PNG icon as an actual link element."""

    def __init__(self) -> None:
        """Initializes the parser with no matching icon found."""
        super().__init__()
        self.encontrou_icone_32px = False

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        """Checks link attributes without treating text as markup.

        Args:
            tag: HTML element name.
            attrs: Attribute names and optional values for the element.

        Returns:
            None.
        """
        if tag != "link":
            return

        atributos = dict(attrs)
        self.encontrou_icone_32px = (
            atributos.get("rel") == "icon"
            and atributos.get("type") == "image/png"
            and atributos.get("sizes") == "32x32"
        ) or self.encontrou_icone_32px


def test_favicon_32px_e_declarado_como_elemento_link() -> None:
    """Evita que a declaração do favicon seja renderizada como texto.

    Returns:
        None.
    """
    documento = Path(__file__).resolve().parents[1] / "frontend" / "index.html"
    parser = _FaviconParser()
    parser.feed(documento.read_text(encoding="utf-8"))

    assert parser.encontrou_icone_32px
