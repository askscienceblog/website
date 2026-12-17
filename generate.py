import base64
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from jinja2 import Environment, FunctionLoader, StrictUndefined
from markupsafe import Markup
from pydantic import BaseModel, Field
from slugify import slugify

SITE_URL = "https://ayrj.org"
CONFIG_JSON = re.compile(r"{#(?:\+|-)*\s*({.*?})\s*(?:\+|-)*#}", re.DOTALL)
STOPWORDS = [
    "i",
    "me",
    "my",
    "myself",
    "we",
    "our",
    "ours",
    "ourselves",
    "you",
    "your",
    "yours",
    "yourself",
    "yourselves",
    "he",
    "him",
    "his",
    "himself",
    "she",
    "her",
    "hers",
    "herself",
    "it",
    "its",
    "itself",
    "they",
    "them",
    "their",
    "theirs",
    "themselves",
    "what",
    "which",
    "who",
    "whom",
    "this",
    "that",
    "these",
    "those",
    "am",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "being",
    "have",
    "has",
    "had",
    "having",
    "do",
    "does",
    "did",
    "doing",
    "a",
    "an",
    "the",
    "and",
    "but",
    "if",
    "or",
    "because",
    "as",
    "until",
    "while",
    "of",
    "at",
    "by",
    "for",
    "with",
    "about",
    "against",
    "between",
    "into",
    "through",
    "during",
    "before",
    "after",
    "above",
    "below",
    "to",
    "from",
    "up",
    "down",
    "in",
    "out",
    "on",
    "off",
    "over",
    "under",
    "again",
    "further",
    "then",
    "once",
    "here",
    "there",
    "when",
    "where",
    "why",
    "how",
    "all",
    "any",
    "both",
    "each",
    "few",
    "more",
    "most",
    "other",
    "some",
    "such",
    "no",
    "nor",
    "not",
    "only",
    "own",
    "same",
    "so",
    "than",
    "too",
    "very",
    "s",
    "t",
    "can",
    "will",
    "just",
    "don",
    "should",
    "now",
]


class RenderVariable(BaseModel):
    namespace: str
    path: Path


class TemplateOptions(BaseModel):
    read_from: Path | None = None
    write_to: list[Annotated[str, Field(pattern=r"[a-zA-Z0-9.\-_~]*")]] = []
    file_extension: str = Field(default="", pattern=r"^$|^\..*")
    variables: list[RenderVariable] = []
    raw_slug: bool = True
    clear_previous: bool = False


def load_from_path(path: str) -> str:
    with open(path, "r", encoding="utf-8") as file:
        return file.read()


env = Environment(
    loader=FunctionLoader(load_from_path), autoescape=True, undefined=StrictUndefined
)


def render_template(
    template_path: str,
    output_dir: str,
    post_processing: Mapping[str, Callable[[str], str]] = {},
) -> None:
    # load config
    with open(template_path, "r", encoding="utf-8") as file:
        template = file.read()
    mat = CONFIG_JSON.search(template)
    if mat is None:
        mat = r"{}"
    else:
        mat = mat.group(1)

    options = TemplateOptions.model_validate_json(mat)
    if options.read_from is None:  # return if no need to render
        return

    shared_vars = {}
    for vars in options.variables:
        if vars.path.is_file():
            shared_vars[vars.namespace] = load_json(vars.path)
        if vars.path.is_dir():
            shared_vars[vars.namespace] = {}
            for entry in os.scandir(str(vars.path)):
                if entry.is_file():
                    try:
                        shared_vars[vars.namespace][entry.name] = load_json(entry.path)
                    except json.JSONDecodeError:
                        pass

    output_path = Path(output_dir, *options.write_to)
    output_path.mkdir(parents=True, exist_ok=True)
    if options.clear_previous:
        for entry in os.scandir(output_path):
            if entry.is_file():
                os.remove(entry)

    for entry in os.scandir(options.read_from):
        if not entry.is_file():
            continue

        # fresh variables per page so keys from one page never leak into the next
        var = {**shared_vars, **load_json(entry.path)}

        filename = (
            page_slug(var["file_name"]) if not options.raw_slug else var["file_name"]
        ) + options.file_extension
        path = url_path(options.write_to, filename)
        output = env.get_template(template_path).render(
            **{**var, "page_path": path, "page_url": SITE_URL + path}
        )

        with Path(output_path, filename).open("w", encoding="utf-8") as file:
            if options.file_extension in post_processing:
                out = post_processing[options.file_extension](output)
            else:
                out = output
            file.write(out)


def url_path(write_to: list[str], filename: str) -> str:
    # the path the page is served at: Cloudflare's asset handling ("auto-trailing-slash") drops ".html"
    # and serves index.html at its folder, e.g. articles/foo.html -> /articles/foo, policy/index.html -> /policy/
    parts = [*write_to, filename]
    if parts[-1] == "index.html":
        parts[-1] = ""
    elif parts[-1].endswith(".html"):
        parts[-1] = parts[-1].removesuffix(".html")
    return "/" + "/".join(parts)


def pandoc(
    value,
    arguments=("-f", "markdown", "-t", "html5"),
):
    # convert first: an undefined variable must raise here, not in subprocess's stdin thread, where the error
    # is lost and pandoc waits for input forever (a JSON without "markdown" hung the whole build)
    value = str(value)
    try:
        res = subprocess.run(
            ["pandoc"] + list(arguments),
            capture_output=True,
            text=True,
            encoding="utf-8",
            input=value,
            check=True,
        )
    except subprocess.CalledProcessError as e:
        print(e.stderr)
        raise

    return Markup(res.stdout)


def pandoc_inline(value) -> Markup:
    # one line of Markdown (e.g. a title) as inline HTML: pandoc wraps a paragraph in <p>, which is not
    # allowed inside a heading
    html = str(pandoc(value, ("-f", "markdown", "-t", "html5", "--wrap=none"))).strip()
    if html.startswith("<p>") and html.endswith("</p>") and html.count("<p>") == 1:
        html = html.removeprefix("<p>").removesuffix("</p>")
    return Markup(html)


def json_ld(data: Any) -> Markup:
    # JSON for a <script type="application/ld+json"> block. Properties without a value (None) are left out, and
    # <, > and & are written as JSON unicode escapes, so text such as "</script>" in a title can't end the block early
    def prune(value):
        if isinstance(value, Mapping):
            return {k: prune(v) for k, v in value.items() if v is not None}
        if isinstance(value, list):
            return [prune(v) for v in value if v is not None]
        return value

    text = json.dumps(prune(data), ensure_ascii=False, indent=2)
    return Markup(
        text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )


def person(author: Mapping) -> dict:
    # an article's author (name and institutions, as templates/articles.html.j2 collects them) as schema.org data
    affiliation = [{"@type": "Organization", "name": name} for name in author["institutions"]]
    return {"@type": "Person", "name": author["name"], "affiliation": affiliation or None}


def contributor_name(person: Mapping) -> str:
    # the same name the CMS writes to the article's "authors" field (authorsToMD in ayrj-cms/src/backend.js)
    given, surname, suffix = (
        person.get("given_name", ""),
        person.get("surname", ""),
        person.get("suffix", ""),
    )
    match person.get("name_style"):
        case "eastern":
            parts = (surname, given, suffix)
        case "western" | "islensk":
            parts = (given, surname, suffix)
        case "given-only":
            parts = (given, suffix)
        case _:
            return ""
    return " ".join(" ".join(parts).split())


def figure_urls(markdown: str) -> list[str]:
    # the full address of each image, ![caption](address), in order; captions can hold brackets of their own
    # (citations such as [@1]), so the closing bracket is found by counting
    urls = []
    start = markdown.find("![")
    while start != -1:
        depth, i = 0, start + 1
        while i < len(markdown):
            if markdown[i] == "\\":
                i += 1
            elif markdown[i] == "[":
                depth += 1
            elif markdown[i] == "]":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        link = re.match(r"\(\s*<?([^\s)>]+)", markdown[i + 1 :])
        if link:
            urls.append(urljoin(SITE_URL, link.group(1)))
        start = markdown.find("![", i + 1)
    return urls


def load_json(filepath: str | os.PathLike) -> Any:
    with open(filepath, "r", encoding="utf-8") as file:
        data = json.load(file)

    # pages are identified by their file name, which determines their URL
    if isinstance(data, dict):
        data["file_path"] = Path(filepath).as_posix()
        data["file_name"] = Path(filepath).stem
    return data


def load_page(name: str, folder: str) -> Any:
    # accepts a file name or a whole path (older CMS entries stored paths); skips pages that have since been deleted
    path = Path(folder, Path(name).stem + ".json")
    if not path.is_file():
        print(f"Warning: skipping {name}, {path} does not exist")
        return None
    return load_json(path)


def page_slug(file_name: str) -> str:
    # the CMS names files after the title, so this matches the URLs previously generated from slugify(title)
    return slugify(" ".join(file_name.split("-")), stopwords=STOPWORDS)


def parse_iso_date_string(string: str, format: str = ""):
    return datetime.fromisoformat(string).strftime(format)


cmd_q = []


def cmd(cmds):
    cmd_q.append(cmds)
    return ""


def find_bash() -> str:
    # on Windows the bash on PATH is usually the WSL launcher, which runs in a separate Linux environment and
    # re-parses the command line, so use Git Bash (bin/bash.exe also puts Git's grep, sed and curl on PATH)
    if os.name == "nt":
        git = shutil.which("git")
        if git is not None:
            for parent in Path(git).resolve().parents:
                if (parent / "bin" / "bash.exe").is_file():
                    return str(parent / "bin" / "bash.exe")

    bash = shutil.which("bash")
    if bash is None or (
        os.name == "nt"
        and Path(bash).parent.name.lower() in ("windowsapps", "system32")
    ):
        raise RuntimeError(
            "bash is required to run queued commands; install Git for Windows"
        )
    return bash


def json_escape(js: Any):
    return Markup(json.dumps(js))


env.filters["pandoc"] = pandoc
env.filters["pandoc_inline"] = pandoc_inline
env.filters["load_json"] = load_json
env.filters["load_page"] = load_page
env.filters["slugify"] = partial(slugify, stopwords=STOPWORDS)
env.filters["page_slug"] = page_slug
env.filters["parse_iso_date"] = parse_iso_date_string
env.filters["cmd_later"] = cmd
env.filters["json_escape"] = json_escape
env.filters["json_ld"] = json_ld
env.filters["contributor_name"] = contributor_name
env.filters["person"] = person
env.filters["figure_urls"] = figure_urls


def censor_addresses(html: str) -> str:
    soup = BeautifulSoup(html, "html5lib")
    for address in soup.find_all("address"):
        inner_html = address.encode_contents(encoding="utf-8")
        address.string = (
            "Contact information is protected. Please enable JavaScript to view."
        )
        address["enc-addr"] = base64.b64encode(base64.b64encode(inner_html)).decode(
            "utf-8"
        )

    return str(soup)


if __name__ == "__main__":
    for entry in os.scandir("templates"):
        if entry.is_file():
            render_template(entry.path, "public", {".html": censor_addresses})

    # queued commands are bash syntax, but shell=True would use cmd.exe on Windows
    bash = find_bash()
    for cmds in cmd_q:
        # output is not captured, so errors are already printed to the console
        subprocess.run([bash, "-c", cmds], check=True, timeout=None)
