"""
News from the command line (the Python version's news_scraper.py and images.py):

  python -m app.news.cli refresh                                   every active brand, last 30 days, India
  python -m app.news.cli refresh --brand "Mortein"                  one brand from news_brands
  python -m app.news.cli refresh --brand "Baygon | Bayer's insect spray brand | spray"   a brand not in the table
  python -m app.news.cli refresh --days 7 --country US              IN, US, UK, AU, SA, DE
  python -m app.news.cli refresh --no-ai                            keyword sorting only (no AI)
  python -m app.news.cli refresh --no-images                        skip looking up article pictures
  python -m app.news.cli images                                     pictures for stories not checked yet
  python -m app.news.cli images --retry-blocked                     also try again the sites that refused (via Zyte when set)
  python -m app.news.cli images --retry-failed                      look again for every story without a picture
  python -m app.news.cli images --all                               every story still waiting, with progress (Ctrl+C stops)
  python -m app.news.cli images --report                           how many stories have a picture, and why the rest do not
  python -m app.news.cli rejudge                                    judge every saved story again with the current prompt
  python -m app.news.cli rejudge --brand HIT                        only one brand
  python -m app.news.cli backfill                                   five years of topic news, a month at a time
                                                                    (Ctrl+C stops; the same command carries on)
  python -m app.news.cli backfill --topic Dengue --country IN       one topic, one Google News edition
  python -m app.news.cli backfill --years 1 --ai                    one year; the AI confirms each headline
  python -m app.news.cli backfill --retry-failed                    search the windows that failed again
  python -m app.news.cli backfill --status                          progress so far, without searching
"""
import argparse
import asyncio
import sys
import time
from datetime import date

from dotenv import load_dotenv

load_dotenv()

from app.db.connection import db  # noqa: E402
from app.news.backfill import BackfillOptions, months_back, progress, run_backfill, summary_line  # noqa: E402
from app.news.refresh import RefreshOptions, RefreshRunningError, backfill_images, rejudge_saved, start_refresh  # noqa: E402
from app.news.scheduler import refresh_defaults  # noqa: E402
from app.news.store import image_report, load_brands  # noqa: E402
from app.news.topic_news import topic_countries  # noqa: E402
from app.news.topics import topics_named  # noqa: E402
from app.news.types import NewsBrand  # noqa: E402


def parse_brand(line: str) -> NewsBrand:
    """'Name | what it is | extra, search, terms' (the brands.txt form). The last two are optional."""
    parts = [p.strip() for p in line.split("|")]
    name = parts[0] if len(parts) > 0 else ""
    about = parts[1] if len(parts) > 1 else ""
    terms = parts[2] if len(parts) > 2 else ""
    return NewsBrand(name=name, about=about, search_terms=[t.strip() for t in terms.split(",") if t.strip()])


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("command", choices=["refresh", "images", "rejudge", "backfill"])
    parser.add_argument("--brand", action="append", dest="brands", default=[])
    parser.add_argument("--days", type=int, default=None)
    parser.add_argument("--country", action="append", dest="countries", default=[])
    parser.add_argument("--topic", action="append", dest="topics", default=[])
    parser.add_argument("--years", type=int, default=5)
    parser.add_argument("--status", action="store_true", default=False)
    parser.add_argument("--no-ai", action="store_false", dest="ai", default=None)
    parser.add_argument("--ai", action="store_true", dest="ai")
    parser.add_argument("--no-images", action="store_false", dest="images", default=True)
    parser.add_argument("--retry-blocked", action="store_true", dest="retry_blocked", default=False)
    parser.add_argument("--retry-failed", action="store_true", dest="retry_failed", default=False)
    parser.add_argument("--report", action="store_true", default=False)
    parser.add_argument("--all", action="store_true", default=False)
    parser.add_argument("--workers", type=int, default=4)
    return parser.parse_args(argv)


IMAGE_BATCH = 100
GOOGLE_PAUSE_S = 300
GOOGLE_MAX_PAUSES = 3
NETWORK_WAIT_S = 60
NETWORK_MAX_WAITS = 30


async def _all_images(a: argparse.Namespace) -> None:
    """`images --all`: every pending story, a batch at a time, with progress. Each link is tried once per run; links
    that failed for now (timeouts, 429) stay pending for the next run. When Google itself refuses most of a batch,
    waits 5 minutes; after 3 such waits in a row it stops (run the same command later). Ctrl+C stops safely."""
    pending = await db.query_one(
        """SELECT COUNT(DISTINCT url)::int AS links, COUNT(*)::int AS stories FROM news
            WHERE origin = 'google_news' AND url IS NOT NULL AND NOT image_checked"""
    )
    total = pending["links"]
    print(f"{pending['stories']} stories ({total} links) waiting for a picture · {a.workers} at a time", flush=True)
    tried: list[str] = []
    found = later = pauses = 0
    started = time.monotonic()
    outages = 0
    while True:
        try:
            result = await backfill_images(
                limit=IMAGE_BATCH, workers=a.workers, retry_blocked=a.retry_blocked, retry_failed=a.retry_failed, skip=tried,
            )
        except Exception as error:  # noqa: BLE001
            # Internet or database gone for a moment (e.g. "getaddrinfo failed"): wait and carry on. Stories saved
            # before the failure keep their results; the rest of the batch is tried again.
            outages += 1
            if outages > NETWORK_MAX_WAITS:
                print(f"Still failing after {NETWORK_MAX_WAITS} waits ({error}). Stopped; run the same command again.")
                break
            print(f"Network or database error: {error} · waiting {NETWORK_WAIT_S}s ({outages}/{NETWORK_MAX_WAITS})", flush=True)
            await asyncio.sleep(NETWORK_WAIT_S)
            continue
        outages = 0
        if not result["checked"]:
            break
        tried += result["urls"]
        found += result["withImage"]
        later += result["retryLater"]
        done = len(tried)
        minutes = (time.monotonic() - started) / 60
        left = max(total - done, 0)
        eta = f"~{left * minutes / done:.0f} min left" if done and left else ""
        print(
            f"{done}/{total} links · {found} pictures ({found * 100 // done}%) · {later} to retry later · "
            f"{minutes:.0f} min {eta}",
            flush=True,
        )
        if result["googleBusy"] * 2 > result["checked"]:
            pauses += 1
            if pauses > GOOGLE_MAX_PAUSES:
                print("Google keeps refusing (429). Stopped; run the same command again later to carry on.")
                break
            print(f"Google says too many requests: waiting {GOOGLE_PAUSE_S // 60} min ({pauses}/{GOOGLE_MAX_PAUSES})", flush=True)
            await asyncio.sleep(GOOGLE_PAUSE_S)
        else:
            pauses = 0
    print(f"Done: {len(tried)} links looked up, {found} got a picture, {later} failed for now (the same command retries them)")


async def main() -> None:
    a = _parse_args(sys.argv[1:])
    a.countries = [c.upper() for c in a.countries]
    a.country = a.countries[0] if a.countries else None
    await db.connect()
    try:
        if a.command == "backfill":
            topics = topics_named(a.topics)
            countries = a.countries or topic_countries()
            if a.years < 1 or a.years > 20:
                raise ValueError("--years must be from 1 to 20")
            if a.status:
                print(summary_line(await progress(topics, countries, months_back(date.today(), a.years)[-1])))
                return
            options = BackfillOptions(
                topics=topics, countries=countries, years=a.years, ai=bool(a.ai), retry_failed=a.retry_failed,
            )
            final = await run_backfill(options, out=lambda line: print(line, flush=True))
            print(summary_line(final))
            return

        if a.command == "images":
            if a.report:
                report = await image_report()
                totals = report["totals"]
                print(
                    f"Stories: {totals['stories']} · with a picture: {totals['with_image']} · "
                    f"not looked up yet: {totals['not_checked']} · no picture: {totals['no_image']}"
                )
                if report["reasons"]:
                    print("\nWhy stories have no picture:")
                    for r in report["reasons"]:
                        print(f"  {str(r['stories']).rjust(4)}  {r['reason']}")
                return
            if a.all:
                await _all_images(a)
                return
            result = await backfill_images(retry_blocked=a.retry_blocked, retry_failed=a.retry_failed)
            print(f"Looked up {result['checked']} stories, {result['withImage']} have an image")
            return

        if a.command == "rejudge":
            names = [parse_brand(b).name for b in a.brands] if a.brands else None
            results = await rejudge_saved(names)
            if not results:
                print("No saved stories to judge.")
            for r in results:
                print(f"{r['brand']}: {r['checked']} checked · {r['about']} about the brand · {r['related']} related · {r['removed']} removed")
            return

        # refresh: a --brand that names a row of news_brands uses that row; anything else is taken as a brands.txt line.
        adhoc = None
        names = None
        if a.brands:
            parsed = [parse_brand(b) for b in a.brands]
            stored = await load_brands([p.name for p in parsed])
            stored_names = {b.name.lower() for b in stored}
            missing = [p for p in parsed if p.name.lower() not in stored_names]
            if missing:
                adhoc = [*stored, *missing]
            else:
                names = [b.name for b in stored]

        defaults = refresh_defaults()
        run, task = await start_refresh(RefreshOptions(
            days=a.days if a.days is not None else defaults["days"],
            country=a.country or defaults["country"],
            ai=a.ai is not False, images=a.images, brands=names, adhoc_brands=adhoc, started_by="cli",
        ))
        ai_model = run.get("ai_model")
        print(
            f"Refresh {run['id']}: {', '.join(run['brands'])} · last {run['days']} days · {run['country']} · "
            f"{f'sorted by {ai_model}' if ai_model else 'keyword sorting'}"
        )
        notes = run.get("notes") or {}
        if isinstance(notes, str):
            import json
            notes = json.loads(notes)
        if notes.get("ai"):
            print(f"  {notes['ai']}")
        finished = await task
        if finished["status"] == "failed":
            raise RuntimeError(finished.get("error") or "refresh failed")
        finished_notes = finished.get("notes") or {}
        if isinstance(finished_notes, str):
            import json
            finished_notes = json.loads(finished_notes)
        per_brand = finished_notes.get("brands") or {}
        for name in finished["brands"]:
            b = per_brand.get(name)
            if not b:
                continue
            print(f"\n== {name}")
            for s in b["searches"]:
                print(f"   {s}")
            print(f"   {b['about']} about the brand, {b['related']} related, {b['dropped']} unrelated removed")
        with_image = finished.get("with_image")
        print(f"\nSaved {finished['saved']} stories ({finished['found']} found" + (f", {with_image} with a picture)" if with_image is not None else ")"))
    finally:
        await db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped. Run the same command again to carry on where it stopped.", file=sys.stderr)
        sys.exit(130)
    except RefreshRunningError as error:
        print(f"A refresh is already running (started {error.run['started_at']})", file=sys.stderr)
        sys.exit(1)
    except Exception as error:  # noqa: BLE001
        print(str(error), file=sys.stderr)
        sys.exit(1)
