"""The guide: Markdown topics read from the working folder, with the copy shipped in the app as fallback.

Layout: `<root>/docs/learn/<language>/<NN>-<slug>.md`. `NN-` is cosmetic: the order and the section of each
topic come from SECTIONS, by slug. The working folder wins over the app copy, and a topic missing in the chosen language falls back to English. Files are read with `safefs`, so a
link planted in the working folder is never followed. Everything returned is text: the screen renders it as
Markdown without raw HTML."""
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from hokma.core.config import hokma_home
from hokma.i18n import LANGUAGES
from hokma.kit import safefs

MAX_TOPIC_BYTES = 200 * 1024
FILE = re.compile(r"^(?:(\d{1,3})-)?([a-z0-9][a-z0-9-]{0,60})\.md$")
SNIPPET_RADIUS = 70
MAX_QUERY = 100
FALLBACK_LANGUAGE = "en"
LEARN_DIR = "docs/learn"
ASSET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}\.(png|jpe?g|gif|webp)$")   # no folders, no SVG (it can carry script)
ASSET_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
MAX_ASSET_BYTES = 2 * 1024 * 1024

# The menu of the guide: sections in display order, each with its topic slugs in order. A slug is the file name without
# the `NN-` prefix, so it does not change when a file is renumbered. A topic missing here goes to FALLBACK_SECTION.
SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("empezar", ("que-es-hokma", "first-steps", "chat", "voz", "commands-and-shortcuts")),
    ("trabajo", ("projects", "agents", "tasks", "tareas-programadas", "biblioteca-y-documentos")),
    ("trading", ("desks", "motores", "chart", "fondo-y-mesas", "broker-y-capital")),
    ("conectar", ("conectar-ninjatrader", "conectar-interactive-brokers", "conexiones-de-datos")),
    ("herramientas", ("terminal", "extensions", "plugins-basicos", "settings", "telegram", "gmail", "github")),
    ("seguridad", ("permisos-y-seguridad", "respaldo-y-papelera", "ips")),
    ("ayuda", ("solucion-de-problemas",)),
)
FALLBACK_SECTION = "otros"
SECTION_OF = {slug: section for section, slugs in SECTIONS for slug in slugs}
_SECTION_INDEX = {section: i for i, (section, _) in enumerate(SECTIONS)}
_POSITION = {slug: i for i, slug in enumerate(slug for _, slugs in SECTIONS for slug in slugs)}


@dataclass(frozen=True)
class Topic:
    slug: str
    title: str
    order: int
    body: str
    section: str = FALLBACK_SECTION


def app_template_root() -> Path:
    """Folder of the kit template that ships with the app (it has docs/learn inside)."""
    return Path(__file__).resolve().parents[3] / "kit" / "template"


def _roots() -> list[Path]:
    """Folders that hold docs/learn, highest priority first."""
    return [hokma_home(), app_template_root()]


def _title(body: str, slug: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()[:120] or slug
    return slug


def _read_folder(root: Path, language: str) -> dict[str, Topic]:
    found: dict[str, Topic] = {}
    try:
        names = sorted(os.listdir(root / LEARN_DIR / language))
    except OSError:
        return found
    for name in names:
        match = FILE.match(name)
        if not match:
            continue
        try:
            raw = safefs.read_regular(root, f"{LEARN_DIR}/{language}/{name}")
        except (safefs.UnsafePath, OSError):
            continue
        if raw is None or len(raw) > MAX_TOPIC_BYTES:
            continue
        try:
            body = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        slug = match.group(2)
        found[slug] = Topic(slug, _title(body, slug), int(match.group(1) or 999), body, SECTION_OF.get(slug, FALLBACK_SECTION))
    return found


def _sort_key(topic: Topic) -> tuple[int, int, str]:
    """Catalog order for mapped topics; an unmapped one goes after all sections, by its `NN` and slug."""
    if topic.slug in _POSITION:
        return (_SECTION_INDEX[topic.section], _POSITION[topic.slug], topic.slug)
    return (len(SECTIONS), topic.order, topic.slug)


def topics(language: str) -> list[Topic]:
    chosen = language if language in LANGUAGES else FALLBACK_LANGUAGE
    merged: dict[str, Topic] = {}
    for lang in dict.fromkeys([FALLBACK_LANGUAGE, chosen]):          # English first, the chosen language overrides
        for root in reversed(_roots()):                               # app copy first, working folder overrides
            merged.update(_read_folder(root, lang))
    return sorted(merged.values(), key=_sort_key)


def get(language: str, slug: str) -> Topic | None:
    return next((topic for topic in topics(language) if topic.slug == slug), None)


def _fold(text: str) -> str:
    """Lowercase without accents, so an accented word matches its plain spelling."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))


def search(language: str, query: str) -> list[dict]:
    """Topics that contain every word of the query, best first, each with a short snippet around the first match."""
    words = [w for w in _fold(query.strip()[:MAX_QUERY]).split() if w]
    if not words or sum(len(w) for w in words) < 2:
        return []
    results = []
    for topic in topics(language):
        title, body = _fold(topic.title), _fold(topic.body)
        if not all(w in title or w in body for w in words):
            continue
        score = sum(3 * title.count(w) + body.count(w) for w in words)
        plain = re.sub(r"[#*`>|_]+", " ", topic.body)
        folded = _fold(plain)
        first = min((i for i in (folded.find(w) for w in words) if i >= 0), default=0)
        start = max(0, first - SNIPPET_RADIUS)
        snippet = " ".join(plain[start:first + SNIPPET_RADIUS * 2].split())
        results.append({"slug": topic.slug, "title": topic.title, "snippet": snippet, "score": score})
    return sorted(results, key=lambda r: (-r["score"], r["title"]))


def asset(language: str, name: str) -> tuple[bytes, str] | None:
    """An image of the guide as (bytes, media type), read from `docs/learn/<language>/assets/<name>` with `safefs`.

    The working folder wins over the app copy; a missing image in the chosen language falls back to English. Only a plain
    name with a raster extension is accepted: anything else, a missing file, a link or a file over the cap is None."""
    match = ASSET_NAME.match(name)
    if not match:
        return None
    chosen = language if language in LANGUAGES else FALLBACK_LANGUAGE
    for lang in dict.fromkeys([chosen, FALLBACK_LANGUAGE]):
        for root in _roots():
            try:
                raw = safefs.read_regular(root, f"{LEARN_DIR}/{lang}/assets/{name}", max_bytes=MAX_ASSET_BYTES)
            except (safefs.UnsafePath, OSError):
                continue
            if raw is not None:
                return raw, ASSET_TYPES[match.group(1)]
    return None
