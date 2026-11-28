import json
import tomllib
from pathlib import Path

from liftlab.db import connect

CLAIMS_PATH = Path(__file__).resolve().parent.parent / "data" / "claims.toml"
CATEGORIES = {"T": "training", "N": "nutrition", "S": "supplements"}


def seed_claims(path: Path = CLAIMS_PATH) -> int:
    claims = tomllib.loads(path.read_text())["claims"]
    with connect() as conn:
        for c in claims:
            # Text fields follow the file; status and pipeline output are owned by the DB.
            conn.execute(
                """
                INSERT INTO claims (id, category, statement, reasoning, initial_read, initial_note, lifting_context,
                                    criteria)
                VALUES (%(id)s, %(category)s, %(statement)s, %(reasoning)s, %(read)s, %(note)s,
                        %(lifting_context)s, %(criteria)s)
                ON CONFLICT (id) DO UPDATE SET
                    category     = EXCLUDED.category,
                    statement    = EXCLUDED.statement,
                    reasoning    = EXCLUDED.reasoning,
                    initial_read = EXCLUDED.initial_read,
                    initial_note = EXCLUDED.initial_note,
                    lifting_context = EXCLUDED.lifting_context,
                    criteria     = EXCLUDED.criteria,
                    updated_at   = now()
                """,
                {
                    "id": c["id"],
                    "category": CATEGORIES[c["id"][0]],
                    "statement": c["statement"],
                    "reasoning": c.get("reasoning"),
                    "read": c.get("read"),
                    "note": c.get("note"),
                    # Training claims are about lifting by definition; others opt in.
                    "lifting_context": c.get("lifting_context", c["id"].startswith("T")),
                    "criteria": json.dumps(c["criteria"]) if c.get("criteria") else None,
                },
            )
    return len(claims)
