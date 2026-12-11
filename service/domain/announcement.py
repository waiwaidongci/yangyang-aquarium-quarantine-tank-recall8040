"""Compatibility-facing names for the outside count announcement feature.

The persistent service actions live in :mod:`service.domain.bulletin` and
:mod:`service.domain.aquarium_count`.  This module gives tests and callers a
small domain-level entry point under the announcement name used by the
feature request.
"""
from .aquarium_count import (
    get_baseline,
    list_sessions,
    report_patrol_counts,
    start_full_count,
)
from .bulletin import (
    ACTIONS as BULLETIN_ACTIONS,
    get_convention,
    list_issues,
    plan_convention,
    publish_first,
    publish_supplement,
    parse_issue_spec,
    query_announcement,
    reveal_actual,
)

__all__ = [
    "BULLETIN_ACTIONS",
    "build_convention",
    "get_convention",
    "list_issues",
    "plan_convention",
    "publish_issue",
    "publish_supplement",
    "parse_issue_spec",
    "query_notice",
    "query_announcement",
    "reveal_actual",
    "record_full_count",
    "record_patrol_counts",
    "get_count_baseline",
    "list_count_sessions",
]


def build_convention(spec, prior=None, edition=1, kind="first"):
    return plan_convention(spec, prior=prior, edition=edition, kind=kind)


def publish_issue(db, data):
    return publish_first(db, data)


def query_notice(db, data):
    return query_announcement(db, data)


def record_full_count(db, data):
    return start_full_count(db, data)


def record_patrol_counts(db, data):
    return report_patrol_counts(db, data)


def get_count_baseline(db, data):
    return get_baseline(db, data)


def list_count_sessions(db, data):
    return list_sessions(db, data)
