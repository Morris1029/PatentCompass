from celery import Celery
from celery.signals import worker_process_init

from app.config import get_settings

celery_app = Celery("patentcompass", broker=get_settings().redis_url)
# Load the shared runtime once before prefork to share imported libraries.
celery_app.conf.update(task_serializer="json", accept_content=["json"], task_ignore_result=True,
                       imports=("app.jobs", "app.agent_runtime", "app.orchestration", "app.data_service",
                                "app.report_service", "app.materials_service"),
                       task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1,
                       broker_connection_retry_on_startup=True, broker_connection_timeout=2,
                       broker_pool_limit=get_settings().celery_broker_pool_limit,
                       broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 2,
                                                 "visibility_timeout": 3600})


def broker_has_waiting_tasks():
    from redis import Redis

    # All execute_run messages use the default Redis queue with no priority.
    # A published run may remain queued for much longer than its retry interval.
    # Check whether that queue still has work before publishing another copy.
    with Redis.from_url(get_settings().redis_url, socket_connect_timeout=2, socket_timeout=2) as broker:
        return broker.llen(celery_app.conf.task_default_queue) > 0


@worker_process_init.connect
def reset_connections(**kwargs):
    from app.db import engine
    engine.dispose(close=False)


@celery_app.task(name="patentcompass.execute_run")
def run_task(run_id: str):
    from app.jobs import execute_run
    execute_run(run_id)
