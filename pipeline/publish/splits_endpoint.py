"""Expose only the public HTTPS origin of the optional matchup splits relay."""

import os
import re
from urllib.parse import urlsplit


META = b'<meta name="mental-models-splits-endpoint" content="">'
HOST_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"


def display_origin(value):
    """Keep the backend upload target and public relay origin identical."""
    if not isinstance(value, str) or not re.fullmatch(rf"https://(?:{HOST_LABEL}\.)+{HOST_LABEL}(?::443)?/?", value):
        return None
    return f"https://{urlsplit(value).hostname}"


def configure_splits_endpoint(index):
    origin = display_origin(os.getenv("MM_PROPLINE_DISPLAY_URL", ""))
    if origin is None:
        return index
    return index.replace(META, META.replace(b'content=""', b'content="' + origin.encode("ascii") + b'"'), 1)
