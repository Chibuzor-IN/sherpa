# Graph export

Adds a `manage.py export_graph` command that writes a project's graph as JSON, with only the fields a reader needs: nodes keyed by entity id, edges keyed by edge id. References become edges as they are, and every parent/child link becomes a `contains` edge from parent to child. A chain of single-entity communities (pass-through nodes, from `single-entity-communities.md`) collapses into its top node. This builds on `file-nodes.md` and `single-entity-communities.md` and changes nothing in them.

## Goals

- `manage.py export_graph <project_id>` prints the project's graph as JSON with exactly two keys, `"nodes"` and `"edges"`
- Every node has `name`, `description`, `type` and `level`. Every edge has `source`, `target`, `type` and `description`
- Every parent/child link between two kept nodes is a `contains` edge, with the parent as `source`
- No chain of pass-through nodes appears in the output: each chain is one node that contains the children of the first non-pass-through node below it
- Every edge's `source` and `target` is a key in `"nodes"`
- The export runs a fixed number of queries (three), whatever the project's size, and makes no LLM calls

## Out of scope

- **An API endpoint.** `serialize_graph` can back one later
- **Filters** (by level, file or entity type). The command always exports the whole project
- **Weights, embeddings, file paths and line numbers.** Not part of the minimal shape
- **Moving the edges of skipped nodes.** Edges that touch a skipped node are dropped, not moved onto the kept node. The same links still exist at level 0 and on the kept top node, and moving them would join nodes on different levels
- **Entities with more than one parent.** The nesting rollup and Leiden rollup give each entity at most one parent. The export doesn't handle anything else specially

## Layout

```
indexer/
  model_utils/
    graph_export.py             # new: serialize_graph
  management/
    __init__.py                 # new, empty
    commands/
      __init__.py               # new, empty
      export_graph.py           # new: the export_graph command
  tests/
    test_graph_export.py        # new
```

## Data model

No new models, fields or migrations.

## Output shape

```json
{
  "nodes": {
    "412": {"name": "helper", "description": "Formats a todo item for display", "type": "function", "level": 0},
    "530": {"name": "Todo storage", "description": "Saves and loads todo items", "type": "higher_level_entity", "level": 3}
  },
  "edges": {
    "9001": {"source": "415", "target": "412", "type": "function_call", "description": "render_list calls helper to format each item"},
    "contains-530-412": {"source": "530", "target": "412", "type": "contains", "description": null}
  }
}
```

- Node key: `str(entity.id)`. Node values come straight from `Entity.name`, `Entity.description`, `Entity.type` and `Entity.level`
- Reference edge key: `str(reference.id)`. `source` is `str(from_entity_id)`, `target` is `str(to_entity_id)`, and `type` and `description` come from the reference. All reference types are included (`entity_reference` and `file_membership` too)
- Contains edge key: `f"contains-{parent_id}-{child_id}"`. `type` is `"contains"`, `description` is `null`. The key can't clash with a reference key, because those are plain numbers
- `source` and `target` are strings so they can be looked up in `"nodes"` directly
- Nodes are ordered by `(level, id)`. Edges list the references by `id` first, then the contains edges

Level-1 nesting communities list every entity nested in them as a child (the nesting rollup passes `child_entities_override`), so a class community contains the class and all its methods directly. Nesting between level-0 entities shows up as `nested_entity` references, as it does in the graph today.

## Pass-through nodes

A **pass-through node** is an entity of type `Entity.Type.HIGHER_LEVEL_ENTITY` with exactly one child. This is the same test as `Entity.is_single_entity_community()`, but worked out from the child links loaded once, because that method costs one query per call.

A **chain** starts at a pass-through node P whose parent is not a pass-through node, or which has no parent. Follow the only child down while the node is a pass-through node. The first node that isn't one is X.

- If X has children (a community with two or more children), P contains X's children. X and every pass-through node between P and X are skipped
- If X has no children (a level-0 entity or a file node), P contains X. Every pass-through node between P and X is skipped, X is kept
- P keeps its own id, name, description, type and level. Because single-entity communities copy their child's name and description, P already reads like X

```
Before:                                  After:
L3 Todo storage (1 child)                L3 Todo storage
 └ L2 Todo storage (1 child)              ├ contains → L0 save_todos
    └ L1 Todo storage (2 children)        └ contains → L0 load_todos
       ├ L0 save_todos
       └ L0 load_todos

L3 helper → L2 helper → L1 helper → L0 helper     L3 helper ─contains→ L0 helper
```

Any edge with a skipped node at either end is dropped.

## Serializer (`indexer/model_utils/graph_export.py`)

```python
def serialize_graph(project: Project) -> Dict[str, Dict[str, Dict[str, Any]]]: ...
```

1. Load the project's entities in one query: `Entity.objects.filter(project=project).order_by("level", "id").values("id", "name", "description", "type", "level")`
2. Load the child links in one query: `Entity.child_entities.through.objects.filter(from_entity__project=project).values_list("from_entity_id", "to_entity_id")`. Build `children_by_parent` and `parent_by_child`
3. `pass_through` is the set of ids with type `HIGHER_LEVEL_ENTITY` and exactly one child
4. `skipped` is the set of ids whose parent is in `pass_through` and which are themselves in `pass_through` or have children. Leaves are never skipped
5. Nodes: every entity not in `skipped`
6. Contains edges, for each kept node N with children:
   - if N is in `pass_through`, walk down from its only child while the node is in `pass_through` to find X. The targets are X's children, or `[X]` if X has none
   - otherwise the targets are N's children
7. Reference edges, in one query: `Reference.objects.filter(from_entity__project=project).order_by("id").values("id", "from_entity_id", "to_entity_id", "type", "description")`. Keep those where neither end is in `skipped`
8. Return `{"nodes": ..., "edges": ...}`, with reference edges before contains edges

It lives in `model_utils/` next to `ProjectUtil`, not in `indexer/serializers.py`, because that file holds DRF serializers, and not as a `Project` method, because `models.py` is already large. It is sync, and the whole graph is held in memory, which is fine for the sample projects and the contextbench Django checkout.

## Command (`indexer/management/commands/export_graph.py`)

```
python manage.py export_graph <project_id> [--output PATH]
```

- `project_id`: an integer `Project` id
- Writes `json.dumps(serialize_graph(project), indent=2)` to stdout
- With `--output PATH`, writes the JSON to that file instead, then prints `Wrote <N> nodes and <M> edges to <PATH>` to stdout
- An unknown id raises `CommandError("Project <id> does not exist")`

## Tests

Keep tests minimal. Use `TestCase` and no LLM patches, since nothing here calls the LLM. Build the entities and child links by hand, as `test_file_nodes.py` does.

`indexer/tests/test_graph_export.py`:

1. **`test_serialize_graph_collapses_pass_through_chains`.** Set up a project with:
   - level 0: functions `helper` and `top_level_func`, class `Test` with nested `__init__`
   - level 1: `helper` (child `helper`), `Top func` (child `top_level_func`), `Test class` (children `Test`, `__init__`), and a `FILE` node `update_test.py`
   - level 2: `helper` (child L1 `helper`), `Code` (children `Top func`, `Test class`, `update_test.py`)
   - level 3: `helper` (child L2 `helper`), `Everything` (child `Code`)
   - references: `function_call` from `top_level_func` to `helper`, `file_membership` from `Test class` to `update_test.py`, `entity_reference` from L1 `Top func` to L1 `helper`, from `Code` to L2 `helper`, and from `Everything` to L3 `helper`

   Call `serialize_graph(project)`. Expect:
   - the nodes are the four level-0 entities, `Top func`, `Test class`, `update_test.py`, L3 `helper` and `Everything` (L1 `helper`, L2 `helper` and `Code` are skipped)
   - the contains edges are exactly: L3 `helper` → L0 `helper`; `Everything` → `Top func`, `Test class`, `update_test.py`; `Test class` → `Test`, `__init__`; `Top func` → `top_level_func`
   - the reference edges are the `function_call`, the `file_membership` and the `Everything` → L3 `helper` `entity_reference`. The other two `entity_reference` edges are dropped
   - one node value equals `{"name": "helper", "description": "Description of helper", "type": "function", "level": 0}` exactly, and one contains edge value equals `{"source": ..., "target": ..., "type": "contains", "description": None}`
   - every edge's `source` and `target` is a key in `"nodes"`

2. **`test_export_graph_command`.** On the same setup, `call_command("export_graph", str(project.id), stdout=out)`. `json.loads(out.getvalue())` equals `serialize_graph(project)`. `call_command("export_graph", "999999")` raises `CommandError`

The existing tests in `indexer/tests/` still pass.

## Acceptance criteria

1. `manage.py test indexer` passes, including the two new tests
2. `manage.py check` passes and `manage.py makemigrations --check` is clean
3. Index `indexer/sample_projects/sample_todo_app`, then run `manage.py export_graph <id> --output graph.json`. The file loads with `json.load`, every edge's `source` and `target` is a node key, and every `higher_level_entity` node either has two or more `contains` edges, or exactly one pointing to a node that isn't a `higher_level_entity`
