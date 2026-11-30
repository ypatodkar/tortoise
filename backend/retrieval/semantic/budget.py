"""Embedding charges participate in the same atomic repository ledger as summaries."""

from backend.knowledge.enrichment import Settings


class Budget:
    def __init__(self, knowledge):
        self.knowledge = knowledge

    def available(self, repo, db):
        config = self.knowledge.db.limits(repo, Settings.load(repo), db)
        tokens, cost = db.execute(
            """SELECT coalesce(sum(input_tokens+output_tokens+reserved_tokens),0),
            coalesce(sum(usage_cost+reserved_cost),0) FROM repository_spend WHERE repo=?""",
            (repo,),
        ).fetchone()
        return dict(
            available_tokens=None
            if config.token_budget is None
            else max(0, config.token_budget - tokens),
            available_cost=max(0, config.cost_budget - cost),
        )

    def remaining(self, repo):
        self.knowledge.initialize()
        with self.knowledge.db.catalog.connection() as db:
            return self.available(repo, db)

    def reserve(self, repo, key, purpose, tokens, cost):
        with self.knowledge.db.catalog.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            left = self.available(repo, db)
            if (
                cost > left["available_cost"]
                or left["available_tokens"] is not None
                and tokens > left["available_tokens"]
            ):
                raise ValueError("The remaining repository budget cannot cover this embedding request.")
            return db.execute(
                """INSERT INTO embedding_attempts(repo,scope,purpose,status,reserved_tokens,reserved_cost)
                VALUES(?,?,?,'reserved',?,?)""",
                (repo, key, purpose, tokens, cost),
            ).lastrowid

    def settle(self, attempt, tokens, cost, uncertain=False):
        with self.knowledge.db.catalog.connection() as db:
            if uncertain:
                db.execute("UPDATE embedding_attempts SET status='unconfirmed' WHERE id=?", (attempt,))
            else:
                db.execute(
                    """UPDATE embedding_attempts SET status='settled',reserved_tokens=0,reserved_cost=0,
                        input_tokens=?,usage_cost=? WHERE id=?""",
                    (tokens, cost, attempt),
                )

    def usage(self, repo, key):
        self.knowledge.initialize()
        with self.knowledge.db.catalog.connection() as db:
            return {
                r["purpose"]: dict(
                    requests=r["n"], tokens=r["tokens"], cost=r["cost"], reserved=r["reserved"]
                )
                for r in db.execute(
                    """SELECT purpose,count(*) n,sum(input_tokens) tokens,sum(usage_cost) cost,sum(reserved_cost) reserved
                   FROM embedding_attempts WHERE repo=? AND scope=? GROUP BY purpose""",
                    (repo, key),
                )
            }
