"""Firestore access (Native mode, through google-cloud-firestore).

Collections:
- ratings/{rating_id}: one quick-form answer. Written with set() by the id the app made, so a resend replaces the
  same document instead of adding another.
- usage/{install_id}_{week_start}: one app's counts for one week. set() again, so a retry replaces the row.
- versions/{app_version}: the app versions seen, so the admin page can run one aggregation query per version.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Iterator

from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

BATCH = 400  # Firestore takes at most 500 writes per batch


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _aggregate(query: Any) -> dict[str, Any]:
    """Run an aggregation query; {alias: value}."""
    out: dict[str, Any] = {}
    for row in query.get():
        for result in row:
            out[result.alias] = result.value
    return out


class FeedbackStore:
    def __init__(self, client: firestore.Client, prefix: str = ""):
        self.client = client
        self.ratings = client.collection(f"{prefix}ratings")
        self.usage = client.collection(f"{prefix}usage")
        self.versions = client.collection(f"{prefix}versions")

    # ----------------------------------------------------------------- writes
    def put_rating(self, rating: dict[str, Any]) -> None:
        batch = self.client.batch()
        batch.set(self.ratings.document(rating["rating_id"]), {**rating, "received_at": firestore.SERVER_TIMESTAMP})
        batch.set(self.versions.document(rating["app_version"]), {"seen": firestore.SERVER_TIMESTAMP}, merge=True)
        batch.commit()

    def put_usage(self, usage: dict[str, Any]) -> str:
        week_start = date.fromisoformat(usage["week_start"])
        jobs: dict[str, dict[str, int]] = usage.get("jobs", {})
        doc_id = f"{usage['install_id']}_{usage['week_start']}"
        self.usage.document(doc_id).set({
            **usage,
            "week": monday(week_start).isoformat(),  # the calendar week, for the weekly totals
            "total_pages": sum(usage.get("pages", {}).values()),
            "total_jobs": sum(n for outcomes in jobs.values() for n in outcomes.values()),
            "total_errors": sum(outcomes.get("error", 0) for outcomes in jobs.values()),
            "total_model_calls": sum(n for p in usage.get("model_calls", {}).values() for n in p.values()),
            "received_at": firestore.SERVER_TIMESTAMP,
        })
        return doc_id

    def delete_install(self, install_id: str) -> int:
        """Delete every rating and usage row of one install, in batches; how many went."""
        refs = [snap.reference
                for collection in (self.ratings, self.usage)
                for snap in collection.where(filter=FieldFilter("install_id", "==", install_id))
                .select(["install_id"]).stream()]
        for start in range(0, len(refs), BATCH):
            batch = self.client.batch()
            for ref in refs[start:start + BATCH]:
                batch.delete(ref)
            batch.commit()
        return len(refs)

    # ------------------------------------------------------------------ reads
    def latest_ratings(self, limit: int = 50) -> list[dict[str, Any]]:
        query = self.ratings.order_by("received_at", direction=firestore.Query.DESCENDING).limit(limit)
        return [snap.to_dict() for snap in query.stream()]

    def _rated(self, query: Any) -> dict[str, Any]:
        """Count and average rating of a query; average None when it has none (Firestore gives 0 for nothing)."""
        agg = _aggregate(query.count(alias="count").avg("rating", alias="average"))
        count = int(agg.get("count") or 0)
        return {"count": count, "average": float(agg["average"]) if count and agg.get("average") is not None else None}

    def overall(self) -> dict[str, Any]:
        rows = int(_aggregate(self.usage.count(alias="rows")).get("rows") or 0)
        return {**self._rated(self.ratings), "usage_rows": rows}

    # by_version and weekly need composite indexes in Firestore (deploy-gcp.sh step 4 makes them; the emulator does not
    # ask for any): ratings (app_version, rating) and usage (week, total_errors, total_jobs, total_model_calls,
    # total_pages). A new filtered sum or average needs one too.
    def by_version(self) -> list[dict[str, Any]]:
        """Count and average rating per app version, newest version first."""
        rows = []
        for version in self.versions.stream():
            rated = self._rated(self.ratings.where(filter=FieldFilter("app_version", "==", version.id)))
            if rated["count"]:
                rows.append({"version": version.id, **rated})
        return sorted(rows, key=lambda r: _version_key(r["version"]), reverse=True)

    def chip_counts(self, chips: list[str]) -> dict[str, int]:
        return {chip: int(_aggregate(self.ratings.where(filter=FieldFilter("chips", "array_contains", chip))
                                     .count(alias="count")).get("count") or 0)
                for chip in chips}

    def weekly(self, today: date, weeks: int = 12) -> list[dict[str, Any]]:
        """Installs that sent counts, pages, jobs, errors and model calls per calendar week, newest first."""
        out = []
        for back in range(weeks):
            week = (monday(today) - timedelta(weeks=back)).isoformat()
            query = self.usage.where(filter=FieldFilter("week", "==", week))
            agg = _aggregate(query.count(alias="installs")
                             .sum("total_pages", alias="pages").sum("total_jobs", alias="jobs")
                             .sum("total_errors", alias="errors").sum("total_model_calls", alias="model_calls"))
            if agg.get("installs"):
                out.append({"week": week, **{k: int(agg.get(k) or 0)
                                             for k in ("installs", "pages", "jobs", "errors", "model_calls")}})
        return out

    def stream(self, collection: str) -> Iterator[dict[str, Any]]:
        source = self.ratings if collection == "ratings" else self.usage
        for snap in source.order_by("received_at").stream():
            yield snap.to_dict()


def _version_key(version: str) -> tuple:
    parts = []
    for part in version.replace("-", ".").split("."):
        parts.append((0, int(part), "") if part.isdigit() else (1, 0, part))
    return tuple(parts)
