"""Connect measured operation evidence to incident reports and live decisions."""
from . import aquarium_count, bulletin, diagnostics, dispatches, inventory, observations
from . import tank_matching as rules


def configure(db):
    inventory.configure(db)
    observations.configure(db)
    diagnostics.configure(db)
    dispatches.configure(db)
    aquarium_count.configure(db)
    bulletin.configure(db)


def stage(db, data):
    return inventory.stage(db, data, rules.asset)


def record(db, data):
    frame = observations.append(db, data, rules.measurement)
    return diagnostics.report(db, frame, rules.analyze)


def recommend(db, data):
    return dispatches.compose(db, data, rules)


ACTIONS = {
    "stage-aquarium-holding-inventory": stage,
    "publish-holding-capacity": inventory.publish,
    "measure-aquarium-circuit-status": record,
    "recall-quarantine-tanks": recommend,
    "release-holding-list": dispatches.release,
    "inventory-history": inventory.history,
    "diagnose-incidents": diagnostics.review,
    "incident-history": diagnostics.events,
    "compare-invariant-residuals": diagnostics.drift,
    "list-inventory-incidents": diagnostics.open_by_inventory,
    "list-measurement-frames": observations.history,
    "list-measurement-streams": observations.streams,
    "inspect-measurements-at": observations.by_time,
    "compare-measurement-frames": observations.difference,
    "inspect-recommendation": dispatches.inspect,
    "inspect-release": dispatches.receipt_detail,
    "list-releases": dispatches.release_history,
    **aquarium_count.ACTIONS,
    **bulletin.ACTIONS,
    **getattr(rules, "ACTIONS", {}),
}

REPLAY_ACTIONS = {
    # The print/count operations also have business-natural idempotency keys;
    # declaring them replayable additionally honors the standard HTTP receipt.
    *(name for name, handler in ACTIONS.items()
      if handler in {aquarium_count.start_full_count, aquarium_count.report_patrol_counts,
                     bulletin.publish_first, bulletin.publish_supplement}),
}
