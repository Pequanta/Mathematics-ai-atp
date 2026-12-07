"""Occurrence evidence from a single formal MCTS attempt. All IDs are attempt-scoped."""

from .execution_types import ObligationKey


def capture_progress(graph, namespace):
    def goal_id(index):
        return f"{namespace}/goal-{index}"

    def application_id(index):
        return f"{namespace}/app-{index}"

    # Each child is a new occurrence even when its displayed proposition repeats.
    by_key = {ObligationKey.root(): graph.root_id}
    applications = []
    for edge in graph.edges.values():
        children = []
        for node, (slot, kind, introduced) in zip(edge.child_ids, edge.child_slots, strict=True):
            by_key[ObligationKey(edge.id, slot)] = node
            children.append({"slot": slot, "goal": goal_id(node), "kind": kind, "introduced": introduced})
        applications.append({"id": application_id(edge.id), "source": goal_id(edge.source_id),
                             "command": edge.executed_command, "subgoal_count": len(edge.child_ids),
                             "children": children, "selected_complete": edge.selected_complete,
                             "closed_siblings": edge.closed, "changed_siblings": edge.changed})

    # Child IDs are allocated after their parent. A conditional or context-changing
    # result requires replay before it can be composed with its siblings.
    selected = {}
    independent = set()
    for node in reversed(list(graph.nodes.values())):
        for eid in node.outgoing_edge_ids:
            edge = graph.edges[eid]
            if edge.child_ids:
                closes = all(child in independent for child in edge.child_ids)
            else:
                closes = edge.selected_complete is True
            if closes:
                selected[node.id] = application_id(eid)
                if not (node.has_holes or edge.closed or edge.changed):
                    independent.add(node.id)
                    break

    goals = []
    for node in graph.nodes.values():
        parent = node.incoming_edge_id
        goals.append({"id": goal_id(node.id), "target": node.goal.expression, "hypotheses": list(node.goal.hypotheses),
                      "parent": application_id(parent) if parent is not None else None,
                      "slot": node.key.slot if parent is not None else None,
                      "continuation_of": goal_id(node.continuation_of) if node.continuation_of is not None else None,
                      "has_holes": node.has_holes, "selected_application": selected.get(node.id)})
    replay = None
    if graph.is_solved():
        replay = {
            "steps": [{"goal": goal_id(by_key[step.obligation]), "application": application_id(step.attempt),
                       "command": step.command, "observation_matched": step.observation_matched}
                      for step in graph.witness],
            "inspections": [{"goal": goal_id(by_key[key]), "lean_name": status.name,
                             "status": status.status, "holes": list(status.holes),
                             "universe_holes": status.universe_holes, "after_steps": after}
                            for key, status, after in graph.replay_inspections],
        }
    return {"root": goal_id(graph.root_id), "goals": goals, "applications": applications, "replay": replay}
