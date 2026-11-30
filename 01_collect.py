import csv
import os
import sys
import time
import requests

import config


# ============================================================
# CONFIG
# ============================================================

API_URL = "https://en.wikipedia.org/w/api.php"
WIKI_BASE = "https://en.wikipedia.org"

START_ID = config.START_ID
END_ID = config.END_ID
MAX_ARTICLES = config.MAX_ARTICLES
TOPIC = config.TOPIC

OUTPUT_DIR = str(config.DATA_DIR)
OUTPUT_FILE = str(config.ARTICLES_CSV)

# IMPORTANT:
# Number of already-collected VALID UNIQUE articles to skip.
#
# First batch:
#   30173-30272 = first 100 valid unique articles
#
# Second batch:
#   skip those first 100
#   collect the next 100 -> 30273-30372
SKIP_VALID_ARTICLES = 619

# Minimum amount of introductory text required.
MIN_EXTRACT_CHARS = 150


# ============================================================
# HEADERS
# ============================================================

HEADERS = {
    "User-Agent": (
        "WikipediaToSciWikiCollector/1.0 "
        "(IIIT Hyderabad student project)"
    )
}


# ============================================================
# SESSION
# ============================================================

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# API REQUEST WITH RETRY
# ============================================================

def api_request(params):
    for attempt in range(5):
        try:
            response = session.get(
                API_URL,
                params=params,
                timeout=30
            )

            if response.status_code == 429:
                wait_time = 5 * (attempt + 1)

                print(
                    f"    Rate limited. "
                    f"Waiting {wait_time} seconds..."
                )

                time.sleep(wait_time)
                continue

            response.raise_for_status()
            return response.json()

        except requests.RequestException as e:
            print(
                f"    Request failed: {e}"
            )

            if attempt < 4:
                wait_time = 3 * (attempt + 1)

                print(
                    f"    Retrying in {wait_time} seconds..."
                )

                time.sleep(wait_time)

            else:
                print(
                    "    Giving up on this request."
                )

    return None


# ============================================================
# GET LINKS FROM TOPIC PAGE
# ============================================================

def get_topic_links(topic):
    """
    Get main-namespace links from the List_of_gases page
    in the order they appear on the page.
    """

    params = {
        "action": "parse",
        "page": topic,
        "prop": "links",
        "redirects": "1",
        "format": "json",
        "formatversion": "2",
    }

    data = api_request(params)

    if not data or "parse" not in data:
        return []

    links = []
    seen = set()

    for link in data["parse"].get("links", []):

        title = link["title"]

        # Main namespace only
        if link.get("ns") != 0:
            continue

        # Skip links explicitly known not to exist
        if link.get("exists") is False:
            continue

        # Avoid navigation/list pages
        if title.startswith("List of"):
            continue

        # Avoid duplicates
        if title in seen:
            continue

        seen.add(title)
        links.append(title)

    return links


# ============================================================
# VERIFY TITLES
# ============================================================

def verify_titles(titles):
    """
    Verify that titles:

    - exist
    - are not disambiguation pages
    - have enough introductory content

    Returns:

        requested_title -> canonical_title

    Invalid titles map to None.
    """

    results = {}

    for i in range(0, len(titles), 20):

        batch = titles[i:i + 20]

        params = {
            "action": "query",
            "prop": "extracts|pageprops",
            "exintro": "1",
            "explaintext": "1",
            "exlimit": "max",
            "ppprop": "disambiguation",
            "titles": "|".join(batch),
            "redirects": "1",
            "format": "json",
            "formatversion": "2",
        }

        data = api_request(params)

        if data is None:

            for title in batch:
                results[title] = None

            continue

        query = data.get(
            "query",
            {}
        )

        # ----------------------------------------------------
        # Requested title -> normalized title
        # ----------------------------------------------------

        mapping = {
            title: title
            for title in batch
        }

        # Handle normalization
        for normalized in query.get(
            "normalized",
            []
        ):

            for key, value in mapping.items():

                if value == normalized["from"]:

                    mapping[key] = normalized["to"]

        # Handle redirects
        for redirect in query.get(
            "redirects",
            []
        ):

            for key, value in mapping.items():

                if value == redirect["from"]:

                    mapping[key] = redirect["to"]

        pages = {
            page["title"]: page
            for page in query.get(
                "pages",
                []
            )
        }

        # ----------------------------------------------------
        # Validate each requested title
        # ----------------------------------------------------

        for requested in batch:

            final = mapping[requested]

            page = pages.get(final)

            valid = (
                page is not None
                and not page.get("missing")
                and "disambiguation"
                not in page.get(
                    "pageprops",
                    {}
                )
                and len(
                    page.get(
                        "extract",
                        ""
                    )
                ) >= MIN_EXTRACT_CHARS
            )

            if valid:

                results[requested] = final

            else:

                results[requested] = None

        time.sleep(1)

    return results


# ============================================================
# COLLECT ARTICLES
# ============================================================

def collect_articles(
    candidates,
    articles,
    seen
):
    """
    Verify candidates and:

    1. Skip the first SKIP_VALID_ARTICLES valid unique articles.
    2. Collect the next MAX_ARTICLES valid unique articles.

    This is important because we skip VALID articles,
    not simply the first N raw links.
    """

    print(
        f"\n--- Verifying candidates "
        f"({len(candidates)} found) ---\n"
    )

    valid_seen_count = 0

    for i in range(
        0,
        len(candidates),
        20
    ):

        # ----------------------------------------------------
        # Stop once we have collected the requested batch
        # ----------------------------------------------------

        if len(articles) >= MAX_ARTICLES:
            return

        chunk = candidates[
            i:i + 20
        ]

        results = verify_titles(
            chunk
        )

        for name in chunk:

            if len(articles) >= MAX_ARTICLES:
                return

            final = results.get(name)

            # ------------------------------------------------
            # Invalid article
            # ------------------------------------------------

            if final is None:

                print(
                    f"  ✗ skipped: {name}"
                )

                continue

            # ------------------------------------------------
            # Duplicate canonical article
            # ------------------------------------------------

            if final in seen:

                print(
                    f"  - duplicate: "
                    f"{name} -> {final}"
                )

                continue

            # ------------------------------------------------
            # This is a valid UNIQUE article
            # ------------------------------------------------

            seen.add(final)

            valid_seen_count += 1

            # ------------------------------------------------
            # Skip the first 100 valid unique articles
            # ------------------------------------------------

            if valid_seen_count <= SKIP_VALID_ARTICLES:

                print(
                    f"  → already collected "
                    f"#{valid_seen_count}: {final}"
                )

                continue

            # ------------------------------------------------
            # Collect this article for the NEW batch
            # ------------------------------------------------

            articles.append(final)

            print(
                f"  ✓ {len(articles):3d}  "
                f"{final}"
            )

    print(
        f"\n--- Valid unique articles examined: "
        f"{valid_seen_count} ---"
    )


# ============================================================
# CREATE WIKIPEDIA URL
# ============================================================

def make_wikipedia_url(title):

    return (
        WIKI_BASE
        + "/wiki/"
        + title.replace(" ", "_")
    )


# ============================================================
# SAVE CSV
# ============================================================

def save_articles(articles):

    os.makedirs(
        OUTPUT_DIR,
        exist_ok=True
    )

    with open(
        OUTPUT_FILE,
        "w",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.writer(file)

        writer.writerow([
            "article_id",
            "english_title",
            "wikipedia_url",
            "translation_status",
            "upload_status",
        ])

        for index, title in enumerate(
            articles
        ):

            writer.writerow([
                START_ID + index,
                title,
                make_wikipedia_url(title),
                "pending",
                "pending",
            ])


# ============================================================
# MAIN
# ============================================================

def main():

    errors = config.validate()

    if errors:

        print(
            "CONFIG ERROR:"
        )

        for error in errors:

            print(
                f"  - {error}"
            )

        sys.exit(1)

    print("=" * 60)

    print(
        "WIKIPEDIA GASES COLLECTOR"
    )

    print("=" * 60)

    print(
        f"Topic    : {TOPIC}"
    )

    print(
        f"ID range : "
        f"{START_ID}-{END_ID}"
    )

    print(
        f"Target   : "
        f"{MAX_ARTICLES} articles"
    )

    print(
        f"Skip     : "
        f"first {SKIP_VALID_ARTICLES} "
        f"valid unique articles"
    )

    print()

    # --------------------------------------------------------
    # Get candidates from List_of_gases
    # --------------------------------------------------------

    candidates = get_topic_links(
        TOPIC
    )

    if not candidates:

        print(
            "ERROR: Could not extract "
            "links from the topic page."
        )

        sys.exit(1)

    print(
        f"--- Found {len(candidates)} "
        f"candidate links on '{TOPIC}' ---"
    )

    # --------------------------------------------------------
    # Collect valid unique articles
    # --------------------------------------------------------

    articles = []
    seen = set()

    collect_articles(
        candidates,
        articles,
        seen
    )

    # --------------------------------------------------------
    # Check whether enough were found
    # --------------------------------------------------------

    if len(articles) < MAX_ARTICLES:

        print()

        print(
            f"ERROR: only {len(articles)} "
            f"new valid unique articles found, "
            f"need {MAX_ARTICLES}."
        )

        print(
            "Not saving a partial CSV."
        )

        print(
            "The List_of_gases page does not "
            "contain enough additional qualifying "
            "articles under the current validation rules."
        )

        sys.exit(1)

    # --------------------------------------------------------
    # ID safety check
    # --------------------------------------------------------

    last_id = (
        START_ID
        + len(articles)
        - 1
    )

    if last_id > END_ID:

        print(
            f"ERROR: last ID {last_id} "
            f"exceeds END_ID {END_ID}."
        )

        sys.exit(1)

    # --------------------------------------------------------
    # Save
    # --------------------------------------------------------

    save_articles(
        articles
    )

    # --------------------------------------------------------
    # Summary
    # --------------------------------------------------------

    print()

    print("=" * 60)

    print(
        f"TOTAL ARTICLES COLLECTED: "
        f"{len(articles)}"
    )

    print(
        f"IDs: "
        f"{START_ID}-{last_id}"
    )

    print(
        f"✓ CSV saved to: "
        f"{OUTPUT_FILE}"
    )

    print("=" * 60)


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":
    main()