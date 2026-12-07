import pytest

from app.storage.redis_client import QueueNamespaces


def test_inference_and_async_task_queues_are_strictly_separated() -> None:
    inf_q = QueueNamespaces.inference_queue("nira-general")
    prime_q = QueueNamespaces.task_queue("prime")
    media_q = QueueNamespaces.task_queue("media")
    docs_q = QueueNamespaces.task_queue("documents")

    assert inf_q == "nira:queue:inference:nira-general"
    assert prime_q == "nira:queue:tasks:prime"
    assert media_q == "nira:queue:tasks:media"
    assert docs_q == "nira:queue:tasks:documents"

    assert inf_q.startswith(QueueNamespaces.INFERENCE_PREFIX)
    for task_q in (prime_q, media_q, docs_q):
        assert task_q.startswith(QueueNamespaces.TASKS_PREFIX)
        assert not task_q.startswith(QueueNamespaces.INFERENCE_PREFIX)


def test_invalid_queue_lane_or_model_id_raises() -> None:
    with pytest.raises(ValueError):
        QueueNamespaces.inference_queue("bad:model")
    with pytest.raises(ValueError):
        QueueNamespaces.task_queue("unknown")  # type: ignore[arg-type]
