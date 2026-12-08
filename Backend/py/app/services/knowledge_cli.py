"""
Knowledge Hub from the command line (run from Backend/py):

  python -m app.services.knowledge_cli embed         embeds chunks that have no embedding yet
  python -m app.services.knowledge_cli embed --all   embeds every chunk again (after changing the model)

Backend/.env is loaded before the app is imported: the database module reads its settings when it is imported.
"""
import asyncio
import sys

from dotenv import load_dotenv

load_dotenv()

from app.db.connection import db  # noqa: E402
from app.services.knowledge import embed_missing  # noqa: E402


async def _embed(everything: bool) -> None:
    await db.connect()
    try:
        await embed_missing(everything=everything)
    finally:
        await db.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["embed"]:
        asyncio.run(_embed("--all" in sys.argv))
    else:
        print(__doc__)
