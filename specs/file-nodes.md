# File nodes

Adds a file node to the graph for every parsed file. Each file node sits at level 1 and is linked to the level-1 entities built from that file. That gives Leiden fewer isolated nodes to work with, so higher-level communities come out better. The file link is the weakest relation in the graph, because sharing a file is a weak sign that two pieces of code belong together. This spec also fixes reference weights, which today are never applied, and lets the query agent search and read file nodes.

## Goals

- Every file with at least one level-0 entity has exactly one file node after a full index or an incremental update
- Every level-1 entity built from a file has a `file_membership` reference to that file's node, with weight 1
- `file_membership` (1) is the lowest weight in the graph, and all other relation weights keep the ratios they have today
- Weights from `WEIGHT_MAP` actually end up on references created with `bulk_create`
- The query agent finds file nodes through both search tools and can read the file's source through `read_entity_code`
- File nodes cost no LLM calls (apart from embeddings)

## Out of scope

- **LLM-written file summaries.** File nodes use a template, which costs nothing per file
- **Folder or package nodes.** Possible later, once we see what file nodes do to communities
- **A feature flag.** File nodes are always on
- **Visualiser styling for file nodes.** They render with the visualiser's default style
- **Moving weights on existing projects.** No data migration. Index existing projects again from scratch to get the new weights and file nodes
- **An eval run.** The tests and Django checks below are the check for this spec
- **Embeddings after an incremental update.** `incremental_index` doesn't embed new entities or references, so after one, the rebuilt file nodes have no embeddings until the next full index. A separate change fixes this

## Layout

```
indexer/
  constants.py                  # + ReferenceTypeChoices.FILE_MEMBERSHIP, FILE_NODE_ENTITY_LIMIT, FILE_READ_LINE_LIMIT
  models.py                     # + Entity.Type.FILE, Project.create_file_nodes, Reference.bulk_create_with_weights, new weights
  migrations/
    00XX_file_nodes.py          # new: choices on Entity.type and Reference.type
  tests/
    test_file_nodes.py          # new
query/
  agent.py                      # system prompt line, read_entity_code reads files
```

## Data model

No new models or fields. New choices only:

| Change | Value | Notes |
| --- | --- | --- |
| `Entity.Type.FILE` | `"file"` | File node. `level=1`, `file_path` set, `start_line`, `end_line`, `start_col` and `content_hash` are null. No `child_entities` |
| `ReferenceTypeChoices.FILE_MEMBERSHIP` | `"file_membership"` | `from_entity` is a level-1 entity, `to_entity` is its file node. `file_path` is the file, `start_line` is null |

A file node's fields:

- `name`: the relative file path, e.g. `indexer/models.py`. If the path is longer than 255 characters, keep the last 255
- `description` and `description_summary`: the templates below
- `type`: `Entity.Type.FILE`, `level`: 1

File nodes are deleted with their project (existing `CASCADE` on `Entity.project`). Their references are deleted with them (existing `CASCADE` on `Reference.to_entity`).

### Description templates

`description` lists the file's top-level level-0 entities (from `Entity.get_top_level_entities`) in `start_line` order, at most `FILE_NODE_ENTITY_LIMIT` (20, in `indexer/constants.py`):

```text
File: indexer/models.py
Top-level entities:
- class Project: <description_summary of Project>
- class Entity: <description_summary of Entity>
...
...and 4 more
```

The last line only appears when there are more than 20, with the number left out.

`description_summary` names the same entities without their summaries:

```text
File indexer/models.py, which defines Project, ProjectVisibility, UserAPIKey, Entity, ... and 4 more
```

The `file_membership` reference `description`:

```text
<level-1 entity name> is defined in the file indexer/models.py
```

## Reference weights (`indexer/models.py`)

Every weight is doubled so the file relation can be 1 while staying an integer. `Reference.weight` stays an `IntegerField`.

```python
WEIGHT_MAP = {
    ReferenceTypeChoices.FILE_MEMBERSHIP: 1,
    ReferenceTypeChoices.DIRECT_REFERENCE: 2,
    ReferenceTypeChoices.CLASS_INHERITANCE: 4,
    ReferenceTypeChoices.NESTED_ENTITY: 10,
    ReferenceTypeChoices.CLASS_VARIABLE: 10,
}
DEFAULT_WEIGHT = 2  # function_call, decorator, metaclass_reference, type_extension
```

`ENTITY_REFERENCE` stays out of the map: its weight is the sum of its child references' weights, as today.

```python
class Reference(models.Model):
    def apply_default_weight(self) -> None: ...
```

- If `type` is `ENTITY_REFERENCE`, does nothing. Otherwise sets `weight = WEIGHT_MAP.get(type, DEFAULT_WEIGHT)`
- `save()` calls it instead of always overwriting `weight`. Today `save()` resets every `entity_reference` to 1, which happens in `batch_set_embedding_vectors`, and an incremental update then runs Leiden on those wrong weights

```python
class Reference(models.Model):
    @classmethod
    def bulk_create_with_weights(cls, references: Iterable["Reference"]) -> List["Reference"]: ...
```

- Calls `apply_default_weight()` on each reference, then calls `Reference.objects.bulk_create`
- Every place that creates references in bulk calls it instead of `Reference.objects.bulk_create`: `Project.generate_references`, both rollups, `create_file_nodes` and the test fixtures. `Reference.objects` stays the default manager
- It is a classmethod on `Reference`, not a function in `indexer/utils.py`, because `models.py` already imports from `utils.py`

## File nodes (`indexer/models.py`)

```python
class Project(models.Model):
    def create_file_nodes(self) -> List["Entity"]:
        # Called from rollup_graph(0), right after the nesting rollup, and not
        # from generate_entities_at_file_path, because:
        # - file nodes link to level-1 entities, which only exist once the
        #   nesting rollup has run
        # - the description template uses the top-level entities'
        #   description_summary, which summarise_level_zero_entities only
        #   fills in after parsing
        # - a file node in the database during the level-0 steps would be
        #   picked up as a top-level entity of its file (it has a file_path
        #   and no lines) and become its own level-1 community
        # - running it in rollup_graph(0) covers both a full index and an
        #   incremental update, and rebuilding every file node each time
        #   means no matching against old ones
        ...
```

The comment in the stub is part of the spec: copy it onto the method when implementing.

Builds all file nodes and their references for the project, from scratch. Sync, with no LLM calls.

1. Delete all of the project's `Entity.Type.FILE` entities (their references go with them)
2. Load `Entity.get_top_level_entities(self)` once and group by `file_path`
3. Build one file node per `file_path`, using the templates above. A file gets a node even when it has only one top-level entity. `bulk_create` them
4. Map each file to its level-1 entities in one query: `Entity.objects.filter(project=self, level=1, type=Entity.Type.HIGHER_LEVEL_ENTITY).values_list("id", "name", "child_entities__file_path").distinct()`. Each level-1 entity comes from a single file because the nesting rollup works one file at a time
5. `Reference.bulk_create_with_weights` one `FILE_MEMBERSHIP` reference from each level-1 entity to its file node
6. Return the file nodes

Cost: three queries plus two bulk inserts per project, whatever its size.

### Where it runs

`rollup_graph` runs it right after the nesting rollup, so the level-1 graph Leiden sees already has file nodes:

```python
async def rollup_graph(self, level, ignore_id_set=None) -> bool:
    if level == 0:
        rolled_up = await self.nesting_wise_rollup(ignore_id_set)
        self.create_file_nodes()
        return rolled_up
    return await self.partition_wise_rollup(level)
```

- A full index (`parse_project`) and an incremental update (`ProjectUtil.incremental_index`) both go through `rollup_graph(0)`, so both get file nodes. `incremental_index` needs no change: it rebuilds all file nodes every time because they're cheap
- File nodes have no `child_entities`, so `generate_references_for_higher_level_entity` never links level-1 entities to file nodes through children. Their only links at level 1 are `file_membership`
- From level 2 up nothing changes. A file node ends up inside a level-2 community like any other node, and its `file_membership` references are summed into `entity_reference` weights between communities as usual
- File nodes and their references already have descriptions, so `generate_description` skips them. On a full index, `batch_set_embedding_vectors` embeds them along with everything else (see out of scope for incremental updates)
- `get_top_level_entities` and `get_top_level_entities_in_file` exclude `Entity.Type.FILE`, so a file node left from the last run is never taken for a top-level entity of its file

## Query agent (`query/agent.py`)

Add one line to `SYSTEM_PROMPT`, after the line about level 0 and higher-level entities:

```text
Files are entities too: a level-1 entity of type 'file' groups the top-level entities defined in that file, and reading its code returns the whole file.
```

Both search tools already return every entity type, so file nodes show up in search with no change.

`read_entity_code`:

```python
# indexer/constants.py
FILE_READ_LINE_LIMIT = 2000

# query/agent.py
def read_entity_code(self, entity_id: int) -> str: ...
```

- Allows an entity at level 0, or one of type `Entity.Type.FILE`. Anything else raises `Entity.DoesNotExist` as today
- For a file node, reads the file at `entity.full_path`. If it has more than `FILE_READ_LINE_LIMIT` lines, returns the first 2000 and adds `\n... (file cut at 2000 of <N> lines)`
- Level-0 entities work as today
- Tool description becomes: `"Read the source code of a level-0 entity, or the whole file for a file entity."`

## Migration

`makemigrations indexer` adds an `AlterField` for the new choices on `Entity.type` and `Reference.type`. No data migration.

## Tests

Keep tests minimal. Use `TestCase` and no LLM patches, since nothing here calls the LLM.

`indexer/tests/test_file_nodes.py`:

1. **`test_create_file_nodes`.** Set up a project with level-0 entities in two files: `update_test.py` (`top_level_func`, class `Test` with a nested `__init__`) and `other.py` (`helper`). Create three level-1 `HIGHER_LEVEL_ENTITY` entities with `child_entities` set: one for `top_level_func`, one for `Test` and `__init__`, one for `helper`. Call `project.create_file_nodes()` twice. Expect:
   - exactly two `Entity.Type.FILE` entities at level 1, named `update_test.py` and `other.py` (calling it twice did not make duplicates)
   - the `update_test.py` node's `description` contains `function top_level_func` and `class Test`, and not `__init__`
   - three `FILE_MEMBERSHIP` references, each from a level-1 entity to its own file's node, each with `weight == 1`
2. **`test_reference_weights`.** `Reference.bulk_create_with_weights` a `NESTED_ENTITY` and a `FUNCTION_CALL` reference without a weight, then reload them: weights are 10 and 2. Create an `ENTITY_REFERENCE` with `weight=7`, call `save()`, reload: weight is still 7

The existing tests in `test_entity.py` and `test_incremental_update.py` still pass.

## Acceptance criteria

1. `manage.py test indexer` passes, including the two new tests
2. `manage.py check` passes and `manage.py makemigrations --check` is clean after the new migration
3. In a level-1 `level_to_graph` built after `rollup_graph(0)`, every non-file node has at least one `file_membership` edge to a file node
