import asyncio
import logging
import random
import re
from datetime import datetime, timezone

import pandas as pd
from playwright.async_api import async_playwright, TimeoutError as PWTimeout
from playwright_stealth import Stealth
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

# ── Config ────────────────────────────────────────────────────────────────────
MAX_PRODUCTS = 100
MAX_RETRIES  = 3
CONCURRENCY  = 5          # 27 categories → ~5-6 parallel batches
DELAY_MIN    = 2.0
DELAY_MAX    = 4.0
DB_URL       = "postgresql+psycopg2://airflow:airflow@localhost:5432/analysis"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

URLS = [
    "https://www.amazon.co.uk/gp/bestsellers/electronics",
    "https://www.amazon.co.uk/gp/bestsellers/computers",
    "https://www.amazon.co.uk/gp/bestsellers/videogames",
    "https://www.amazon.co.uk/gp/bestsellers/software",
    "https://www.amazon.co.uk/gp/bestsellers/books",
    "https://www.amazon.co.uk/gp/bestsellers/music",
    "https://www.amazon.co.uk/gp/bestsellers/dvd",
    "https://www.amazon.co.uk/gp/bestsellers/kitchen",
    "https://www.amazon.co.uk/gp/bestsellers/diy",
    "https://www.amazon.co.uk/gp/bestsellers/sports",
    "https://www.amazon.co.uk/gp/bestsellers/appliances",
    "https://www.amazon.co.uk/gp/bestsellers/lighting",
    "https://www.amazon.co.uk/gp/bestsellers/beauty",
    "https://www.amazon.co.uk/gp/bestsellers/drugstore",          # fixed (was hpc)
    "https://www.amazon.co.uk/gp/bestsellers/fashion",          # fixed (covers clothing/shoes/jewelry/watch)
    "https://www.amazon.co.uk/gp/bestsellers/baby",
    "https://www.amazon.co.uk/gp/bestsellers/pet-supplies",
    "https://www.amazon.co.uk/gp/bestsellers/musical-instruments",
    "https://www.amazon.co.uk/gp/bestsellers/automotive",
    "https://www.amazon.co.uk/gp/bestsellers/grocery",
    "https://www.amazon.co.uk/gp/bestsellers/industrial",
]

# ── Selectors (used in scroll stabilisation check and JS extraction) ──────────
CARD_SEL = "div.zg-grid-general-faceout, li.zg-item-immersion"


# ── Helpers ───────────────────────────────────────────────────────────────────
def _parse_price(raw: str) -> float | None:
    m = re.search(r"[\d,]+\.?\d*", raw.replace(",", ""))
    return float(m.group()) if m else None


def _page_url(base: str, page_num: int) -> str:
    base_clean = base.split("?")[0].rstrip("/")
    return base_clean if page_num == 1 else f"{base_clean}?pg={page_num}"


# ── Scroll helper ─────────────────────────────────────────────────────────────
async def _scroll_to_load_all(page) -> None:
    """
    Scroll in viewport-sized steps so every card fires its IntersectionObserver.
    Repeats only if scrollHeight grew (new cards extended the page).
    """
    prev_h = -1
    for _ in range(6):
        h: int = await page.evaluate("document.body.scrollHeight")
        if h == prev_h:
            break
        prev_h = h
        pos = 0
        while pos < h:
            await page.evaluate(f"window.scrollTo(0, {pos})")
            await asyncio.sleep(0.25)
            pos += 900          # ~viewport height — one step per screen
        await page.evaluate(f"window.scrollTo(0, {h})")
        await asyncio.sleep(0.8)

    # Wait for card count to stabilise (max 3 s)
    prev_count = -1
    for _ in range(6):
        count: int = await page.eval_on_selector_all(CARD_SEL, "els => els.length")
        if count == prev_count:
            break
        prev_count = count
        await asyncio.sleep(0.5)

    await page.evaluate("window.scrollTo(0, 0)")


# ── Bulk JS extraction (one IPC call for all cards on the page) ──────────────
_EXTRACT_JS = """
() => {
  const cards = Array.from(document.querySelectorAll(
    'div.zg-grid-general-faceout, li.zg-item-immersion'
  ));
  return cards.map(card => {
    // ASIN
    const faceout = card.querySelector('div.p13n-sc-uncoverable-faceout');
    let asin = faceout ? faceout.id : null;

    // URL
    const linkEl = card.querySelector('a.a-link-normal[role="link"]');
    const href   = linkEl ? (linkEl.getAttribute('href') || '') : '';
    const url    = href.startsWith('/') ? 'https://www.amazon.co.uk' + href : href;
    if (!asin) {
      const m = url.match(/[/]dp[/]([A-Z0-9]{10})/);
      asin = m ? m[1] : null;
    }

    // Name
    const titleEl = card.querySelector('div[class*="p13n-sc-css-line-clamp"]');
    let name = titleEl ? titleEl.textContent.trim() : null;
    if (!name) {
      const imgEl = card.querySelector('img[class*="p13n-product-image"]');
      name = imgEl ? (imgEl.getAttribute('alt') || '').trim() : null;
    }
    if (!name) {
      for (const line of card.textContent.split('\\n')) {
        const t = line.trim();
        if (t.length > 8) { name = t; break; }
      }
    }

    // Price (raw string — parsed in Python)
    const priceEl = card.querySelector('span[class*="p13n-sc-price"]');
    const priceText = priceEl ? priceEl.textContent.trim() : null;

    // Image — highest-area variant from data-a-dynamic-image JSON
    const imgEl = card.querySelector('img[class*="p13n-product-image"]');
    let imageUrl = null;
    if (imgEl) {
      try {
        const variants = JSON.parse(imgEl.getAttribute('data-a-dynamic-image') || '{}');
        let best = 0;
        for (const [u, dims] of Object.entries(variants)) {
          const area = dims[0] * dims[1];
          if (area > best) { best = area; imageUrl = u; }
        }
      } catch(e) {}
      if (!imageUrl) imageUrl = imgEl.getAttribute('src') || null;
    }

    // Stars + ratings count — both in "4.5 out of 5 stars, 887,160 ratings"
    const reviewEl = card.querySelector('a[aria-label*="stars"]');
    const reviewLabel = reviewEl ? (reviewEl.getAttribute('aria-label') || '') : '';

    // Rank badge — lives in a sibling div inside card.parentElement, not inside the card itself
    const badgeEl = card.parentElement
      ? card.parentElement.querySelector('span.zg-bdg-text')
      : null;
    const rankBadge = badgeEl ? badgeEl.textContent.trim().replace(/^#/, '') : null;

    return { asin, name, priceText, imageUrl, url, reviewLabel, rankBadge };
  });
}
"""


def _parse_card(raw: dict) -> dict | None:
    """Post-process one raw JS-extracted card dict into the final schema."""
    if not raw.get("name"):
        return None

    # Only keep cards that carry the rank badge — filters out "New Releases" injections
    badge = raw.get("rankBadge", "")
    page_rank = int(badge) if badge and badge.isdigit() else None
    if page_rank is None:
        return None

    price = _parse_price(raw["priceText"]) if raw.get("priceText") else None

    label = raw.get("reviewLabel", "")
    m_s = re.search(r"([\d.]+)\s+out of", label)
    m_n = re.search(r"([\d,]+)\s+rating", label)

    return {
        "asin":        raw.get("asin"),
        "name":        raw["name"],
        "price_gbp":   price,
        "image_url":   raw.get("imageUrl"),
        "url":         raw.get("url", ""),
        "stars":       float(m_s.group(1)) if m_s else None,
        "num_ratings": int(m_n.group(1).replace(",", "")) if m_n else None,
        "_page_rank":  page_rank,   # rank from the badge, used by scrape_category
    }


# ── Page fetcher ──────────────────────────────────────────────────────────────
async def _fetch_page(browser, url: str, label: str) -> list[dict] | None:
    for attempt in range(1, MAX_RETRIES + 1):
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            locale="en-GB",
            timezone_id="Europe/London",
            viewport={"width": 1920, "height": 1080},
        )
        page = await context.new_page()
        await Stealth().apply_stealth_async(page)

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            await page.wait_for_selector(CARD_SEL, timeout=15_000)
            await _scroll_to_load_all(page)

            # Extract all cards in one JS call instead of N×8 Playwright round-trips
            raw_cards: list[dict] = await page.evaluate(_EXTRACT_JS)
            log.debug("[%s] %d raw cards after scroll", label, len(raw_cards))

            rows = [r for raw in raw_cards if (r := _parse_card(raw))]
            return rows

        except PWTimeout:
            log.warning("[%s] timeout (attempt %d/%d) — %s", label, attempt, MAX_RETRIES, url)
        except Exception as exc:
            log.warning("[%s] error (attempt %d/%d): %s", label, attempt, MAX_RETRIES, exc)
        finally:
            try:
                await context.close()
            except Exception:
                pass

        if attempt < MAX_RETRIES:
            backoff = 2 ** attempt + random.uniform(0, 1)
            log.info("[%s] retrying in %.1fs…", label, backoff)
            await asyncio.sleep(backoff)

    return None


# ── Category scraper ──────────────────────────────────────────────────────────
async def scrape_category(browser, base_url: str, semaphore: asyncio.Semaphore) -> list[dict]:
    category    = base_url.split("/gp/bestsellers/")[1].split("/")[0]
    subcategory = base_url.rstrip("/").split("/")[-1].split("?")[0]
    results: list[dict] = []
    rank = 0

    async with semaphore:
        for page_num in range(1, 3):        # 2 pages × up to 50 items = 100
            if rank >= MAX_PRODUCTS:
                break

            raw_rows = await _fetch_page(browser, _page_url(base_url, page_num), category)

            if raw_rows is None:
                log.warning("[%s] giving up on page %d", category, page_num)
                break
            if not raw_rows:
                break

            for row in raw_rows:
                if rank >= MAX_PRODUCTS:
                    break
                # Use the rank badge value scraped from the page — accurate even
                # when some cards are skipped during parsing
                page_rank = row.pop("_page_rank")
                rank = page_rank
                row["rank"]        = rank
                row["category"]    = category
                row["subcategory"] = subcategory
                row["scraped_at"]  = datetime.now(timezone.utc)
                results.append(row)

            log.info("[%s] page %d → %d products", category, page_num, rank)

            if len(raw_rows) < 45:          # genuine last page
                break

            await asyncio.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

    log.info("[%s] done — %d rows", category, len(results))
    return results


# ── Orchestrator ──────────────────────────────────────────────────────────────
async def scrape_all(urls: list[str]) -> pd.DataFrame:
    semaphore = asyncio.Semaphore(CONCURRENCY)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        results = await asyncio.gather(
            *[scrape_category(browser, url, semaphore) for url in urls],
            return_exceptions=True,
        )
        await browser.close()

    rows: list[dict] = []
    for r in results:
        if isinstance(r, Exception):
            log.error("Category task failed: %s", r)
        else:
            rows.extend(r)

    return pd.DataFrame(rows)


# ── DB upsert ─────────────────────────────────────────────────────────────────
_TABLE = "amazon_uk_bestsellers"

_DDL = f"""
    CREATE TABLE IF NOT EXISTS {_TABLE} (
        asin         TEXT,
        category     TEXT,
        subcategory  TEXT,
        rank         INT,
        name         TEXT,
        price_gbp    NUMERIC(10,2),
        image_url    TEXT,
        url          TEXT,
        stars        NUMERIC(3,1),
        num_ratings  BIGINT,
        scraped_at   TIMESTAMPTZ
    )
"""


def upsert_to_postgres(df: pd.DataFrame) -> None:
    if df.empty:
        log.warning("Nothing to load — empty DataFrame")
        return

    df = df[df["asin"].notna() & (df["asin"] != "")].copy()
    if df.empty:
        log.warning("No rows with a valid ASIN — nothing upserted")
        return

    df["num_ratings"] = df["num_ratings"].astype("Int64")

    engine = create_engine(DB_URL)

    with engine.connect() as conn:
        conn.execute(text(_DDL))
        # Add new columns to any pre-existing table
        for col_def in [
            f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS image_url   TEXT",
            f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS stars       NUMERIC(3,1)",
            f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS num_ratings INT",
        ]:
            conn.execute(text(col_def))
        # Rename old column names if they exist from a previous schema version
        for old, new in [("rating", "stars"), ("review_count", "num_ratings")]:
            conn.execute(text(f"""
                DO $$ BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = '{_TABLE}' AND column_name = '{old}'
                    ) AND NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = '{_TABLE}' AND column_name = '{new}'
                    ) THEN
                        ALTER TABLE {_TABLE} RENAME COLUMN {old} TO {new};
                    END IF;
                END $$
            """))
        conn.execute(text(f"DELETE FROM {_TABLE} WHERE asin IS NULL OR category IS NULL"))
        conn.execute(text(f"""
            DELETE FROM {_TABLE} a
            USING {_TABLE} b
            WHERE a.ctid < b.ctid
              AND a.asin = b.asin
              AND a.category = b.category
        """))
        conn.execute(text(f"""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_{_TABLE}_asin_cat
            ON {_TABLE} (asin, category)
        """))
        conn.commit()

    stmt = pg_insert(_reflect_table(engine)).values(df.to_dict(orient="records"))
    stmt = stmt.on_conflict_do_update(
        index_elements=["asin", "category"],
        set_={
            "rank":        stmt.excluded.rank,
            "name":        stmt.excluded.name,
            "subcategory": stmt.excluded.subcategory,
            "price_gbp":   stmt.excluded.price_gbp,
            "image_url":   stmt.excluded.image_url,
            "url":         stmt.excluded.url,
            "stars":       stmt.excluded.stars,
            "num_ratings": stmt.excluded.num_ratings,
            "scraped_at":  stmt.excluded.scraped_at,
        },
    )
    with engine.begin() as conn:
        conn.execute(stmt)

    log.info("Upserted %d rows into %s", len(df), _TABLE)


def _reflect_table(engine):
    from sqlalchemy import MetaData
    meta = MetaData()
    meta.reflect(bind=engine, only=[_TABLE])
    return meta.tables[_TABLE]


# ── Entrypoint ────────────────────────────────────────────────────────────────
def run_scrape_and_load(**context):
    df = asyncio.run(scrape_all(URLS))
    log.info(
        "Scraped %d total rows across %d categories",
        len(df),
        df["category"].nunique() if not df.empty else 0,
    )
    upsert_to_postgres(df)


if __name__ == "__main__":
    run_scrape_and_load()
