"""Lifecycle: status experimental|active|deprecated; deprecated needs a resolving superseded_by."""

from knowledge_builder.ontology.objects import format_error

STATUSES = ("experimental", "active", "deprecated")


def lifecycle_failures(_ontology, graph):
    failures = []
    for obj in graph.all:
        if obj.data is None:
            continue
        status = obj.status
        if status not in STATUSES:
            failures.append(format_error(obj.rel, f"status '{status}' is not one of {list(STATUSES)}", "/status"))
            continue
        replacement = obj.data.get("superseded_by")
        if status == "deprecated" and not replacement:
            failures.append(format_error(obj.rel, "superseded_by is required when status is deprecated", "/superseded_by"))
        elif replacement and graph.get(replacement) is None:
            failures.append(format_error(obj.rel, f"superseded_by '{replacement}' does not resolve to an object", "/superseded_by"))
        elif replacement == obj.id:
            failures.append(format_error(obj.rel, f"superseded_by '{replacement}' cannot reference itself", "/superseded_by"))
        elif replacement:
            path = [obj.id]
            seen = {obj.id}
            cur = graph.get(replacement)
            while cur is not None and cur.data is not None:
                if cur.id in seen:
                    if cur.id == obj.id:
                        cycle = " -> ".join([*path, cur.id])
                        failures.append(format_error(obj.rel, f"superseded_by cycle detected: {cycle}", "/superseded_by"))
                    break
                path.append(cur.id)
                seen.add(cur.id)
                nxt = cur.data.get("superseded_by")
                if not (isinstance(nxt, str) and nxt):
                    break
                cur = graph.get(nxt)
    return failures
