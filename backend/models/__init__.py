"""SQLAlchemy mappings reflected from the canonical SQLite DDL."""
from sqlalchemy import MetaData
from sqlalchemy.orm import registry


class User:
    pass


class Item:
    pass


class Collection:
    pass


class CollectionItem:
    pass


class Link:
    pass


class ItemRevision:
    pass


class SyncJob:
    pass


class ActivityLog:
    pass


class Favorite:
    pass


class Comment:
    pass


class Submission:
    pass


class SubmissionFile:
    pass


class SubmissionReview:
    pass


TABLES = {
    "users": User, "items": Item, "collections": Collection, "collection_items": CollectionItem,
    "links": Link, "item_revisions": ItemRevision, "sync_jobs": SyncJob, "activity_logs": ActivityLog,
    "favorites": Favorite, "comments": Comment,
    "submissions": Submission, "submission_files": SubmissionFile,
    "submission_reviews": SubmissionReview,
}


def load_models(engine):
    if hasattr(Item, "__mapper__"):
        return
    metadata = MetaData()
    metadata.reflect(bind=engine, only=list(TABLES))
    mappings = registry(metadata=metadata)
    for name, model in TABLES.items():
        mappings.map_imperatively(model, metadata.tables[name])
