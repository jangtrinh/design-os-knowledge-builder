"""Hosts that serve or mirror other publishers' work: their name says where a page lives, not who published it."""

HOSTING_HOSTS = (
    "web.archive.org",
    "raw.githubusercontent.com",
    "githubusercontent.com",
    "github.com",
    "arxiv.org",
    "hackmd.io",
    "drive.google.com",
    "docs.google.com",
    "huggingface.co",
    "isca-archive.org",
    "medium.com",
    "substack.com",
    "zenodo.org",
    "biorxiv.org",
    "medrxiv.org",
    "reddit.com",
    "wikipedia.org",
    "gitlab.com",
    "bitbucket.org",
    "pastebin.com",
)


def is_hosting_host(host):
    """True for a listed host or any subdomain of it (`gist.github.com`, `export.arxiv.org`); `github.io` is not listed."""
    norm = (host or "").strip().lower().rstrip(".")
    return bool(norm) and any(norm == name or norm.endswith("." + name) for name in HOSTING_HOSTS)
