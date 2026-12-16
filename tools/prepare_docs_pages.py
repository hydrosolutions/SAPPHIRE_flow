"""Validate and stage the public documentation artifact."""

import argparse
from html.parser import HTMLParser
from pathlib import Path
from shutil import copyfile
from urllib.parse import unquote, urljoin, urlsplit

PUBLIC_FILES = (
    "basin-weather-grid.webp",
    "daily-forecast-quantiles.webp",
    "forecast-evaluation.html",
    "forecast-inputs.html",
    "forecast-models.html",
    "forecast-waterline.webp",
    "forecaster-manual.html",
    "hydrosolutions-logo-transparent.webp",
    "hydrosolutions-logo.jpg",
    "index-de.html",
    "index-fr.html",
    "index.html",
    "overview.html",
    "reference-de.html",
    "reference-fr.html",
    "reference.html",
    "science-models.html",
    "science-references.html",
    "styles.css",
    "technical-reference.html",
    "training.html",
    "water-motion.js",
)
VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)
ROOT_PAGE = "index.html"
PAGES_PREFIX = "/SAPPHIRE_flow/"
PAGES_URL = f"https://pages.example{PAGES_PREFIX}"


class SitePage(HTMLParser):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.filename = path.name
        self.ids: set[str] = set()
        self.references: list[tuple[str, str, str]] = []
        self.open_tags: list[tuple[str, int]] = []
        self.feed(path.read_text(encoding="utf-8"))
        self.close()
        if self.open_tags:
            tag, line = self.open_tags[-1]
            raise ValueError(
                f"{self.filename}: <{tag}> opened at line {line} is never closed"
            )

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_ELEMENTS:
            return
        line = self.getpos()[0]
        if not self.open_tags or self.open_tags[-1][0] != tag:
            expected = f"</{self.open_tags[-1][0]}>" if self.open_tags else "nothing"
            raise ValueError(
                f"{self.filename}: unexpected </{tag}> at line {line}, "
                f"expected {expected}"
            )
        self.open_tags.pop()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in VOID_ELEMENTS:
            self.open_tags.append((tag, self.getpos()[0]))
        for name, value in attrs:
            if not value:
                continue
            if name == "id":
                if value in self.ids:
                    raise ValueError(
                        f"{self.filename}: duplicate id {value!r} "
                        f"at line {self.getpos()[0]}"
                    )
                self.ids.add(value)
            key = (tag, name)
            if key == ("meta", "http-equiv") and value.strip().lower() == "refresh":
                raise ValueError(f"{self.filename}: automatic refresh is unsupported")
            if name in {"href", "src", "poster"} or key == ("object", "data"):
                self.references.append((tag, name, value))
            if name in {"srcset", "imagesrcset"}:
                for candidate in value.split(","):
                    tokens = candidate.split()
                    if tokens:
                        self.references.append((tag, name, tokens[0]))


def check_references(paths: list[Path]) -> None:
    pages = {path.name: SitePage(path) for path in paths if path.suffix == ".html"}
    links: dict[str, set[str]] = {name: set() for name in pages}
    for filename, page in pages.items():
        for tag, attribute, reference in page.references:
            context = f"{filename}: {reference!r}"
            url = urlsplit(reference)
            if url.scheme or url.netloc:
                is_external_link = (tag, attribute) == ("a", "href")
                if is_external_link and url.scheme == "https" and url.hostname:
                    continue
                raise ValueError(f"{context} is not a local resource or HTTPS link")

            target = urlsplit(urljoin(f"{PAGES_URL}{filename}", reference))
            path = unquote(target.path)
            if not path.startswith(PAGES_PREFIX):
                raise ValueError(f"{context} falls outside the Pages site")
            destination = path.removeprefix(PAGES_PREFIX) or "index.html"
            if destination not in PUBLIC_FILES:
                raise ValueError(f"{context} is not in the public file list")
            linked_page = pages.get(destination)
            if destination in links and destination != filename:
                links[filename].add(destination)
            fragment = unquote(target.fragment)
            if fragment and (linked_page is None or fragment not in linked_page.ids):
                raise ValueError(f"{context} has no matching anchor")

    reachable = {ROOT_PAGE}
    pending = [ROOT_PAGE]
    while pending:
        newly_found = links[pending.pop()] - reachable
        reachable |= newly_found
        pending.extend(newly_found)
    orphans = sorted(set(pages) - reachable)
    if orphans:
        raise ValueError(f"pages not reachable from {ROOT_PAGE}: {', '.join(orphans)}")


def prepare_site(source: Path, output: Path) -> None:
    if source.is_symlink() or not source.is_dir():
        raise ValueError(f"Site source must be a directory, not a symlink: {source}")
    paths = [source / name for name in PUBLIC_FILES]
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Public site requires a regular file: {path}")

    check_references(paths)
    output.mkdir()
    for path in paths:
        copyfile(path, output / path.name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="New directory for the public files")
    args = parser.parse_args()
    try:
        prepare_site(args.source, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
