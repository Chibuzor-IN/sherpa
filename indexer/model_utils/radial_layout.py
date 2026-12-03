import math
from typing import Any, Dict, List, Optional, Set

from indexer.model_utils.graph_export import CONTAINS_EDGE_TYPE, serialize_graph
from indexer.models import Entity, Project


MAX_NODES = 3000
MAX_COLOURED_GROUPS = 6
MIN_GROUPS = 4
GROUP_GAP = 0.06  # share of the circle left as gaps between groups
LEAF_RADIUS = 0.92
INNER_RADIUS = 0.72


def radial_layout(
    project: Project, centre_id: Optional[int] = None, max_nodes: int = MAX_NODES
) -> Dict[str, Any]:
    """
    Lay out a project's community hierarchy as a radial tree around `centre_id`
    (the project's ROOT node by default). Everything down to the colour groups
    is drawn. Below that, every community draws the same share of its children (its
    biggest first, at least one), with the share as large as it can be while
    the drawing stays within `max_nodes`. Drawn leaves sit on the outer ring,
    and each community sits at the mean angle of its children on a ring for its
    depth. Nodes are coloured by group: the centre's children, with the biggest
    split until there are at least MIN_GROUPS.
    """
    graph = serialize_graph(project)
    nodes: Dict[Optional[int], Dict[str, Any]] = {
        int(key): value for key, value in graph["nodes"].items()
    }
    children: Dict[Optional[int], List[int]] = {}
    parent: Dict[int, Optional[int]] = {}
    for edge in graph["edges"].values():
        if edge["type"] != CONTAINS_EDGE_TYPE:
            continue
        source, target = int(edge["source"]), int(edge["target"])
        children.setdefault(source, []).append(target)
        parent[target] = source

    # 1. Find the centre
    if centre_id is not None:
        if centre_id not in nodes or not children.get(centre_id):
            raise Entity.DoesNotExist(f"No community {centre_id} in this project")
        centre: Optional[int] = centre_id
    else:
        centre = next(
            (key for key, node in nodes.items() if node["type"] == Entity.Type.ROOT),
            None,
        )
        if centre is None:
            # Indexed before the root node existed: make one up
            nodes[None] = {
                "name": project.name,
                "description": "",
                "type": Entity.Type.ROOT,
                "level": max((n["level"] for n in nodes.values()), default=0) + 1,
            }
            children[None] = [key for key in nodes if key is not None and key not in parent]

    def sort_key(node_id: int):
        return (bool(children.get(node_id)), nodes[node_id]["name"] or "")

    # 2. Walk the whole subtree for depths and entity counts
    depth: Dict[Optional[int], int] = {centre: 0}
    leaf_count: Dict[Optional[int], int] = {}

    def walk(node_id: Optional[int]) -> int:
        kids = children.get(node_id, [])
        if not kids:
            leaf_count[node_id] = 1
            return 1
        total = 0
        for kid in kids:
            depth[kid] = depth[node_id] + 1
            total += walk(kid)
        leaf_count[node_id] = total
        return total

    walk(centre)

    # 3. Pick groups
    groups: List[int] = list(children.get(centre, []))
    # The centre and every community split into groups draw all their children,
    # so every group in the legend is drawn
    full: Set[Optional[int]] = {centre}
    while len(groups) < MIN_GROUPS:
        communities = [g for g in groups if children.get(g)]
        if not communities:
            break
        biggest = max(communities, key=lambda g: (leaf_count[g], -g))
        groups.remove(biggest)
        groups.extend(children[biggest])
        full.add(biggest)
    groups.sort(key=lambda g: (-leaf_count[g], nodes[g]["name"] or ""))
    group_index_of: Dict[int, int] = {g: i for i, g in enumerate(groups)}

    group_of: Dict[Optional[int], Optional[int]] = {}

    def assign(node_id: int, index: int) -> None:
        group_of[node_id] = index
        for kid in children.get(node_id, []):
            assign(kid, index)

    for g, index in group_index_of.items():
        assign(g, index)

    # 4. Scale the children. Biggest children first, so communities win over
    # single entities when a community can't draw all of its children.
    ranked: Dict[Optional[int], List[int]] = {
        node_id: sorted(kids, key=lambda kid: (-leaf_count[kid], nodes[kid]["name"] or ""))
        for node_id, kids in children.items()
        if node_id in depth
    }

    def kept_children(node_id: Optional[int], share: float) -> List[int]:
        kids = ranked.get(node_id, [])
        if node_id in full or share >= 1:
            return kids
        return kids[: max(1, math.ceil(len(kids) * share))]

    def count(share: float) -> int:
        total = 0
        stack: List[Optional[int]] = [centre]
        while stack:
            node_id = stack.pop()
            total += 1
            stack.extend(kept_children(node_id, share))
        return total

    node_total = len(depth)
    share = 1.0
    if node_total > max_nodes:
        # The count only grows with the share, so search for the largest share that fits
        low, high = 0.0, 1.0
        for _ in range(20):
            middle = (low + high) / 2
            if count(middle) <= max_nodes:
                low = middle
            else:
                high = middle
        share = low

    kept: Set[Optional[int]] = set()
    kept_kids: Dict[Optional[int], List[int]] = {}
    stack: List[Optional[int]] = [centre]
    while stack:
        node_id = stack.pop()
        kept.add(node_id)
        kept_kids[node_id] = kept_children(node_id, share)
        stack.extend(kept_kids[node_id])

    # 5. Order the ring: drawn leaves, depth first from the centre
    kept_ring: List[int] = []

    def walk_kept(node_id: Optional[int]) -> None:
        kids = sorted(kept_kids[node_id], key=sort_key)
        if not kids and node_id != centre:
            kept_ring.append(node_id)
        for kid in kids:
            walk_kept(kid)

    walk_kept(centre)
    ring_set: Set[int] = set(kept_ring)

    # 5 and 6. Angles: ring nodes evenly spaced clockwise from the top, gaps between groups
    angle: Dict[Optional[int], float] = {}
    gap = 2 * math.pi * GROUP_GAP / len(groups) if groups else 0.0
    group_changes = sum(
        1
        for before, after in zip(kept_ring, kept_ring[1:])
        if group_of[before] != group_of[after]
    )
    step = (2 * math.pi - gap * (group_changes + 1)) / max(len(kept_ring), 1)
    current = math.pi / 2
    previous_group = None
    for position, member in enumerate(kept_ring):
        if position and group_of[member] != previous_group:
            current -= gap
        angle[member] = current
        current -= step
        previous_group = group_of[member]

    def set_angle(node_id: Optional[int]) -> float:
        if node_id not in angle:
            kept_kids = [kid for kid in children.get(node_id, []) if kid in kept]
            angle[node_id] = sum(set_angle(kid) for kid in kept_kids) / len(kept_kids)
        return angle[node_id]

    set_angle(centre)

    # 7. Radii
    inner_depths = [depth[n] for n in kept if n != centre and n not in ring_set]
    max_depth = max(inner_depths, default=1)

    def radius(node_id: Optional[int]) -> float:
        if node_id == centre:
            return 0.0
        if node_id in ring_set:
            return LEAF_RADIUS
        return INNER_RADIUS * depth[node_id] / max_depth

    # 8. Breadcrumb from the top of the graph down to the centre
    breadcrumb = []
    node_id = centre
    while True:
        breadcrumb.append(
            {"id": node_id, "name": nodes[node_id]["name"], "level": nodes[node_id]["level"]}
        )
        if node_id not in parent:
            break
        node_id = parent[node_id]
    breadcrumb.reverse()

    def serialize_node(node_id: Optional[int]) -> Dict[str, Any]:
        node = nodes[node_id]
        r = radius(node_id)
        return {
            "id": node_id,
            "parent": None if node_id == centre else parent.get(node_id),
            "name": node["name"],
            "type": node["type"],
            "level": node["level"],
            "description": node["description"],
            "depth": depth[node_id],
            "x": round(r * math.cos(angle[node_id]), 4),
            "y": round(-r * math.sin(angle[node_id]), 4),
            "group": group_of.get(node_id),
            "leaf_count": leaf_count[node_id],
            "is_leaf": not children.get(node_id),
            "hidden_children": len(children.get(node_id, [])) - len(kept_kids[node_id]),
        }

    # Centre first, then the rest in depth-first order
    ordered_nodes: List[Optional[int]] = []

    def collect(node_id: Optional[int]) -> None:
        ordered_nodes.append(node_id)
        for kid in sorted(children.get(node_id, []), key=sort_key):
            if kid in kept:
                collect(kid)

    collect(centre)

    coloured = [
        {"index": index, "node": g, "name": nodes[g]["name"], "leaf_count": leaf_count[g]}
        for g, index in group_index_of.items()
        if index < MAX_COLOURED_GROUPS
    ]
    others = groups[MAX_COLOURED_GROUPS:]

    # Nodes in groups past the coloured ones are drawn grey as "Other". The
    # centre and the communities split while picking groups have no group either,
    # so the flag tells the two apart.
    result_nodes = [serialize_node(n) for n in ordered_nodes]
    for node in result_nodes:
        node["other"] = node["group"] is not None and node["group"] >= MAX_COLOURED_GROUPS
        if node["other"]:
            node["group"] = None

    return {
        "centre": centre,
        "breadcrumb": breadcrumb,
        "node_total": node_total,
        "node_shown": len(kept),
        "share": round(share, 4),
        "groups": coloured,
        "other": (
            {"group_count": len(others), "leaf_count": sum(leaf_count[g] for g in others)}
            if others
            else None
        ),
        "nodes": result_nodes,
    }
