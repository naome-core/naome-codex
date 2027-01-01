"""Advertise the same static research card before or after a lab is open."""

from functools import lru_cache

URI = "ui://naome/research-card-v8.html"
MIME_TYPE = "text/html;profile=mcp-app"
DETAILS_KEY = "naome/research-block"
RECENT_DETAILS_KEY = "naome/research-details"
QUESTION_CONTENT_KEY = "naome/question-content"
RESOURCE = {"uri": URI, "name": "Naome research block", "mimeType": MIME_TYPE}
TOOL_META = {"ui": {"resourceUri": URI}, "openai/ui": {"preferredModelDisplayMode": "inline"}}


class ResourceNotFound(ValueError):
    """The server does not provide the requested resource URI."""


@lru_cache(maxsize=1)
def card_html():
    import json
    from pathlib import Path
    from protocol_cli import PROTOCOL_VERSION

    assets = Path(__file__).resolve().parent / "assets"
    html = (assets / "research-card.html").read_text(encoding="utf-8")
    css = (assets / "research-card.css").read_text(encoding="utf-8")
    version = json.dumps(PROTOCOL_VERSION).replace("<", "\\u003c")
    return html.replace("__NAOME_CARD_PROTOCOL_VERSION__", version).replace("__NAOME_CARD_STYLES__", css)


def read_resource(uri):
    if uri != URI:
        raise ResourceNotFound("Unknown Naome resource.")
    return {"contents": [{**RESOURCE, "uri": uri, "text": card_html(), "_meta": {
        "ui": {
            "prefersBorder": False,
            "csp": {"connectDomains": [], "resourceDomains": [], "frameDomains": [], "baseUriDomains": []},
        },
        "openai/ui": {"availableDisplayModes": ["inline"]},
        "openai/widgetShowCodexWidgetInline": True,
        "openai/widgetMinFrameHeight": 0,
        "openai/widgetHeightHint": 104,
    }}]}
