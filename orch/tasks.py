class TaskError(Exception):
    pass


def task_waves(tasks):
    if not isinstance(tasks, list) or not tasks:
        raise TaskError("missing tasks")
    by_id = {}
    for task in tasks:
        if not isinstance(task, dict):
            raise TaskError("task needs id, brief, and depends_on")
        task_id = task.get("id")
        brief = task.get("brief")
        deps = task.get("depends_on")
        if not isinstance(task_id, str) or not task_id or not isinstance(brief, str):
            raise TaskError("task needs id, brief, and depends_on")
        if not isinstance(deps, list) or any(not isinstance(item, str) for item in deps):
            raise TaskError("task needs id, brief, and depends_on")
        if task_id in by_id:
            raise TaskError("duplicate task id")
        by_id[task_id] = task
    for task in tasks:
        for dep in task["depends_on"]:
            if dep == task["id"] or dep not in by_id:
                raise TaskError("unknown dependency")
    remaining = {task["id"]: set(task["depends_on"]) for task in tasks}
    waves = []
    while remaining:
        ready = [task["id"] for task in tasks if task["id"] in remaining and not remaining[task["id"]]]
        if not ready:
            raise TaskError("task cycle")
        waves.append(ready)
        for task_id in ready:
            del remaining[task_id]
        for deps in remaining.values():
            deps.difference_update(ready)
    return waves


def task_order(tasks):
    by_id = {task["id"]: task for task in tasks}
    ordered = []
    for wave in task_waves(tasks):
        ordered.extend(by_id[task_id] for task_id in wave)
    return ordered
