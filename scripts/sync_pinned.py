#!/usr/bin/env python3
"""Sync all Arrow36 public GitHub repositories & pinned items into pinned.json, index.html, sitemap.xml, and README.md."""

from __future__ import annotations

from datetime import datetime, timezone
import html as html_lib
import json
import os
from pathlib import Path
import re
import sys
import urllib.request

OWNER = "Arrow36"
SITE_REPO = "arrow36.github.io"
PRIMARY_SITE_URL = "https://git.arrow36.com/"
MIRROR_SITE_URL = "https://arrow36.github.io/"

ROOT_DIR = Path(__file__).resolve().parent.parent
PINNED_JSON_PATH = ROOT_DIR / "pinned.json"
INDEX_HTML_PATH = ROOT_DIR / "index.html"
SITEMAP_XML_PATH = ROOT_DIR / "sitemap.xml"
README_MD_PATH = ROOT_DIR / "README.md"

PIN_BADGE_HTML = '<span class="pin-badge" title="GitHub Pinned Repository · GitHub 置顶项目">📌 置顶</span>'

CATEGORY_ORDER = {"web": 0, "media": 1, "hardware": 2, "nlp": 3}

NLP_KEYWORDS = (
    "hangul",
    "hanja",
    "nlp",
    "agent-skill",
    "claude-code",
    "skill",
    "llm",
    "dictionary",
    "translator",
)
HARDWARE_KEYWORDS = (
    "armbian",
    "esp32",
    "linux",
    "kernel",
    "driver",
    "bcm",
    "ubuntu",
    "kindle",
    "gpio",
    "jtag",
    "openocd",
    "firmware",
    "adb",
    "root",
    "mipi",
    "amlogic",
    "e-ink",
    "ble-reader",
    "systemproxy",
)

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    pinnedItems(first: 6, types: REPOSITORY) {
      nodes {
        ... on Repository {
          name
        }
      }
    }
  }
}
"""

GRID_RE = re.compile(
    r'(<div class="grid" id="projectGrid">)(.*?)(      </div>\s*<div class="empty-state" id="emptyState">)',
    re.S,
)
ARTICLE_RE = re.compile(r"<article\b([^>]*)>(.*?)</article>", re.S)
JSONLD_RE = re.compile(r'(<script type="application/ld\+json">\s*).*?(\s*</script>)', re.S)


def _github_headers(token: str | None = None, accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {
        "Accept": accept,
        "User-Agent": "arrow36-repo-sync/3.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_pinned_via_graphql(token: str) -> list[str]:
    payload = json.dumps({"query": GRAPHQL_QUERY, "variables": {"login": OWNER}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        method="POST",
        headers={**_github_headers(token), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    if data.get("errors"):
        raise RuntimeError(f"GitHub GraphQL errors: {data['errors']}")

    nodes = data.get("data", {}).get("user", {}).get("pinnedItems", {}).get("nodes", [])
    names: list[str] = []
    for node in nodes:
        if isinstance(node, dict) and node.get("name"):
            name = str(node["name"]).strip()
            if name and name not in names:
                names.append(name)
    return names


def fetch_pinned_via_html() -> list[str]:
    req = urllib.request.Request(
        f"https://github.com/{OWNER}",
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; arrow36-repo-sync/3.0)",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        page_html = resp.read().decode("utf-8", errors="replace")

    raw_names = re.findall(
        r'pinned-item-list-item.*?<span[^>]*class="[^"]*\brepo\b[^"]*"[^>]*>\s*([^<\s]+)\s*</span>',
        page_html,
        flags=re.S,
    )
    names: list[str] = []
    for raw in raw_names:
        name = html_lib.unescape(raw).strip()
        if name and name not in names:
            names.append(name)
    return names


def fetch_pinned_repos(token: str) -> list[str]:
    names: list[str] = []
    if token:
        try:
            names = fetch_pinned_via_graphql(token)
        except Exception as exc:
            print(f"GraphQL fetch failed ({exc}); falling back to profile HTML.", file=sys.stderr)

    if not names:
        names = fetch_pinned_via_html()

    if not names:
        raise RuntimeError(f"No pinned repositories fetched for {OWNER}; aborting update.")
    return names


def normalize_homepage(raw: str) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    if re.match(r"^https?://", url, flags=re.I):
        return url
    if "://" not in url and "." in url and not any(ch.isspace() for ch in url):
        return f"https://{url.lstrip('/')}"
    return url


def classify_repo(repo: dict) -> tuple[str, str, bool]:
    homepage = normalize_homepage(repo["homepage"])
    has_pages = repo["has_pages"]
    if has_pages or (homepage.startswith("http") and "github.com" not in homepage.lower()):
        return "web", "Live Web", True

    haystack = f"{repo['name']} {repo['description']} {' '.join(repo['topics'])}".lower()
    if any(kw in haystack for kw in NLP_KEYWORDS):
        return "nlp", ("AI Skill" if "skill" in haystack else "NLP / AI"), False

    if any(kw in haystack for kw in HARDWARE_KEYWORDS) or ("fnos" in haystack and "media-library" not in haystack):
        if "esp32" in haystack:
            badge = "ESP32"
        elif "armbian" in haystack or "linux" in haystack:
            badge = "Embedded Linux"
        else:
            badge = "Hardware"
        return "hardware", badge, False

    if "android-tv" in haystack:
        badge = "Android TV"
    elif repo["language"] in ("C#", "C++") or "windows" in haystack or "gui" in haystack or "headphones" in haystack:
        badge = "Desktop"
    else:
        badge = "Media"
    return "media", badge, False


def fetch_all_repos(token: str) -> list[dict]:
    all_raw: list[dict] = []
    page = 1
    while True:
        url = f"https://api.github.com/users/{OWNER}/repos?per_page=100&type=owner&sort=created&direction=desc&page={page}"
        req = urllib.request.Request(url, headers=_github_headers(token or None))
        with urllib.request.urlopen(req, timeout=20) as resp:
            batch = json.loads(resp.read().decode("utf-8"))
        if not isinstance(batch, list):
            raise RuntimeError(f"Unexpected REST API response format: {type(batch)}")
        all_raw.extend(batch)
        if len(batch) < 100:
            break
        page += 1

    snapshots: list[dict] = []
    for raw in all_raw:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name or raw.get("private") or name.lower() == SITE_REPO.lower():
            continue

        has_pages = bool(raw.get("has_pages", False))
        homepage = normalize_homepage(raw.get("homepage") or "")
        if not homepage and has_pages:
            homepage = f"https://arrow36.github.io/{name}/"

        repo = {
            "name": name,
            "html_url": str(raw.get("html_url") or f"https://github.com/{OWNER}/{name}").strip(),
            "description": str(raw.get("description") or "").strip(),
            "homepage": homepage,
            "has_pages": has_pages,
            "language": str(raw.get("language") or "Open Source").strip(),
            "topics": [str(t).strip() for t in (raw.get("topics") or []) if str(t).strip()],
            "created_at": str(raw.get("created_at") or "").strip(),
        }
        category, cat_badge, is_live = classify_repo(repo)
        repo["category"] = category
        repo["cat_badge"] = cat_badge
        repo["is_live"] = is_live
        snapshots.append(repo)

    snapshots.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    if len(snapshots) < 10:
        raise RuntimeError(f"Fetched too few repositories ({len(snapshots)}); aborting to protect existing site.")
    return snapshots


def _render_topics_inner(repo: dict) -> str:
    topics = repo.get("topics") or [repo["language"].lower().replace(" ", "-") or "open-source"]
    return "".join(f'<span class="topic">{html_lib.escape(t)}</span>' for t in topics[:6])


def _render_actions_inner(repo: dict) -> str:
    html_url = html_lib.escape(repo["html_url"], quote=True)
    homepage = html_lib.escape(repo["homepage"], quote=True)
    if repo["category"] == "web" and homepage:
        return (
            f'            <a class="btn-primary" href="{homepage}" target="_blank" rel="noopener noreferrer">🚀 在线体验 / Launch</a>\n'
            f'            <a class="btn-secondary" href="{html_url}" target="_blank" rel="noopener noreferrer">GitHub 源码</a>'
        )
    return f'            <a class="btn-secondary" href="{html_url}" target="_blank" rel="noopener noreferrer">GitHub 源码 ↗</a>'


def build_card_inner(repo: dict) -> str:
    name_esc = html_lib.escape(repo["name"])
    html_url_esc = html_lib.escape(repo["html_url"], quote=True)
    primary_url = html_lib.escape(repo["homepage"], quote=True) if (repo["is_live"] and repo["homepage"]) else html_url_esc
    desc_esc = html_lib.escape(repo["description"] or f"Open-source project by {OWNER}.")
    cat_badge_cls = "cat-badge is-live" if repo["is_live"] else "cat-badge"
    cat_badge_esc = html_lib.escape(repo["cat_badge"])
    lang_badge_esc = html_lib.escape(repo["language"])
    topics_html = _render_topics_inner(repo)
    actions_html = _render_actions_inner(repo)

    return (
        f"\n"
        f"          <div>\n"
        f'            <div class="card-top">\n'
        f'              <h3 class="card-title"><a href="{primary_url}" target="_blank" rel="noopener noreferrer">{name_esc}</a></h3>\n'
        f'              <div class="badge-row">\n'
        f'                <span class="{cat_badge_cls}">{cat_badge_esc}</span>\n'
        f'                <span class="lang-badge">{lang_badge_esc}</span>\n'
        f"              </div>\n"
        f"            </div>\n"
        f'            <p class="card-desc">{desc_esc}</p>\n'
        f"          </div>\n"
        f'          <div class="topics">\n'
        f"            {topics_html}\n"
        f"          </div>\n"
        f'          <div class="card-actions">\n'
        f"{actions_html}\n"
        f"          </div>\n"
        f"        "
    )


def _sync_existing_card_body(inner_html: str, repo: dict, prev_repo: dict | None, category: str) -> str:
    updated = inner_html

    # Always upgrade live web cards to Live Web badge if still using a non-live badge
    if repo["is_live"] or category == "web":
        updated = re.sub(
            r'<span class="cat-badge">[^<]*</span>',
            '<span class="cat-badge is-live">Live Web</span>',
            updated,
            count=1,
        )
    else:
        # Upgrade generic placeholder badge or changed cat_badge
        badge_changed = prev_repo is not None and prev_repo.get("cat_badge") != repo["cat_badge"]
        is_generic_media = '<span class="cat-badge">Media</span>' in updated and repo["cat_badge"] != "Media"
        if badge_changed or is_generic_media:
            badge_esc = html_lib.escape(repo["cat_badge"])
            updated = re.sub(
                r'<span class="cat-badge(?:\s+is-live)?">[^<]*</span>',
                f'<span class="cat-badge">{badge_esc}</span>',
                updated,
                count=1,
            )

    if prev_repo is not None:
        if prev_repo.get("description") != repo["description"] and repo["description"]:
            desc_esc = html_lib.escape(repo["description"])
            updated = re.sub(
                r'(<p class="card-desc">).*?(</p>)',
                lambda m: m.group(1) + desc_esc + m.group(2),
                updated,
                count=1,
                flags=re.S,
            )
        if prev_repo.get("topics") != repo["topics"] and repo["topics"]:
            topics_html = _render_topics_inner(repo)
            updated = re.sub(
                r'(<div class="topics">\s*).*?(\s*</div>)',
                lambda m: m.group(1) + topics_html + m.group(2),
                updated,
                count=1,
                flags=re.S,
            )
        if prev_repo.get("language") != repo["language"] and repo["language"] != "Open Source":
            lang_esc = html_lib.escape(repo["language"])
            updated = re.sub(
                r'(<span class="lang-badge">).*?(</span>)',
                lambda m: m.group(1) + lang_esc + m.group(2),
                updated,
                count=1,
            )
    homepage_changed = prev_repo is not None and (
        normalize_homepage(prev_repo.get("homepage") or "") != repo["homepage"]
        or prev_repo.get("has_pages") != repo["has_pages"]
    )
    missing_live_link = bool(repo["is_live"] and repo["homepage"] and html_lib.escape(repo["homepage"], quote=True) not in updated)
    if homepage_changed or missing_live_link:
        actions_html = _render_actions_inner(repo)
        updated = re.sub(
            r'(<div class="card-actions">\n).*?(\n[ \t]*</div>)',
            lambda m: m.group(1) + actions_html + m.group(2),
            updated,
            count=1,
            flags=re.S,
        )
        primary_url = html_lib.escape(
            repo["homepage"] if (repo["is_live"] and repo["homepage"]) else repo["html_url"], quote=True
        )
        updated = re.sub(
            r'(<h3 class="card-title"><a href=")[^"]+(")',
            lambda m: m.group(1) + primary_url + m.group(2),
            updated,
            count=1,
        )
    return updated


def build_jsonld(rendered_items: list[dict], repos_by_name: dict[str, dict]) -> str:
    list_elements: list[dict] = []
    for pos, item in enumerate(rendered_items, start=1):
        repo = repos_by_name[item["name"]]
        desc = repo["description"] or f"Open-source project by {OWNER}."
        if repo["is_live"] and repo["homepage"]:
            haystack = f"{repo['name']} {desc} {' '.join(repo['topics'])}".lower()
            if any(k in haystack for k in ("film", "noise", "audio", "music", "visualizer", "spectrum")):
                app_cat = "MultimediaApplication"
            elif any(k in haystack for k in ("cash", "finance", "change")):
                app_cat = "FinanceApplication"
            elif any(k in haystack for k in ("atlas", "suzhou", "timeline", "dictionary")):
                app_cat = "ReferenceApplication"
            else:
                app_cat = "UtilitiesApplication"
            entry = {
                "@type": "SoftwareApplication",
                "name": repo["name"],
                "applicationCategory": app_cat,
                "operatingSystem": "Web Browser",
                "url": repo["homepage"],
                "codeRepository": repo["html_url"],
                "description": desc,
                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
            }
        else:
            entry = {
                "@type": "SoftwareSourceCode",
                "name": repo["name"],
                "programmingLanguage": repo["language"],
                "codeRepository": repo["html_url"],
                "url": repo["html_url"],
                "description": desc,
            }
        list_elements.append({"@type": "ListItem", "position": pos, "item": entry})

    graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "ProfilePage",
                "@id": f"{PRIMARY_SITE_URL}#profile",
                "url": PRIMARY_SITE_URL,
                "name": "Arrow36 — Open Source Developer & Local-First Web Tools",
                "inLanguage": ["zh-CN", "en"],
                "mainEntity": {
                    "@type": "Person",
                    "@id": f"https://github.com/{OWNER}#person",
                    "name": OWNER,
                    "url": PRIMARY_SITE_URL,
                    "sameAs": [
                        f"https://github.com/{OWNER}",
                        MIRROR_SITE_URL,
                    ],
                    "knowsAbout": [
                        "WebGPU",
                        "WebAssembly",
                        "Local-First Web Applications",
                        "Canon CR3 CinemaDNG",
                        "iPhone Live Photo",
                        "Embedded Linux",
                        "ESP32-C3 Wi-Fi CSI",
                        "Android TV",
                        "Bluetooth RFCOMM",
                        "Korean NLP",
                    ],
                },
            },
            {
                "@type": "ItemList",
                "@id": f"{PRIMARY_SITE_URL}#projects",
                "name": "Arrow36 Open Source Software & Tools",
                "numberOfItems": len(list_elements),
                "itemListElement": list_elements,
            },
        ],
    }
    raw_json = json.dumps(graph, ensure_ascii=False, indent=2)
    return "\n".join("  " + line if line else "" for line in raw_json.splitlines())


def update_index_html(
    pinned_names: list[str],
    repo_snapshots: list[dict],
    prev_repos_by_name: dict[str, dict],
) -> tuple[bool, list[dict]]:
    original_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
    normalized = original_text.replace("\r\n", "\n")

    grid_match = GRID_RE.search(normalized)
    if not grid_match:
        raise RuntimeError('Could not find <div class="grid" id="projectGrid"> in index.html')

    grid_open, grid_inner, grid_close = grid_match.groups()
    article_matches = ARTICLE_RE.findall(grid_inner)
    if len(article_matches) < 10:
        raise RuntimeError(f"Expected >= 10 project cards in #projectGrid, found {len(article_matches)}")

    repos_by_name = {r["name"]: r for r in repo_snapshots}
    pinned_rank = {name: i for i, name in enumerate(pinned_names)}
    existing_cards: dict[str, dict] = {}

    for idx, (attrs_str, inner_html) in enumerate(article_matches):
        title_match = re.search(r'<h3 class="card-title"><a[^>]*>([^<]+)</a></h3>', inner_html)
        if not title_match:
            raise RuntimeError(f"Missing card title link on card index {idx}")
        repo_name = html_lib.unescape(title_match.group(1)).strip()

        if repo_name not in repos_by_name:
            continue

        cat_match = re.search(r'data-category="([^"]+)"', attrs_str)
        if not cat_match:
            raise RuntimeError(f"Missing data-category on card {repo_name}")
        category = cat_match.group(1)

        repo = repos_by_name[repo_name]
        prev_repo = prev_repos_by_name.get(repo_name)
        if repo["is_live"]:
            category = "web"

        order_match = re.search(r'data-default-order="(\d+)"', attrs_str)
        default_order = int(order_match.group(1)) if order_match else idx

        cleaned_inner = re.sub(
            r'\n?[ \t]*<span class="pin-badge"[^>]*>.*?</span>',
            "",
            inner_html,
            flags=re.S,
        )
        cleaned_inner = _sync_existing_card_body(cleaned_inner, repo, prev_repo, category)

        existing_cards[repo_name] = {
            "name": repo_name,
            "category": category,
            "old_order": default_order,
            "is_new": False,
            "created_at": repo.get("created_at", ""),
            "inner_html": cleaned_inner,
        }

    for repo in repo_snapshots:
        name = repo["name"]
        if name in existing_cards:
            continue
        existing_cards[name] = {
            "name": name,
            "category": repo["category"],
            "old_order": -1,
            "is_new": True,
            "created_at": repo.get("created_at", ""),
            "inner_html": build_card_inner(repo),
        }

    ordered_for_default = sorted(
        existing_cards.values(),
        key=lambda c: (
            CATEGORY_ORDER.get(c["category"], 9),
            0 if c["is_new"] else 1,
            -int(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")).timestamp())
            if (c["is_new"] and c["created_at"])
            else 0,
            c["old_order"],
            c["name"].lower(),
        ),
    )
    for new_idx, item in enumerate(ordered_for_default):
        item["default_order"] = new_idx

    rendered_items = sorted(
        ordered_for_default,
        key=lambda c: (
            0 if c["name"] in pinned_rank else 1,
            pinned_rank.get(c["name"], c["default_order"]),
        ),
    )

    rendered_blocks: list[str] = []
    cat_counts = {"web": 0, "media": 0, "hardware": 0, "nlp": 0}
    live_count = 0

    for item in rendered_items:
        repo_name = item["name"]
        category = item["category"]
        cat_counts[category] = cat_counts.get(category, 0) + 1
        repo_meta = repos_by_name[repo_name]
        if repo_meta["is_live"] or category == "web":
            live_count += 1

        is_pinned = repo_name in pinned_rank
        body = item["inner_html"]

        card_class = "card is-pinned" if is_pinned else "card"
        pinned_attr = ' data-pinned="true"' if is_pinned else ""
        open_tag = (
            f'<article class="{card_class}" data-category="{category}" '
            f'data-repo="{html_lib.escape(repo_name, quote=True)}" '
            f'data-default-order="{item["default_order"]}"{pinned_attr}>'
        )
        rendered_blocks.append(f"        {open_tag}{body}</article>")

    total_count = len(rendered_items)
    new_grid_block = f"{grid_open}\n" + "\n\n".join(rendered_blocks) + f"\n{grid_close}"
    updated = normalized[: grid_match.start()] + new_grid_block + normalized[grid_match.end() :]

    # Update JSON-LD structured data dynamically
    jsonld_body = build_jsonld(rendered_items, repos_by_name)
    updated = JSONLD_RE.sub(lambda m: m.group(1) + jsonld_body + "\n  </script>", updated, count=1)

    # Synchronize all counts across meta tags, topbar, stats bar, filter pills, and empty state
    updated = re.sub(r"Explore \d+\+ open-source tools", f"Explore {total_count}+ open-source tools", updated, count=1)
    updated = re.sub(
        r'(<meta property="og:description" content=")\d+( open-source tools)',
        rf"\g<1>{total_count}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(GitHub \()\d+((?:<span class="repo-word">)? Repos(?:</span>)?\) ↗)',
        rf"\g<1>{total_count}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(<strong[^>]*id="statTotalRepos"[^>]*>)\d+(</strong>)',
        rf"\g<1>{total_count}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(<strong[^>]*id="statLiveApps"[^>]*>)\d+(</strong>)',
        rf"\g<1>{live_count}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(<div class="result-count" id="resultCount">).*?(</div>)',
        rf"\g<1>显示 {total_count} / {total_count} 个项目\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(data-filter="all"[^>]*>全部 \()\d+(\)<)',
        rf"\g<1>{total_count}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(<button[^>]*id="pinnedFilterPill"[^>]*>)(.*?)(</button>)',
        rf"\g<1>📌 置顶精选 ({len(pinned_names)})\g<3>",
        updated,
        count=1,
        flags=re.S,
    )
    updated = re.sub(
        r'(data-filter="web"[^>]*>🌐 在线 Web 工具 \()\d+(\)<)',
        rf"\g<1>{cat_counts.get('web', 0)}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(data-filter="media"[^>]*>🎬 影像与桌面工具 \()\d+(\)<)',
        rf"\g<1>{cat_counts.get('media', 0)}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(data-filter="hardware"[^>]*>🔧 硬件与 Linux 移植 \()\d+(\)<)',
        rf"\g<1>{cat_counts.get('hardware', 0)}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r'(data-filter="nlp"[^>]*>📚 语言与 AI 技能 \()\d+(\)<)',
        rf"\g<1>{cat_counts.get('nlp', 0)}\g<2>",
        updated,
        count=1,
    )
    updated = re.sub(
        r"切换回「全部 \(\d+\)」",
        f"切换回「全部 ({total_count})」",
        updated,
        count=1,
    )

    if updated != normalized:
        with INDEX_HTML_PATH.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(updated)
        return True, ordered_for_default
    return False, ordered_for_default


def update_sitemap_xml() -> bool:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url>\n"
        f"    <loc>{PRIMARY_SITE_URL}</loc>\n"
        f"    <lastmod>{today}</lastmod>\n"
        "    <changefreq>weekly</changefreq>\n"
        "    <priority>1.0</priority>\n"
        "  </url>\n"
        "</urlset>\n"
    )
    existing = SITEMAP_XML_PATH.read_text(encoding="utf-8").replace("\r\n", "\n") if SITEMAP_XML_PATH.exists() else ""
    if existing != content:
        with SITEMAP_XML_PATH.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        return True
    return False


def update_readme_md(ordered_items: list[dict], repos_by_name: dict[str, dict], pinned_names: list[str]) -> bool:
    pinned_set = set(pinned_names)
    by_cat: dict[str, list[dict]] = {"web": [], "media": [], "hardware": [], "nlp": []}
    for item in ordered_items:
        cat = item["category"]
        if cat in by_cat:
            by_cat[cat].append(repos_by_name[item["name"]])

    def clean_desc(repo: dict) -> str:
        return " ".join((repo["description"] or f"Open-source project by {OWNER}.").split())

    lines: list[str] = [
        "# Arrow36 Open Source Portfolio · 独立开发者作品集",
        "",
        f"🌐 **主站 / Primary Live Site (Cloudflare Pages):** [{PRIMARY_SITE_URL}]({PRIMARY_SITE_URL})  ",
        f"🪞 **镜像 / GitHub Pages Mirror:** [{MIRROR_SITE_URL}]({MIRROR_SITE_URL})  ",
        f"🗺️ **站点地图 / Sitemap:** [{PRIMARY_SITE_URL}sitemap.xml]({PRIMARY_SITE_URL}sitemap.xml)",
        "",
        f"本仓库托管了 [{OWNER}](https://github.com/{OWNER}) 的个人开源项目导航主页（共 {len(ordered_items)} 个公开项目，已接入 GitHub Actions 自动同步仓库与 Pinned 置顶列表），采用 Apple 液态玻璃 + G2 连续曲率设计，并内置完整的 SEO 元数据与自动生成的 `JSON-LD` 结构化数据。",
        "",
        "---",
        "",
        f"## 🌐 在线 Web 工具 / Live Web Apps ({len(by_cat['web'])})",
        "",
        "| 项目 | 在线体验 | 简介 |",
        "| --- | --- | --- |",
    ]
    for repo in by_cat["web"]:
        pin_mark = " 📌" if repo["name"] in pinned_set else ""
        desc = clean_desc(repo).replace("|", "\\|")
        hp = repo["homepage"] or f"{MIRROR_SITE_URL}{repo['name']}/"
        lines.append(f"| [{repo['name']}]({repo['html_url']}){pin_mark} | [Launch ↗]({hp}) | {desc} |")

    sections = [
        ("media", f"## 🎬 影像、音频与桌面应用 / Media, Audio & Desktop Apps ({len(by_cat['media'])})"),
        ("hardware", f"## 🔧 嵌入式硬件、Linux 移植与驱动修复 / Hardware, Linux & Drivers ({len(by_cat['hardware'])})"),
        ("nlp", f"## 📚 语言工具与 AI 技能 / NLP & AI Agent Skills ({len(by_cat['nlp'])})"),
    ]
    for cat_key, heading in sections:
        lines.extend(["", heading, ""])
        for repo in by_cat[cat_key]:
            pin_mark = " 📌" if repo["name"] in pinned_set else ""
            lines.append(f"- **[{repo['name']}]({repo['html_url']})**{pin_mark} — {clean_desc(repo)}")

    content = "\n".join(lines) + "\n"
    existing = README_MD_PATH.read_text(encoding="utf-8").replace("\r\n", "\n") if README_MD_PATH.exists() else ""
    if existing != content:
        with README_MD_PATH.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        return True
    return False


def main() -> int:
    force = "--force" in sys.argv[1:]
    token = os.environ.get("GITHUB_TOKEN", "").strip()

    pinned_names = fetch_pinned_repos(token)
    repo_snapshots = fetch_all_repos(token)

    existing_pinned: list[str] | None = None
    existing_repos: list[dict] | None = None
    prev_repos_by_name: dict[str, dict] = {}

    if PINNED_JSON_PATH.exists():
        try:
            existing_data = json.loads(PINNED_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(existing_data, dict):
                if isinstance(existing_data.get("pinned"), list):
                    existing_pinned = existing_data["pinned"]
                if isinstance(existing_data.get("repos"), list):
                    existing_repos = existing_data["repos"]
                    prev_repos_by_name = {
                        r["name"]: r for r in existing_repos if isinstance(r, dict) and r.get("name")
                    }
        except Exception:
            existing_pinned = None
            existing_repos = None

    if existing_pinned == pinned_names and existing_repos == repo_snapshots and not force:
        print(f"Repositories ({len(repo_snapshots)}) and pinned items ({len(pinned_names)}) unchanged.")
        return 0

    repos_by_name = {r["name"]: r for r in repo_snapshots}
    html_changed, ordered_items = update_index_html(pinned_names, repo_snapshots, prev_repos_by_name)
    sitemap_changed = update_sitemap_xml()
    readme_changed = update_readme_md(ordered_items, repos_by_name, pinned_names)

    payload = {
        "owner": OWNER,
        "siteUrl": PRIMARY_SITE_URL,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pinned": pinned_names,
        "repos": repo_snapshots,
    }
    with PINNED_JSON_PATH.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    print(
        f"Synced {len(repo_snapshots)} repos & {len(pinned_names)} pinned "
        f"(index={html_changed}, sitemap={sitemap_changed}, readme={readme_changed})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
