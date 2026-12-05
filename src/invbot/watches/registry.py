"""Watch registry over DynamoDB (pk=WATCH). Backend is swappable for tests."""

from __future__ import annotations

from datetime import UTC, datetime

from invbot.watches.model import Watch


class StateBackend:
    def put(self, pk, sk, item, ttl_seconds=None):
        from invbot import state

        state.put(pk, sk, item, ttl_seconds)

    def get(self, pk, sk):
        from invbot import state

        return state.get(pk, sk)

    def delete(self, pk, sk):
        from invbot import state

        state.delete(pk, sk)

    def query(self, pk):
        from invbot import state

        return state.query(pk)


class Registry:
    PK = "WATCH"

    def __init__(self, backend=None):
        self.db = backend or StateBackend()

    def all(self) -> list[Watch]:
        return sorted((Watch.from_item(i) for i in self.db.query(self.PK)), key=lambda w: w.name.lower())

    def get(self, watch_id: str) -> Watch | None:
        item = self.db.get(self.PK, watch_id)
        return Watch.from_item(item) if item else None

    def find(self, ref: str) -> Watch | None:
        """By id, ticker, or name (case-insensitive)."""
        r = ref.strip().lstrip("$").lower()
        watches = self.all()
        for w in watches:
            if r in (w.id, (w.ticker or "").lower(), w.name.lower()):
                return w
        starts = [w for w in watches if w.name.lower().startswith(r)]
        return starts[0] if len(starts) == 1 else None

    def save(self, w: Watch, *, merge: bool = False) -> Watch:
        """merge=True (re-adding from intake): keep earlier settings the new row leaves empty.
        merge=False (edits): save exactly what's given, so clearing a field sticks."""
        now = datetime.now(UTC).isoformat(timespec="seconds")
        old = self.get(w.id)
        w.created_at = (old.created_at if old else None) or now
        w.updated_at = now
        if old and merge:   # re-adding keeps what was set before unless the new row sets it
            for f in ("thesis", "aliases", "exclude_terms", "competitors", "triggers", "cadence", "channel",
                      "domain", "position"):
                if not getattr(w, f):
                    setattr(w, f, getattr(old, f))
        self.db.put(self.PK, w.id, w.to_item())
        return w

    def remove(self, watch_id: str) -> None:
        self.db.delete(self.PK, watch_id)
