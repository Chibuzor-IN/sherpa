# Folder nodes

Adds a folder node to the graph for every folder that holds a parsed file, directly or in a subfolder. Folder nodes sit at level 1 next to file nodes. Each file node links to its folder with a `folder_membership` reference, and each folder links to its parent folder the same way. Like `file_membership`, these are the weakest links in the graph, so they give Leiden the project's folder layout as a hint without outweighing links in the code. This builds on `file-nodes.md` and works with `graph-export.md` and the ROOT node unchanged.

## Goals

- After a full index or an incremental update, every folder that is a parent of at least one file node has exactly one folder node. The project root folder has none
- Every file node not at the project root has one `folder_membership` reference to its folder's node
- Every folder node not at the top has one `folder_membership` reference to its parent folder's node
- `folder_membership` has weight 1, the same as `file_membership`
- Folder nodes cost no LLM calls (apart from embeddings)

## Out of scope

- **Query agent changes.** No system prompt line, and `read_entity_code` still rejects folder nodes. Both search tools already return every entity type, so folder nodes show up in search anyway
- **LLM-written folder summaries.** Folder nodes use a template, as file nodes do
- **Skipping folders with one file.** They get a node like every other folder, so there's one rule with no exceptions
- **Making file nodes children of folders.** File nodes already get a parent from Leiden, and the rollup and `graph-export.md` both expect at most one parent per entity
- **A feature flag.** Folder nodes are always on
- **Moving existing projects.** No data migration. Index a project again to get folder nodes
- **Embeddings after an incremental update.** The same gap as file nodes (see `file-nodes.md`)
- **Fewer LLM calls between communities.** From level 2 up, two communities linked only by folder edges now get a `summarise_reference_list_between_concepts` call. A separate change handles that

## Overrides to earlier specs

This spec adds to and overrides the following. Where they disagree, this spec wins.

`file-nodes.md`:
- "Folder or package nodes" moves out of out of scope: this spec adds them
- `file_membership` (1) is no longer the only lowest weight: `folder_membership` is also 1
- `get_top_level_entities` and `get_top_level_entities_in_file` exclude `Entity.Type.FOLDER` as well as `Entity.Type.FILE`
- `rollup_graph(0)` calls `create_folder_nodes()` after `create_file_nodes()`

## Layout

```
indexer/
  constants.py                  # + ReferenceTypeChoices.FOLDER_MEMBERSHIP
  models.py                     # + Entity.Type.FOLDER, Project.create_folder_nodes, weight, top-level excludes
  tests/
    test_folder_nodes.py        # new
```

## Data model

No new models or fields. New choices only:

| Change | Value | Notes |
| --- | --- | --- |
| `Entity.Type.FOLDER` | `"folder"` | Folder node. `level=1`, `file_path` is the folder's relative path, `start_line`, `end_line`, `start_col` and `content_hash` are null. No `child_entities` |
| `ReferenceTypeChoices.FOLDER_MEMBERSHIP` | `"folder_membership"` | `from_entity` is a file node or a folder node, `to_entity` is the folder node it sits in. `file_path` is the `from_entity`'s path, `start_line` is null |

A folder node's fields:

- `name`: the relative folder path, e.g. `django/db`. If the path is longer than 255 characters, keep the last 255
- `file_path`: the relative folder path, in full
- `description`: the template below
- `type`: `Entity.Type.FOLDER`, `level`: 1

Folder nodes are deleted with their project (existing `CASCADE` on `Entity.project`). Their references are deleted with them, and file→folder references are also deleted with the file node (existing `CASCADE` on `Reference.from_entity` and `Reference.to_entity`).

### Description template

`description` lists the files directly in the folder, then the subfolders directly in it. Each list uses names relative to the folder, sorted alphabetically, and has at most `FILE_NODE_ENTITY_LIMIT` (20) items, with `... and N more` added after the 20th, as in file node descriptions:

```text
Folder django/db, which contains the files __init__.py, transaction.py, utils.py and the folders backends, migrations, models
```

- If there are no files, leave out `the files ... and `: `Folder django/contrib, which contains the folders admin, auth, ...`
- If there are no subfolders, leave out ` and the folders ...`: `Folder django/db/models/sql, which contains the files ...`

The `folder_membership` reference `description`:

```text
django/db/utils.py is in the folder django/db
django/db/models is in the folder django/db
```

## Reference weights (`indexer/models.py`)

Add one entry to `WEIGHT_MAP`. Nothing else changes:

```python
ReferenceTypeChoices.FOLDER_MEMBERSHIP: 1,
```

## Folder nodes (`indexer/models.py`)

```python
class Project(models.Model):
    def create_folder_nodes(self) -> List["Entity"]:
        # Called from rollup_graph(0) right after create_file_nodes, because it
        # builds from the file nodes that call just made. Deleting file nodes
        # only removes the file -> folder references, not the folder nodes,
        # so this deletes and rebuilds them itself.
        ...
```

The comment in the stub is part of the spec: copy it onto the method when implementing.

Builds all folder nodes and their references for the project, from scratch. Sync, with no LLM calls.

1. Delete all of the project's `Entity.Type.FOLDER` entities (their references go with them)
2. Load the file nodes in one query: `Entity.objects.filter(project=self, type=Entity.Type.FILE).values_list("id", "file_path")`
3. For each file path, take `os.path.dirname` and walk up through every parent folder until reaching `""`. Record every folder found, the files directly in each folder and the subfolders directly in each folder. `""` (the project root) is never a folder node
4. Build one folder node per folder using the template above, and `bulk_create` them
5. `Reference.bulk_create_with_weights` the `FOLDER_MEMBERSHIP` references:
   - one from each file node to its folder's node, unless the file is at the project root
   - one from each folder node to its parent folder's node, unless the parent is `""`
6. Return the folder nodes

Cost: two queries plus two bulk inserts per project, whatever its size. On Django 9ffd4ea that is 182 folder nodes for 685 file nodes.

### Where it runs

```python
async def rollup_graph(self, level, ignore_id_set=None) -> bool:
    if level == 0:
        rolled_up = await self.nesting_wise_rollup(ignore_id_set)
        self.create_file_nodes()
        self.create_folder_nodes()
        return rolled_up
    return await self.partition_wise_rollup(level)
```

- A full index and an incremental update both go through `rollup_graph(0)`, so both get folder nodes. `incremental_index` needs no change
- Folder nodes have no `child_entities`, so their only links at level 1 are `folder_membership`. From level 2 up, a folder node ends up in a community like any other node, as file nodes do
- Folder nodes and their references already have descriptions, so `generate_description` skips them. On a full index, `batch_set_embedding_vectors` embeds them along with everything else
- `get_top_level_entities` and `get_top_level_entities_in_file` exclude `Entity.Type.FOLDER` as well as `Entity.Type.FILE`, so a folder node is never taken for a top-level entity (it has a `file_path` and no lines). Update the comment in `get_top_level_entities` to name both
- `graph-export.md` needs no change: folder nodes have no children, so they are kept as plain nodes, and `folder_membership` references export as edges

## Tests

Keep tests minimal. Use `TestCase` and no LLM patches, since nothing here calls the LLM.

`indexer/tests/test_folder_nodes.py`:

1. **`test_create_folder_nodes`.** Set up a project with four `Entity.Type.FILE` nodes at level 1, created by hand: `manage.py`, `todo/models.py`, `todo/views.py` and `todo/api/urls.py`. Also create one level-0 function `helper` in `todo/models.py`. Call `project.create_folder_nodes()` twice. Expect:
   - exactly two `Entity.Type.FOLDER` entities at level 1, named `todo` and `todo/api` (calling it twice did not make duplicates)
   - the `todo` node's `description` is `Folder todo, which contains the files models.py, views.py and the folders api`
   - the `todo/api` node's `description` is `Folder todo/api, which contains the files urls.py`
   - exactly four `FOLDER_MEMBERSHIP` references, each with `weight == 1`: `todo/models.py` → `todo`, `todo/views.py` → `todo`, `todo/api/urls.py` → `todo/api`, `todo/api` → `todo`. `manage.py` has none
   - `Entity.get_top_level_entities(project)` holds only `helper`, and `Entity.get_top_level_entities_in_file(project, "todo")` is empty

The existing tests in `test_file_nodes.py`, `test_graph_export.py`, `test_root_node.py` and `test_incremental_update.py` still pass.

## Acceptance criteria

1. `manage.py test indexer` passes, including the new test
2. `manage.py check` passes and `manage.py makemigrations --check` is clean
3. Create a project with `root_dir` set to `indexer/sample_projects` and index it, then run `manage.py export_graph <id> --output graph.json`. The export has exactly two `folder` nodes, `sample_library_app` and `sample_todo_app`. Every `file` node has exactly one outgoing `folder_membership` edge, which points to the folder it is in. No `folder_membership` edge leaves a folder node
