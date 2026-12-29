from hashlib import sha256
from pathlib import Path

from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup

from fpl.plans import group_plans

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"
VERSION = sha256(b"".join((STATIC_DIR / name).read_bytes() for name in ("app.css", "app.js"))).hexdigest()[:12]

_markdown = MarkdownIt("js-default")


def markdown(text: str) -> Markup:
    return Markup(_markdown.render(text))


templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.globals["version"] = VERSION
templates.env.filters["markdown"] = markdown
templates.env.filters["group_plans"] = group_plans
templates.env.policies["json.dumps_kwargs"] = {"ensure_ascii": False}
