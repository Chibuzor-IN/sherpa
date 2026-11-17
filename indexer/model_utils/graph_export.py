from typing import Any, Dict, List, Set

from indexer.models import Entity, Project, Reference


CONTAINS_EDGE_TYPE = "contains"


def serialize_graph(project: Project) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """
    Serialise a project's graph as {"nodes": {...}, "edges": {...}}.

    Parent/child links become "contains" edges from parent to child. A chain of
    pass-through nodes (higher level entities with exactly one child) collapses
    into its top node, which contains the children of the first node below it
    that isn't a pass-through node (or that node itself, if it has no children).
    """
    entities = list(
        Entity.objects.filter(project=project)
        .order_by("level", "id")
        .values("id", "name", "description", "type", "level")
    )
    child_links = Entity.child_entities.through.objects.filter(
        from_entity__project=project
    ).values_list("from_entity_id", "to_entity_id")

    children_by_parent: Dict[int, List[int]] = {}
    parent_by_child: Dict[int, int] = {}
    for parent_id, child_id in child_links:
        children_by_parent.setdefault(parent_id, []).append(child_id)
        parent_by_child[child_id] = parent_id
    for children in children_by_parent.values():
        children.sort()

    pass_through: Set[int] = {
        entity["id"]
        for entity in entities
        if entity["type"] == Entity.Type.HIGHER_LEVEL_ENTITY
        and len(children_by_parent.get(entity["id"], [])) == 1
    }

    # Leaves are never skipped: a chain that ends at a leaf keeps the leaf
    skipped: Set[int] = {
        child_id
        for child_id, parent_id in parent_by_child.items()
        if parent_id in pass_through
        and (child_id in pass_through or child_id in children_by_parent)
    }

    nodes: Dict[str, Dict[str, Any]] = {}
    for entity in entities:
        if entity["id"] in skipped:
            continue
        nodes[str(entity["id"])] = {
            "name": entity["name"],
            "description": entity["description"],
            "type": entity["type"],
            "level": entity["level"],
        }

    edges: Dict[str, Dict[str, Any]] = {}
    references = (
        Reference.objects.filter(from_entity__project=project)
        .order_by("id")
        .values("id", "from_entity_id", "to_entity_id", "type", "description")
    )
    for reference in references:
        if (
            reference["from_entity_id"] in skipped
            or reference["to_entity_id"] in skipped
        ):
            continue
        edges[str(reference["id"])] = {
            "source": str(reference["from_entity_id"]),
            "target": str(reference["to_entity_id"]),
            "type": reference["type"],
            "description": reference["description"],
        }

    for entity in entities:
        parent_id = entity["id"]
        if parent_id in skipped or parent_id not in children_by_parent:
            continue

        if parent_id in pass_through:
            bottom_id = children_by_parent[parent_id][0]
            while bottom_id in pass_through:
                bottom_id = children_by_parent[bottom_id][0]
            target_ids = children_by_parent.get(bottom_id, [bottom_id])
        else:
            target_ids = children_by_parent[parent_id]

        for child_id in target_ids:
            edges[f"contains-{parent_id}-{child_id}"] = {
                "source": str(parent_id),
                "target": str(child_id),
                "type": CONTAINS_EDGE_TYPE,
                "description": None,
            }

    return {"nodes": nodes, "edges": edges}
