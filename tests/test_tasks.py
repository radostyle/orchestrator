import pytest

from orch.tasks import TaskError, task_waves


def test_independent_tasks_share_a_wave():
    tasks = [
        {"id": "api", "brief": "routes", "depends_on": []},
        {"id": "store", "brief": "sqlite", "depends_on": []},
        {"id": "tests", "brief": "cover both", "depends_on": ["api", "store"]},
    ]
    assert task_waves(tasks) == [["api", "store"], ["tests"]]


def test_cycle_is_rejected():
    tasks = [
        {"id": "a", "brief": "one", "depends_on": ["b"]},
        {"id": "b", "brief": "two", "depends_on": ["a"]},
    ]
    with pytest.raises(TaskError, match="cycle"):
        task_waves(tasks)
