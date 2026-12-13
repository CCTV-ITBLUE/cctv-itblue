"""Isolated module workers and transactional receipts (safe for out-of-order commits)."""

import logging
from datetime import timedelta

from sqlalchemy import and_, select

from app.kernel.contracts import Context
from app.kernel.models import EventReceipt, KernelEvent, KernelJob, utc_now

log = logging.getLogger("cctv.modules")


def mark(sessions, id, started=False, error=None):
    with sessions() as db:
        item = db.get(KernelJob, id)
        if item is None:
            item = KernelJob(id=id, run_count=0)
            db.add(item)
        if started:
            item.last_started_at = utc_now()
        elif error:
            item.last_error_at = utc_now()
            item.error_code = type(error).__name__[:100]
        else:
            item.last_success_at = utc_now()
            item.error_code = None
            item.run_count += 1
        db.commit()


def consume(context, limit=200):
    module = context.modules.by_id[context.module_id]
    if not module.handlers:
        return 0
    with context.sessions() as db:
        events = list(
            db.scalars(
                select(KernelEvent)
                .outerjoin(
                    EventReceipt,
                    and_(
                        EventReceipt.event_id == KernelEvent.id, EventReceipt.module_id == module.id
                    ),
                )
                .where(EventReceipt.event_id.is_(None), KernelEvent.topic.in_(module.handlers))
                .order_by(KernelEvent.id)
                .limit(limit)
                .with_for_update(skip_locked=True, of=KernelEvent)
            )
        )
        for event in events:
            module.handlers[event.topic](db, event, context)
            db.add(EventReceipt(module_id=module.id, event_id=event.id))
            db.flush()
        db.commit()
        return len(events)


def run_cycle(sessions, registry, settings, module_id=None, force=False):
    """Run one cycle. Each installed module gets its own process in production."""
    successful = True
    for module in registry.by_id.values():
        if module_id and module.id != module_id:
            continue
        context = Context(settings, sessions, registry, module.id)
        if module.handlers:
            name = module.id + ":events"
            mark(sessions, name, started=True)
            try:
                consume(context)
                mark(sessions, name)
            except Exception as exc:
                successful = False
                mark(sessions, name, error=exc)
                log.error("Module %s event handler failed (%s)", module.id, type(exc).__name__)
        for job in module.jobs:
            name = module.id + ":" + job.name
            with sessions() as db:
                prior = db.get(KernelJob, name)
                due = (
                    not prior
                    or not prior.last_success_at
                    or prior.last_success_at < (utc_now() - timedelta(seconds=job.interval_s))
                    or prior.error_code
                )
            if not (due or force):
                continue
            mark(sessions, name, started=True)
            try:
                job.run(context)
                mark(sessions, name)
            except Exception as exc:
                successful = False
                mark(sessions, name, error=exc)
                log.error("Module %s job %s failed (%s)", module.id, job.name, type(exc).__name__)

    return successful
